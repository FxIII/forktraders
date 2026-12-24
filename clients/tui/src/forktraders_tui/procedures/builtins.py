"""Built-in autonomous ShipProcedure implementations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from forktraders_tui.procedures.protocol import ShipProcedure
from forktraders_tui.procedures.templates.auto_miner import AutoMiner
from forktraders_tui.procedures.templates.auto_siphoner import AutoSiphoner
from forktraders_tui.procedures.templates.probe_scout import ProbeScout


@dataclass(frozen=True, slots=True)
class BuiltinProcedureInfo:
    """Metadata describing a built-in procedure available in `ProcedureModal`."""

    name: str
    description: str
    factory: Callable[[], ShipProcedure]


BUILTIN_PROCEDURES: dict[str, BuiltinProcedureInfo] = {
    "auto_miner": BuiltinProcedureInfo(
        name="auto_miner",
        description="Mine asteroids (with survey if equipped), sell at nearest market & refuel.",
        factory=AutoMiner,
    ),
    "auto_siphoner": BuiltinProcedureInfo(
        name="auto_siphoner",
        description="Siphon nearest gas giant, sell cargo at nearest market & refuel.",
        factory=AutoSiphoner,
    ),
    "probe_scout": BuiltinProcedureInfo(
        name="probe_scout",
        description="Cycle through MARKETPLACE/SHIPYARD waypoints to keep intel fresh.",
        factory=ProbeScout,
    ),
}


def list_builtin_procedures() -> list[BuiltinProcedureInfo]:
    """Return metadata for all bundled procedures."""
    return list(BUILTIN_PROCEDURES.values())


def create_builtin_procedure(name: str) -> ShipProcedure:
    """Instantiate a built-in procedure by name, raising KeyError if unknown."""
    info = BUILTIN_PROCEDURES.get(name)
    if info is None:
        raise KeyError(f"Unknown built-in procedure: {name}")
    return info.factory()


def get_builtin_procedure(name: str) -> ShipProcedure | None:
    """Instantiate a built-in procedure by name, or return None if unknown."""
    info = BUILTIN_PROCEDURES.get(name)
    return info.factory() if info else None


__all__ = [
    "AutoMiner",
    "AutoSiphoner",
    "BUILTIN_PROCEDURES",
    "BuiltinProcedureInfo",
    "ProbeScout",
    "create_builtin_procedure",
    "get_builtin_procedure",
    "list_builtin_procedures",
]
