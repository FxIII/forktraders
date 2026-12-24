"""Tests for ForkTraders FSM Studio model, AST round-trip, validator, and HTTP API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forktraders_tui.fsm_studio.model import (
    builtin_catalog,
    parse_procedure_file,
    parse_procedure_source,
    serialize_procedure_source,
    validate_procedure,
)
from forktraders_tui.fsm_studio.server import FsmStudioApp
from forktraders_tui.procedures.loader import load_procedure_from_file


def test_builtin_catalog_introspects_spacetraders_fsm() -> None:
    cat = builtin_catalog()
    state_names = {s["name"] for s in cat["states"]}
    guard_names = {g["name"] for g in cat["guards"]}
    hook_names = {h["name"] for h in cat["hooks"]}
    ev_names = {e["name"] for e in cat["autowired_events"]}

    assert {"ready", "navigating", "harvesting", "selling", "cooldown", "paused"} <= state_names
    assert {"its_me", "cargo_full", "in_transit", "going_to_market", "claim_job"} <= guard_names
    assert {"sync_transit", "set_market", "set_best_asteroid", "do_clear_surveys"} <= hook_names
    assert {"arrived", "cooldown_ready", "ship_updated"} <= ev_names


def test_parse_bundled_templates_cleanly() -> None:
    templates_dir = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "forktraders_tui"
        / "procedures"
        / "templates"
    )
    for name in ("auto_miner.py", "auto_siphoner.py", "probe_scout.py"):
        doc = parse_procedure_file(templates_dir / name, source_kind="template", readonly=True)
        assert doc["parse_error"] is None
        assert doc["transitions"]
        errors = [d for d in doc["diagnostics"] if d["level"] == "error"]
        assert errors == []


def test_parse_handles_syntax_error_without_crashing() -> None:
    broken = "class Broken(SpaceTradersFSM):\n    def oops(self:\n        pass\n"
    doc = parse_procedure_source(broken, filename="broken.py")
    assert doc["parse_error"] is not None
    assert any(d["level"] == "error" for d in doc["diagnostics"])


def test_ast_roundtrip_preserves_imports_comments_and_custom_methods(tmp_path: Path) -> None:
    original = '''"""Header comment preserved."""

from __future__ import annotations

# Important custom comment
MY_THRESHOLD = 0.85

from forktraders_tui.procedures.fsm import SpaceTradersFSM


class CustomMiner(SpaceTradersFSM):
    """
    initial: ready
    transitions:
      - ready - start[almost_full]:set_market -> navigating
      - ready - start -> paused
    """

    name = "custom_miner"

    def almost_full(self, ev=None) -> bool:
        return True
'''
    parsed = parse_procedure_source(original, filename="custom_miner.py")
    assert parsed["parse_error"] is None
    assert "almost_full" in parsed["custom_methods"]

    # Add a new custom post hook and reorder transitions
    parsed["transitions"].append(
        {
            "from": ["navigating"],
            "event": "arrived",
            "guard": "its_me",
            "post": "log_arrival",
            "to": "selling",
        }
    )
    parsed["custom_methods"]["log_arrival"] = {
        "name": "log_arrival",
        "is_async": True,
        "source": 'async def log_arrival(self, ev=None) -> None:\n    self.api.log("arrived!")',
    }

    rebuilt = serialize_procedure_source(original, parsed)
    assert "# Important custom comment" in rebuilt
    assert "MY_THRESHOLD = 0.85" in rebuilt
    assert "def almost_full" in rebuilt
    assert "async def log_arrival" in rebuilt

    # Verify the generated file actually loads through ProcedureLoader!
    out_file = tmp_path / "custom_miner.py"
    out_file.write_text(rebuilt, encoding="utf-8")
    proc = load_procedure_from_file(out_file)
    assert proc.name == "custom_miner"
    assert callable(getattr(proc, "almost_full", None))
    assert callable(getattr(proc, "log_arrival", None))


def test_validator_detects_missing_methods_shadowed_and_unreachable() -> None:
    doc = {
        "initial": "ready",
        "transitions": [
            {"id": "t1", "from": ["ready"], "event": "start", "guard": None, "to": "navigating"},
            {
                "id": "t2",
                "from": ["ready"],
                "event": "start",
                "guard": "unknown_guard",
                "post": "unknown_hook",
                "to": "selling",
            },
            {"id": "t3", "from": ["orphan"], "event": "done", "guard": None, "to": "ready"},
        ],
        "custom_methods": {},
    }
    diags = validate_procedure(doc)
    messages = [d["message"] for d in diags]
    assert any("unknown_guard" in m for m in messages)
    assert any("unknown_hook" in m for m in messages)
    assert any("shadowed" in m for m in messages)
    assert any("orphan" in m and "unreachable" in m for m in messages)
    assert any("ctx.target" in m for m in messages)


def test_studio_app_crud_and_clone(tmp_path: Path) -> None:
    app = FsmStudioApp(procedures_dir=tmp_path)

    # Create new user procedure
    created = app.create_user_procedure({"name": "my_shuttle"})
    assert created["filename"] == "my_shuttle.py"
    assert (tmp_path / "my_shuttle.py").is_file()

    # Clone bundled template
    cloned = app.create_user_procedure(
        {
            "name": "miner_v2",
            "clone_from": {"source_kind": "template", "filename": "auto_miner.py"},
        }
    )
    assert cloned["filename"] == "miner_v2.py"
    assert cloned["class_name"] == "MinerV2"
    assert len(cloned["transitions"]) > 5

    # Reject path traversal
    with pytest.raises(ValueError):
        app.get_procedure("user", "../secret.py")

    # Delete user procedure
    app.delete_user_procedure("my_shuttle.py")
    assert not (tmp_path / "my_shuttle.py").exists()


def test_http_dispatch_endpoints(tmp_path: Path) -> None:
    app = FsmStudioApp(procedures_dir=tmp_path)

    status, ctype, body = app.handle_http("GET", "/")
    assert status == 200
    assert "text/html" in ctype
    assert b"ForkTraders FSM Studio" in body

    status, _, body = app.handle_http("GET", "/api/catalog")
    assert status == 200
    cat = json.loads(body.decode("utf-8"))
    assert "states" in cat and "guards" in cat

    status, _, body = app.handle_http(
        "POST",
        "/api/procedures/user",
        json.dumps({"name": "api_test_proc"}).encode("utf-8"),
    )
    assert status == 201
    created = json.loads(body.decode("utf-8"))
    assert created["filename"] == "api_test_proc.py"

    status, _, body = app.handle_http("GET", "/api/procedures/user/api_test_proc.py")
    assert status == 200
    loaded = json.loads(body.decode("utf-8"))
    assert loaded["name"] == "api_test_proc"

    # Save with a custom method via PUT
    loaded["custom_methods"]["check_ok"] = {
        "name": "check_ok",
        "source": "def check_ok(self, ev=None) -> bool:\n    return True",
    }
    status, _, body = app.handle_http(
        "PUT",
        "/api/procedures/user/api_test_proc.py",
        json.dumps(loaded).encode("utf-8"),
    )
    assert status == 200
    saved = json.loads(body.decode("utf-8"))
    assert "check_ok" in saved["custom_methods"]

    # Validate endpoint
    status, _, body = app.handle_http(
        "POST",
        "/api/validate",
        json.dumps(saved).encode("utf-8"),
    )
    assert status == 200
    val = json.loads(body.decode("utf-8"))
    assert val["valid"] is True
    assert "def check_ok" in (val["preview_source"] or "")

    # Delete endpoint
    status, _, _ = app.handle_http("DELETE", "/api/procedures/user/api_test_proc.py")
    assert status == 200
    assert not (tmp_path / "api_test_proc.py").exists()
