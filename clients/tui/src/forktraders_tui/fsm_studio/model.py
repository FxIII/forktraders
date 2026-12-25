"""AST-safe parser, serializer, built-in catalog, and validator for `YamlFSM` files."""

from __future__ import annotations

import ast
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from forktraders_tui.procedures.fsm import (
    _AUTOWIRED_EVENT_MAP,
    FsmTransition,
    SpaceTradersFSM,
    YamlFSM,
    _parse_transitions,
)

_FILENAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*\.py$")
_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

# Rich metadata for SpaceTradersFSM / YamlFSM built-in building blocks.
_STATE_META: dict[str, dict[str, Any]] = {
    "ready": {
        "kind": "initial",
        "description": "Entry dispatcher state; returns 'start' immediately.",
        "reads": [],
        "writes": [],
        "emits": ["start"],
    },
    "idle": {
        "kind": "wait",
        "description": "Idle wait state with no active task.",
        "reads": [],
        "writes": [],
        "emits": [],
    },
    "navigating": {
        "kind": "work",
        "description": "Navigates ship to ctx.target with fuel recovery.",
        "reads": ["ctx.target"],
        "writes": [],
        "emits": ["arrived", "no_target"],
    },
    "harvesting": {
        "kind": "work",
        "description": "Extracts asteroid (with survey if mounted) or siphons gas giant.",
        "reads": ["ctx.surveys"],
        "writes": ["ctx.cycles", "ctx.surveys"],
        "emits": ["done"],
    },
    "selling": {
        "kind": "work",
        "description": "Docks, sells cargo, refuels if needed, resets ctx.leg='site'.",
        "reads": [],
        "writes": ["ctx.leg"],
        "emits": ["sold"],
    },
    "cooldown": {
        "kind": "wait",
        "description": "Waits for CooldownReady event on this ship.",
        "reads": [],
        "writes": [],
        "emits": [],
    },
    "scanning": {
        "kind": "work",
        "description": "Refreshes market/shipyard intel at current waypoint.",
        "reads": ["ctx.visited"],
        "writes": ["ctx.visited", "ctx.scans"],
        "emits": ["scanned"],
    },
    "watching": {
        "kind": "work",
        "description": "Sleeps 60s and refreshes intel at ctx.target or current waypoint.",
        "reads": ["ctx.target"],
        "writes": ["ctx.scans"],
        "emits": ["refresh"],
    },
    "executing": {
        "kind": "work",
        "description": "Pops and executes the next queued task (goto, sell, deliver) from ctx.queue.",
        "reads": ["ctx.queue"],
        "writes": ["ctx.queue", "ctx.target"],
        "emits": ["step_done", "wait_arrival", "empty"],
    },
    "waiting": {
        "kind": "wait",
        "description": "Waits for ShipArrived event before resuming queued tasks.",
        "reads": [],
        "writes": [],
        "emits": [],
    },
    "paused": {
        "kind": "wait",
        "description": "Paused state; waits for manual resume.",
        "reads": [],
        "writes": [],
        "emits": [],
    },
    "error": {
        "kind": "wait",
        "description": "Error fallback state entered on unhandled state exceptions.",
        "reads": [],
        "writes": [],
        "emits": [],
    },
}

