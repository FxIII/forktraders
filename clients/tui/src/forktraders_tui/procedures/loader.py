"""Dynamic loader for user-provided `.py` ShipProcedure scripts."""

from __future__ import annotations

import importlib.util
import inspect
import uuid
from pathlib import Path
from typing import Any

from forktraders_tui.procedures.protocol import ShipProcedure


class ProcedureLoadError(RuntimeError):
    """Raised when a `.py` procedure script cannot be loaded or validated."""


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
