"""Dynamic loader for user-provided `.py` ShipProcedure scripts."""

from __future__ import annotations

import importlib.util
import inspect
import os
import shlex
import shutil
import uuid
from pathlib import Path
from typing import Any

from forktraders_tui.procedures.protocol import ShipProcedure


class ProcedureLoadError(RuntimeError):
    """Raised when a `.py` procedure script cannot be loaded or validated."""


def default_procedures_dir() -> Path:
    """Return the default user procedures directory (`~/.config/forktraders-tui/procedures`)."""
    return Path.home() / ".config" / "forktraders-tui" / "procedures"


def seed_default_procedures(directory: Path | None = None) -> list[Path]:
    """Copy bundled procedure templates into `directory` if missing (never overwrites)."""
    target = directory if directory is not None else default_procedures_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return []
    templates_dir = Path(__file__).resolve().parent / "templates"
    created: list[Path] = []
    if templates_dir.is_dir():
        for src in sorted(templates_dir.glob("*.py")):
            if src.name.startswith("_"):
                continue
            dest = target / src.name
            if not dest.exists():
                try:
                    shutil.copy2(src, dest)
                    created.append(dest)
                except OSError:
                    continue
    return created


def resolve_editor() -> list[str]:
    """Return the command list for the user's preferred text editor."""
    raw = (os.environ.get("VISUAL") or os.environ.get("EDITOR") or "").strip()
    if raw:
        return shlex.split(raw)
    for candidate in ("nano", "vi"):
        if shutil.which(candidate):
            return [candidate]
    return ["vi"]


def discover_user_procedures(directory: Path | None = None) -> list[Path]:
    """Return sorted `.py` procedure scripts found in `directory` (or default dir)."""
    target = directory if directory is not None else default_procedures_dir()
    if not target.is_dir():
        return []
    return sorted(
        p for p in target.iterdir() if p.is_file() and p.suffix == ".py" and not p.name.startswith("_")
    )


def load_procedure_from_file(path: Path | str) -> ShipProcedure:
    """Dynamically load a `ShipProcedure` from a `.py` file via `importlib.util`.

    Resolution order:
    1. A module-level `create_procedure()` factory returning a `ShipProcedure`.
    2. A concrete class defined in the module implementing `ShipProcedure`
       (instantiated with no arguments).
    """
    file_path = Path(path).expanduser().resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"Procedure file not found: {file_path}")
    if file_path.suffix != ".py":
        raise ProcedureLoadError(f"Procedure file must be a .py script: {file_path}")

    module_name = f"forktraders_tui_user_proc_{file_path.stem}_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ProcedureLoadError(f"Could not create module spec for {file_path}")

    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise ProcedureLoadError(f"Failed executing {file_path}: {exc}") from exc

    factory = getattr(module, "create_procedure", None)
    if callable(factory):
        try:
            instance = factory()
        except Exception as exc:
            raise ProcedureLoadError(
                f"create_procedure() in {file_path} failed: {exc}"
            ) from exc
        if not isinstance(instance, ShipProcedure):
            raise ProcedureLoadError(
                f"create_procedure() in {file_path} did not return a ShipProcedure"
            )
        return instance

    for attr_name in dir(module):
        obj: Any = getattr(module, attr_name)
        if not inspect.isclass(obj):
            continue
        if obj.__module__ != module.__name__:
            continue
        if getattr(obj, "_is_protocol", False) or inspect.isabstract(obj):
            continue
        if (
            callable(getattr(obj, "on_start", None))
            and callable(getattr(obj, "on_event", None))
            and callable(getattr(obj, "on_stop", None))
        ):
            try:
                instance = obj()
            except Exception as exc:
                raise ProcedureLoadError(
                    f"Failed instantiating {obj.__name__} in {file_path}: {exc}"
                ) from exc
            if isinstance(instance, ShipProcedure):
                return instance

    raise ProcedureLoadError(
        f"No create_procedure() factory or ShipProcedure class found in {file_path}"
    )