_GUARD_META: dict[str, dict[str, Any]] = {
    "its_me": {"owner": "YamlFSM", "description": "Event ship_symbol matches this ship.", "reads": []},
    "here": {"owner": "YamlFSM", "description": "Event waypoint_symbol matches this ship's location.", "reads": []},
    "same_system": {"owner": "YamlFSM", "description": "Event system_symbol matches this ship's system.", "reads": []},
    "cargo_full": {"owner": "YamlFSM", "description": "Ship has 0 free cargo units.", "reads": []},
    "has_cargo": {"owner": "YamlFSM", "description": "Ship has at least 1 cargo unit.", "reads": []},
    "low_fuel": {"owner": "YamlFSM", "description": "Ship fuel below 35% capacity.", "reads": []},
    "in_transit": {"owner": "YamlFSM", "description": "Ship nav status is IN_TRANSIT.", "reads": []},
    "on_cooldown": {"owner": "YamlFSM", "description": "Ship has remaining cooldown seconds > 0.", "reads": []},
    "at_target": {"owner": "SpaceTradersFSM", "description": "Ship is currently at ctx.target.", "reads": ["ctx.target"]},
    "going_to_market": {"owner": "SpaceTradersFSM", "description": "its_me(ev) and ctx.leg == 'market'.", "reads": ["ctx.leg"]},
    "at_market": {"owner": "SpaceTradersFSM", "description": "Ship is at a marketplace waypoint.", "reads": []},
    "on_asteroid": {"owner": "SpaceTradersFSM", "description": "Ship is at a non-stripped asteroid.", "reads": []},
    "has_asteroid": {"owner": "SpaceTradersFSM", "description": "A non-stripped asteroid exists in current system.", "reads": []},
    "on_gas_giant": {"owner": "SpaceTradersFSM", "description": "Ship is at a non-stripped gas giant.", "reads": []},
    "has_gas_giant": {"owner": "SpaceTradersFSM", "description": "A gas giant exists in current system.", "reads": []},
    "has_scout_targets": {"owner": "SpaceTradersFSM", "description": "At least one marketplace/shipyard exists in system.", "reads": []},
    "single_scout_target": {"owner": "SpaceTradersFSM", "description": "Exactly one marketplace/shipyard exists in system.", "reads": []},
    "has_queued_tasks": {"owner": "SpaceTradersFSM", "description": "ctx.queue contains at least one pending task.", "reads": ["ctx.queue"]},
    "claim_job": {"owner": "SpaceTradersFSM", "description": "Atomically claims ev['job_id'] on FleetBus.", "reads": []},
}

_HOOK_META: dict[str, dict[str, Any]] = {
    "sync_transit": {"description": "Sets ctx.target to current route destination and ctx.leg='site'.", "writes": ["ctx.target", "ctx.leg"]},
    "set_market": {"description": "Sets ctx.target to nearest marketplace and ctx.leg='market'.", "writes": ["ctx.target", "ctx.leg"]},
    "set_current_site": {"description": "Sets ctx.target to current waypoint and ctx.leg='site'.", "writes": ["ctx.target", "ctx.leg"]},
    "set_best_asteroid": {"description": "Picks best asteroid and sets ctx.target, ctx.leg='site'.", "writes": ["ctx.target", "ctx.leg"]},
    "set_best_gas_giant": {"description": "Picks nearest gas giant and sets ctx.target, ctx.leg='site'.", "writes": ["ctx.target", "ctx.leg"]},
    "set_next_scout": {"description": "Picks next unvisited scout target and sets ctx.target, ctx.leg='scout'.", "writes": ["ctx.target", "ctx.leg"]},
    "do_clear_surveys": {"description": "Clears cached ctx.surveys list.", "writes": ["ctx.surveys"]},
    "reset_tour": {"description": "Resets ctx.visited and ctx.target.", "writes": ["ctx.visited", "ctx.target"]},
    "enqueue_goto": {"description": "Prompts for destination waypoint and appends a goto task to ctx.queue.", "writes": ["ctx.queue"]},
    "enqueue_sell": {"description": "Prompts for cargo symbol/units and appends a sell task to ctx.queue.", "writes": ["ctx.queue"]},
    "enqueue_deliver": {"description": "Appends a contract deliver task to ctx.queue.", "writes": ["ctx.queue"]},
    "refuel_on_arrival": {"description": "Refuels the ship if the current waypoint has MARKETPLACE or FUEL_STATION.", "writes": []},
    "replan": {"description": "Async hook that fires 'start'.", "writes": []},
}

_STATE_EVENTS = ["start", "done", "sold", "scanned", "refresh", "no_target", "step_done", "wait_arrival", "empty"]


def builtin_catalog() -> dict[str, Any]:
    """Return introspected catalog of built-in states, guards, hooks, and events."""
    autowired = [
        {"name": ev_name, "event_class": cls.__name__}
        for cls, ev_name in _AUTOWIRED_EVENT_MAP
    ]
    # Verify names exist on SpaceTradersFSM / YamlFSM where applicable
    states = [
        {"name": name, **meta, "has_handler": callable(getattr(SpaceTradersFSM, name, None))}
        for name, meta in _STATE_META.items()
    ]
    guards = [
        {"name": name, **meta}
        for name, meta in _GUARD_META.items()
        if callable(getattr(SpaceTradersFSM, name, None)) or callable(getattr(YamlFSM, name, None))
    ]
    hooks = [
        {"name": name, **meta}
        for name, meta in _HOOK_META.items()
        if callable(getattr(SpaceTradersFSM, name, None))
    ]
    return {
        "states": states,
        "guards": guards,
        "hooks": hooks,
        "autowired_events": autowired,
        "state_events": list(_STATE_EVENTS),
    }


