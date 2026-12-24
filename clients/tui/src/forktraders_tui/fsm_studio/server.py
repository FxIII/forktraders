"""Local HTTP server & CLI for ForkTraders FSM Studio (stdlib only, 127.0.0.1)."""

from __future__ import annotations

import argparse
import json
import re
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from forktraders_tui.fsm_studio.model import (
    builtin_catalog,
    is_valid_filename,
    parse_procedure_file,
    serialize_procedure_source,
    validate_procedure,
)
from forktraders_tui.procedures.loader import (
    default_procedures_dir,
    seed_default_procedures,
)

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "procedures" / "templates"


def _camel_case(stem: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", stem) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "CustomProcedure"


class FsmStudioApp:
    """Backend service managing template & user `.py` FSM procedures."""

    def __init__(
        self,
        *,
        procedures_dir: Path | None = None,
        templates_dir: Path | None = None,
    ) -> None:
        self.procedures_dir = (
            procedures_dir if procedures_dir is not None else default_procedures_dir()
        )
        self.templates_dir = templates_dir if templates_dir is not None else _TEMPLATES_DIR

    def _dir_for_source(self, source_kind: str) -> Path:
        if source_kind == "template":
            return self.templates_dir
        if source_kind == "user":
            return self.procedures_dir
        raise ValueError(f"Unknown procedure source: {source_kind!r}")

    def list_procedures(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for source_kind, directory, readonly in (
            ("user", self.procedures_dir, False),
            ("template", self.templates_dir, True),
        ):
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_") or not is_valid_filename(path.name):
                    continue
                doc = parse_procedure_file(path, source_kind=source_kind, readonly=readonly)
                items.append({
                    "filename": path.name,
                    "source_kind": source_kind,
                    "readonly": readonly,
                    "class_name": doc.get("class_name") or path.stem,
                    "name": doc.get("name") or path.stem,
                    "initial": doc.get("initial") or "ready",
                    "transition_count": len(doc.get("transitions") or []),
                    "custom_method_count": len(doc.get("custom_methods") or {}),
                    "has_errors": any(
                        d.get("level") == "error" for d in (doc.get("diagnostics") or [])
                    ),
                    "fleet_topics": doc.get("fleet_topics") or [],
                })
        return items

    def get_catalog(self) -> dict[str, Any]:
        cat = builtin_catalog()
        topics: set[str] = set()
        for item in self.list_procedures():
            topics.update(item.get("fleet_topics") or [])
        cat["fleet_topics"] = sorted(topics)
        cat["procedures_dir"] = str(self.procedures_dir)
        return cat

    def get_procedure(self, source_kind: str, filename: str) -> dict[str, Any]:
        if not is_valid_filename(filename):
            raise ValueError(f"Invalid filename: {filename!r}")
        directory = self._dir_for_source(source_kind)
        path = directory / filename
        if not path.is_file():
            raise FileNotFoundError(f"Procedure not found: {source_kind}/{filename}")
        return parse_procedure_file(
            path,
            source_kind=source_kind,
            readonly=(source_kind == "template"),
        )

    def create_user_procedure(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_name = str(payload.get("filename") or payload.get("name") or "").strip()
        if not raw_name:
            raise ValueError("Procedure name is required.")
        if not raw_name.endswith(".py"):
            raw_name = f"{raw_name}.py"
        if not is_valid_filename(raw_name):
            raise ValueError(
                "Filename must start with a letter and contain only letters, digits, underscores."
            )

        self.procedures_dir.mkdir(parents=True, exist_ok=True)
        dest = self.procedures_dir / raw_name
        if dest.exists():
            raise FileExistsError(f"Procedure '{raw_name}' already exists.")

        clone_from = payload.get("clone_from")
        stem = dest.stem
        class_name = str(payload.get("class_name") or _camel_case(stem)).strip()

        if isinstance(clone_from, dict) and clone_from.get("filename"):
            src_kind = str(clone_from.get("source_kind") or "template")
            src_doc = self.get_procedure(src_kind, str(clone_from["filename"]))
            spec = {
                "class_name": class_name,
                "base_class": src_doc.get("base_class") or "SpaceTradersFSM",
                "name": stem,
                "initial": src_doc.get("initial") or "ready",
                "transitions": src_doc.get("transitions") or [],
                "custom_methods": src_doc.get("custom_methods") or {},
            }
            content = serialize_procedure_source(None, spec)
        else:
            spec = {
                "class_name": class_name,
                "base_class": "SpaceTradersFSM",
                "name": stem,
                "initial": "ready",
                "transitions": [
                    {
                        "from": ["ready"],
                        "event": "start",
                        "guard": None,
                        "post": None,
                        "to": "paused",
                    },
                    {
                        "from": ["*"],
                        "event": "pause",
                        "guard": None,
                        "post": None,
                        "to": "paused",
                        "ui": {"key": "p", "label": "Pause"},
                    },
                    {
                        "from": ["paused", "error"],
                        "event": "resume",
                        "guard": None,
                        "post": None,
                        "to": "ready",
                        "ui": {"key": "r", "label": "Resume"},
                    },
                ],
                "custom_methods": {},
            }
            content = serialize_procedure_source(None, spec)

        dest.write_text(content, encoding="utf-8")
        return parse_procedure_file(dest, source_kind="user", readonly=False)

    def save_user_procedure(self, filename: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not is_valid_filename(filename):
            raise ValueError(f"Invalid filename: {filename!r}")
        self.procedures_dir.mkdir(parents=True, exist_ok=True)
        path = self.procedures_dir / filename
        existing = path.read_text(encoding="utf-8") if path.is_file() else None
        content = serialize_procedure_source(existing, payload)
        tmp_path = path.with_suffix(".py.tmp")
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(path)
        return parse_procedure_file(path, source_kind="user", readonly=False)

    def delete_user_procedure(self, filename: str) -> None:
        if not is_valid_filename(filename):
            raise ValueError(f"Invalid filename: {filename!r}")
        path = self.procedures_dir / filename
        if not path.is_file():
            raise FileNotFoundError(f"User procedure not found: {filename}")
        path.unlink()

    def validate_spec(self, payload: dict[str, Any]) -> dict[str, Any]:
        diagnostics = validate_procedure(payload)
        preview_source: str | None = None
        serialize_error: str | None = None
        try:
            preview_source = serialize_procedure_source(None, payload)
        except Exception as exc:
            serialize_error = str(exc)
            diagnostics.append({"level": "error", "message": serialize_error})
        return {
            "diagnostics": diagnostics,
            "preview_source": preview_source,
            "valid": not any(d.get("level") == "error" for d in diagnostics),
        }

    def handle_http(
        self,
        method: str,
        raw_path: str,
        body_bytes: bytes = b"",
    ) -> tuple[int, str, bytes]:
        """Dispatch an HTTP request and return `(status, content_type, body_bytes)`."""
        path = urlparse(raw_path).path
        parts = [p for p in path.split("/") if p]

        def _json(status: int, data: Any) -> tuple[int, str, bytes]:
            return (
                int(status),
                "application/json; charset=utf-8",
                json.dumps(data, ensure_ascii=False).encode("utf-8"),
            )

        def _parse_body() -> dict[str, Any]:
            data = json.loads((body_bytes or b"{}").decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        try:
            if method == "GET":
                if path in ("/", "/index.html"):
                    index_file = _STATIC_DIR / "index.html"
                    return (int(HTTPStatus.OK), "text/html; charset=utf-8", index_file.read_bytes())
                if path == "/api/catalog":
                    return _json(HTTPStatus.OK, self.get_catalog())
                if path == "/api/procedures":
                    return _json(HTTPStatus.OK, {"procedures": self.list_procedures()})
                if len(parts) == 4 and parts[0] == "api" and parts[1] == "procedures":
                    return _json(HTTPStatus.OK, self.get_procedure(parts[2], parts[3]))
                return _json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            if method == "POST":
                body = _parse_body()
                if path == "/api/procedures/user":
                    return _json(HTTPStatus.CREATED, self.create_user_procedure(body))
                if path == "/api/validate":
                    return _json(HTTPStatus.OK, self.validate_spec(body))
                return _json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            if method == "PUT":
                if len(parts) == 4 and parts[:3] == ["api", "procedures", "user"]:
                    body = _parse_body()
                    return _json(HTTPStatus.OK, self.save_user_procedure(parts[3], body))
                return _json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            if method == "DELETE":
                if len(parts) == 4 and parts[:3] == ["api", "procedures", "user"]:
                    self.delete_user_procedure(parts[3])
                    return _json(HTTPStatus.OK, {"deleted": parts[3]})
                return _json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            return _json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": f"Unsupported method: {method}"})
        except FileExistsError as exc:
            return _json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except FileNotFoundError as exc:
            return _json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            return _json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:
            return _json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def _make_handler(app: FsmStudioApp) -> type[BaseHTTPRequestHandler]:
    class StudioRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            status, content_type, payload = app.handle_http(method, self.path, body)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch("DELETE")

    return StudioRequestHandler


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    procedures_dir: Path | None = None,
    templates_dir: Path | None = None,
) -> ThreadingHTTPServer:
    """Create a configured `ThreadingHTTPServer` for FSM Studio."""
    app = FsmStudioApp(procedures_dir=procedures_dir, templates_dir=templates_dir)
    return ThreadingHTTPServer((host, port), _make_handler(app))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="forktraders-fsm-studio",
        description="Local web visual editor for ForkTraders YamlFSM procedures.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument(
        "--procedures-dir",
        type=Path,
        default=None,
        help="User procedures directory (default: ~/.config/forktraders-tui/procedures)",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not automatically open the browser",
    )
    args = parser.parse_args(argv)

    target_dir = args.procedures_dir or default_procedures_dir()
    seed_default_procedures(target_dir)

    server = create_server(host=args.host, port=args.port, procedures_dir=target_dir)
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}"
    print(f"ForkTraders FSM Studio running at {url}")
    print(f"User procedures: {target_dir}")
    print("Press Ctrl+C to stop.")
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping FSM Studio.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