def is_valid_filename(filename: str) -> bool:
    return bool(_FILENAME_RE.match(filename))


def _snake_case(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _transition_to_dict(t: FsmTransition, idx: int) -> dict[str, Any]:
    return {
        "id": f"t{idx + 1}",
        "from": list(t.from_states),
        "event": t.event,
        "pre": t.pre,
        "guard": t.guard,
        "post": t.post,
        "to": t.to if t.to is not None else ".",
        "ui": {"key": t.ui.key, "label": t.ui.label} if t.ui is not None else None,
    }


def _find_fsm_class(tree: ast.Module) -> ast.ClassDef | None:
    fsm_bases = {"SpaceTradersFSM", "YamlFSM"}
    fallback: ast.ClassDef | None = None
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        base_names: set[str] = set()
        for base in node.bases:
            if isinstance(base, ast.Name):
                base_names.add(base.id)
            elif isinstance(base, ast.Attribute):
                base_names.add(base.attr)
        if base_names & fsm_bases:
            return node
        doc = ast.get_docstring(node) or ""
        if doc and ("transitions:" in doc or "events:" in doc):
            fallback = node
    return fallback


def _extract_class_name_attr(cls_node: ast.ClassDef) -> str | None:
    for stmt in cls_node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "name":
                    if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                        return stmt.value.value
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "name":
                if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                    return stmt.value.value
    return None


def _extract_custom_methods(source: str, cls_node: ast.ClassDef) -> dict[str, dict[str, Any]]:
    lines = source.splitlines(keepends=True)
    methods: dict[str, dict[str, Any]] = {}
    for stmt in cls_node.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start_line = stmt.decorator_list[0].lineno if stmt.decorator_list else stmt.lineno
        end_line = stmt.end_lineno or stmt.lineno
        raw_chunk = "".join(lines[start_line - 1 : end_line])
        dedented = textwrap.dedent(raw_chunk).rstrip("\n")
        methods[stmt.name] = {
            "name": stmt.name,
            "is_async": isinstance(stmt, ast.AsyncFunctionDef),
            "source": dedented,
            "lineno": start_line,
            "end_lineno": end_line,
        }
    return methods


def parse_procedure_source(
    source: str,
    *,
    filename: str = "procedure.py",
    source_kind: str = "user",
    readonly: bool = False,
) -> dict[str, Any]:
    """Parse a `.py` YamlFSM file purely via AST (never executes user code)."""
    result: dict[str, Any] = {
        "filename": filename,
        "source_kind": source_kind,
        "readonly": readonly,
        "class_name": "",
        "base_class": "SpaceTradersFSM",
        "name": Path(filename).stem,
        "initial": "ready",
        "transitions": [],
        "custom_methods": {},
        "raw_source": source,
        "parse_error": None,
        "fleet_topics": [],
    }
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        result["parse_error"] = f"Python SyntaxError (line {exc.lineno}): {exc.msg}"
        result["diagnostics"] = [{"level": "error", "message": result["parse_error"]}]
        return result

    cls_node = _find_fsm_class(tree)
    if cls_node is None:
        result["parse_error"] = "No SpaceTradersFSM / YamlFSM class found in file."
        result["diagnostics"] = [{"level": "error", "message": result["parse_error"]}]
        return result

    result["class_name"] = cls_node.name
    if cls_node.bases:
        b0 = cls_node.bases[0]
        if isinstance(b0, ast.Name):
            result["base_class"] = b0.id
        elif isinstance(b0, ast.Attribute):
            result["base_class"] = b0.attr

    attr_name = _extract_class_name_attr(cls_node)
    result["name"] = attr_name or _snake_case(cls_node.name)
    result["custom_methods"] = _extract_custom_methods(source, cls_node)

    doc = ast.get_docstring(cls_node) or ""
    if not doc.strip():
        result["parse_error"] = f"Class {cls_node.name} has no YAML docstring."
        result["diagnostics"] = [{"level": "error", "message": result["parse_error"]}]
        return result

    try:
        descr = yaml.safe_load(doc)
        if not isinstance(descr, dict):
            raise ValueError("YAML docstring must be a mapping.")
        parsed_transitions = _parse_transitions(descr)
    except Exception as exc:
        result["parse_error"] = f"YAML FSM error: {exc}"
        result["diagnostics"] = [{"level": "error", "message": result["parse_error"]}]
        return result

    result["initial"] = str(descr.get("initial") or "ready")
    result["transitions"] = [_transition_to_dict(t, i) for i, t in enumerate(parsed_transitions)]
    result["fleet_topics"] = sorted({t.event for t in parsed_transitions if t.event.startswith("fleet:")})
    result["diagnostics"] = validate_procedure(result)
    return result


def parse_procedure_file(
    path: Path,
    *,
    source_kind: str = "user",
    readonly: bool = False,
) -> dict[str, Any]:
    source = path.read_text(encoding="utf-8")
    return parse_procedure_source(
        source,
        filename=path.name,
        source_kind=source_kind,
        readonly=readonly,
    )


def format_yaml_docstring(initial: str, transitions: list[dict[str, Any]]) -> str:
    """Format `initial` and `transitions` into clean compact `YamlFSM` YAML."""
    lines: list[str] = [f"initial: {initial}", "transitions:"]
    for t in transitions:
        from_raw = t.get("from") or ["*"]
        if isinstance(from_raw, str):
            from_list = [from_raw]
        else:
            from_list = [str(s).strip() for s in from_raw if str(s).strip()] or ["*"]

        if from_list == ["*"]:
            src_prefix = ""
        elif len(from_list) == 1:
            src_prefix = f"{from_list[0]} - "
        else:
            src_prefix = f"({', '.join(from_list)}) - "

        ev = str(t.get("event") or "").strip()
        pre = str(t.get("pre") or "").strip()
        guard = str(t.get("guard") or "").strip()
        post = str(t.get("post") or "").strip()
        to_state = str(t.get("to") or ".").strip() or "."

        expr = ev
        if pre:
            expr += f"/{pre}"
        if guard:
            expr += f"[{guard}]"
        if post:
            expr += f":{post}"

        spec_line = f"{src_prefix}{expr} -> {to_state}"
        ui = t.get("ui")
        if isinstance(ui, dict) and (ui.get("key") or ui.get("label")):
            lines.append(f"  - {spec_line}:")
            if ui.get("key"):
                lines.append(f"      key: {ui['key']}")
            if ui.get("label"):
                lines.append(f"      label: {ui['label']}")
        else:
            lines.append(f"  - {spec_line}")
    return "\n".join(lines)


def _validate_method_snippet(name: str, snippet: str) -> str:
    """Validate that `snippet` is a single syntactically valid Python method definition."""
    dedented = textwrap.dedent(snippet).strip("\n")
    if not dedented.strip():
        raise ValueError(f"Custom method '{name}' source cannot be empty.")
    try:
        mod = ast.parse(dedented)
    except SyntaxError as exc:
        raise ValueError(f"Syntax error in method '{name}' (line {exc.lineno}): {exc.msg}") from exc
    if len(mod.body) != 1 or not isinstance(mod.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise ValueError(f"Custom method '{name}' must define a single def/async def function.")
    fn_name = mod.body[0].name
    if fn_name != name:
        raise ValueError(f"Method name mismatch: expected '{name}', got '{fn_name}'.")
    return dedented


def serialize_procedure_source(
    existing_source: str | None,
    spec: dict[str, Any],
) -> str:
    """Serialize FSM spec + custom methods into clean `.py` source (AST-safe round-trip)."""
    class_name = str(spec.get("class_name") or "CustomProcedure").strip()
    if not _IDENT_RE.match(class_name):
        raise ValueError(f"Invalid Python class name: {class_name!r}")
    base_class = str(spec.get("base_class") or "SpaceTradersFSM").strip()
    if base_class not in ("SpaceTradersFSM", "YamlFSM"):
        base_class = "SpaceTradersFSM"
    proc_name = str(spec.get("name") or _snake_case(class_name)).strip()
    initial = str(spec.get("initial") or "ready").strip()
    transitions = list(spec.get("transitions") or [])
    custom_methods_raw: dict[str, Any] = dict(spec.get("custom_methods") or {})

    yaml_text = format_yaml_docstring(initial, transitions)
    # Verify YAML parses back through _parse_transitions before touching anything
    parsed_check = yaml.safe_load(yaml_text)
    if not isinstance(parsed_check, dict):
        raise ValueError("Generated YAML is invalid.")
    _parse_transitions(parsed_check)

    # Validate all custom methods up front
    validated_methods: dict[str, str] = {}
    for m_name, m_val in custom_methods_raw.items():
        if not _IDENT_RE.match(m_name):
            raise ValueError(f"Invalid method name: {m_name!r}")
        src = m_val.get("source", "") if isinstance(m_val, dict) else str(m_val)
        validated_methods[m_name] = _validate_method_snippet(m_name, src)

    indented_yaml = textwrap.indent(yaml_text, "    ")
    new_docstring_block = f'    """\n{indented_yaml}\n    """\n'

    # Try surgical AST-safe update if existing_source is provided and parseable
    if existing_source:
        try:
            tree = ast.parse(existing_source)
            cls_node = _find_fsm_class(tree)
        except SyntaxError:
            cls_node = None

        if cls_node is not None:
            lines = existing_source.splitlines(keepends=True)
            # Determine class header and body preservation
            cls_start = cls_node.lineno - 1
            cls_end = cls_node.end_lineno or len(lines)

            prefix_lines = lines[:cls_start]
            suffix_lines = lines[cls_end:]

            # Preserve any non-docstring, non-method, non-`name=` class attributes (e.g. constants)
            preserved_attrs: list[str] = []
            for idx_stmt, stmt in enumerate(cls_node.body):
                if (
                    idx_stmt == 0
                    and isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                ):
                    continue
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if isinstance(stmt, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "name" for t in stmt.targets
                ):
                    continue
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == "name":
                    continue
                s_start = stmt.lineno - 1
                s_end = stmt.end_lineno or stmt.lineno
                preserved_attrs.append("".join(lines[s_start:s_end]).rstrip("\n"))

            class_header = lines[cls_start]
            body_parts: list[str] = [new_docstring_block, f'    name = "{proc_name}"\n']
            for attr_chunk in preserved_attrs:
                body_parts.append(attr_chunk + "\n")
            for m_src in validated_methods.values():
                body_parts.append("\n" + textwrap.indent(m_src, "    ") + "\n")

            rebuilt = "".join(prefix_lines) + class_header + "".join(body_parts) + "".join(suffix_lines)
            if not rebuilt.endswith("\n"):
                rebuilt += "\n"
            ast.parse(rebuilt)
            return rebuilt

    # Fresh file generation
    parts: list[str] = [
        f'"""Custom `{base_class}` procedure (`{proc_name}`)."""\n',
        "\n",
        "from __future__ import annotations\n",
        "\n",
        f"from forktraders_tui.procedures.fsm import {base_class}\n",
        "\n\n",
        f"class {class_name}({base_class}):\n",
        new_docstring_block,
        "\n",
        f'    name = "{proc_name}"\n',
    ]
    for m_src in validated_methods.values():
        parts.append("\n" + textwrap.indent(m_src, "    ") + "\n")
    rebuilt = "".join(parts)
    ast.parse(rebuilt)
    return rebuilt


def validate_procedure(
    doc: dict[str, Any],
    catalog: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run static diagnostics on a parsed or in-progress FSM procedure."""
    cat = catalog or builtin_catalog()
    diagnostics: list[dict[str, Any]] = []

    if doc.get("parse_error"):
        diagnostics.append({"level": "error", "message": str(doc["parse_error"])})
        return diagnostics

    builtin_states = {s["name"]: s for s in cat["states"]}
    builtin_guards = {g["name"]: g for g in cat["guards"]}
    builtin_hooks = {h["name"]: h for h in cat["hooks"]}
    custom_methods = set((doc.get("custom_methods") or {}).keys())

    initial = str(doc.get("initial") or "").strip()
    transitions: list[dict[str, Any]] = list(doc.get("transitions") or [])

    if not initial:
        diagnostics.append({"level": "error", "message": "Initial state is empty."})

    # Validate custom method snippets syntactically
    for m_name, m_val in (doc.get("custom_methods") or {}).items():
        src = m_val.get("source", "") if isinstance(m_val, dict) else str(m_val)
        try:
            _validate_method_snippet(m_name, src)
        except ValueError as exc:
            diagnostics.append({"level": "error", "message": str(exc), "method": m_name})

    # Collect states, check missing guards/hooks, shadowed transitions, UI key conflicts
    all_states: set[str] = {initial} if initial else set()
    adj: dict[str, set[str]] = {}
    seen_fallback: dict[tuple[str, str], str] = {}
    ui_keys_by_state: dict[tuple[str, str], str] = {}
    incoming_writes: dict[str, set[str]] = {}

    for idx, t in enumerate(transitions):
        tid = str(t.get("id") or f"t{idx + 1}")
        from_list = t.get("from") or ["*"]
        ev = str(t.get("event") or "").strip()
        pre = str(t.get("pre") or "").strip() or None
        guard = str(t.get("guard") or "").strip() or None
        post = str(t.get("post") or "").strip() or None
        to_state = str(t.get("to") or ".").strip() or "."
        ui = t.get("ui")

        if not ev:
            diagnostics.append({"level": "error", "message": f"Transition {tid} has an empty event.", "transition_id": tid})

        if guard and guard not in builtin_guards and guard not in custom_methods:
            diagnostics.append({
                "level": "warning",
                "message": f"Guard '{guard}' is not built-in or defined as a custom method.",
                "transition_id": tid,
                "missing_method": {"name": guard, "role": "guard"},
            })

        for hook_role, hook_name in (("pre", pre), ("post", post)):
            if hook_name and hook_name not in builtin_hooks and hook_name not in custom_methods:
                diagnostics.append({
                    "level": "warning",
                    "message": f"Hook '{hook_name}' ({hook_role}) is not built-in or defined as a custom method.",
                    "transition_id": tid,
                    "missing_method": {"name": hook_name, "role": "hook"},
                })

        if to_state != ".":
            all_states.add(to_state)
            writes = incoming_writes.setdefault(to_state, set())
            for h in (pre, post):
                if h and h in builtin_hooks:
                    writes.update(builtin_hooks[h].get("writes") or [])
                elif h and h in custom_methods:
                    writes.add("__custom__")

        for src in from_list:
            if src != "*":
                all_states.add(src)
                if to_state != ".":
                    adj.setdefault(src, set()).add(to_state)

            # Shadowed transition check
            key_se = (src, ev)
            if key_se in seen_fallback:
                diagnostics.append({
                    "level": "warning",
                    "message": f"Transition '{src} - {ev}' ({tid}) is shadowed by earlier unguarded fallback ({seen_fallback[key_se]}).",
                    "transition_id": tid,
                })
            elif not guard:
                seen_fallback[key_se] = tid

            # UI key collision check on same state for different events
            if isinstance(ui, dict) and ui.get("key"):
                uk = (src, str(ui["key"]))
                prev_ev = ui_keys_by_state.get(uk)
                if prev_ev and prev_ev != ev:
                    diagnostics.append({
                        "level": "warning",
                        "message": f"UI key '{ui['key']}' in state '{src}' is bound to both '{prev_ev}' and '{ev}'.",
                        "transition_id": tid,
                    })
                else:
                    ui_keys_by_state[uk] = ev

    # Reachability check from initial
    reachable: set[str] = set()
    if initial:
        stack = [initial]
        while stack:
            cur = stack.pop()
            if cur in reachable:
                continue
            reachable.add(cur)
            for nxt in adj.get(cur, ()):
                if nxt not in reachable:
                    stack.append(nxt)
    # States targeted by wildcard `*` are also reachable
    for t in transitions:
        if "*" in (t.get("from") or []) and t.get("to") not in (None, "."):
            reachable.add(str(t["to"]))

    for st in sorted(all_states):
        if st not in reachable and st not in ("paused", "error"):
            diagnostics.append({
                "level": "warning",
                "message": f"State '{st}' is unreachable from initial state '{initial}'.",
                "state": st,
            })

    # ctx.target contract hint for navigating
    if "navigating" in all_states:
        nav_writes = incoming_writes.get("navigating", set())
        if "ctx.target" not in nav_writes and "__custom__" not in nav_writes:
            diagnostics.append({
                "level": "warning",
                "message": "State 'navigating' reads ctx.target, but no incoming transition sets ctx.target.",
                "state": "navigating",
            })

    return diagnostics
