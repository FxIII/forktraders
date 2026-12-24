"""Mining, asteroid selection, and survey helpers for ShipProcedures."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from forktraders_tui.procedures.lib.nav import distance

_ASTEROID_TYPES = {"ENGINEERED_ASTEROID", "ASTEROID", "ASTEROID_BASE"}


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def is_stripped(waypoint: dict[str, Any]) -> bool:
    """Return True if `waypoint` currently carries the `STRIPPED` modifier."""
    for mod in waypoint.get("modifiers", []):
        if isinstance(mod, dict) and mod.get("symbol") == "STRIPPED":
            return True
    return False


def cargo_free(ship: dict[str, Any]) -> int:
    """Return remaining cargo capacity in units."""
    cargo = ship.get("cargo", {})
    capacity = int(cargo.get("capacity") or 0)
    units = int(cargo.get("units") or 0)
    return max(0, capacity - units)


def has_mount(ship: dict[str, Any], symbol_prefix: str) -> bool:
    """Return True if `ship` has any mount whose symbol starts with `symbol_prefix`."""
    for mount in ship.get("mounts", []):
        if isinstance(mount, dict) and str(mount.get("symbol") or "").startswith(symbol_prefix):
            return True
    return False


def pick_best_asteroid(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    *,
    exclude_stripped: bool = True,
    preferred_traits: set[str] | None = None,
) -> dict[str, Any] | None:
    """Pick the nearest suitable mining waypoint, avoiding `STRIPPED` if requested."""
    current_sym = str(ship.get("nav", {}).get("waypointSymbol") or "")
    wp_by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
    origin = wp_by_sym.get(current_sym)

    candidates = [
        w
        for w in waypoints
        if str(w.get("type") or "") in _ASTEROID_TYPES
        and (not exclude_stripped or not is_stripped(w))
    ]
    if not candidates:
        return None

    def _score(wp: dict[str, Any]) -> tuple[int, float]:
        traits = {
            str(t.get("symbol") or "")
            for t in wp.get("traits", [])
            if isinstance(t, dict)
        }
        trait_matches = len(traits & preferred_traits) if preferred_traits else 0
        dist = distance(origin, wp) if origin is not None else 0.0
        return (-trait_matches, dist)

    return min(candidates, key=_score)


def is_survey_valid(
    survey: dict[str, Any],
    waypoint_symbol: str,
    *,
    now: datetime | None = None,
) -> bool:
    """Return True if `survey` matches `waypoint_symbol` and has not expired."""
    if str(survey.get("symbol") or "") != waypoint_symbol:
        return False
    exp = _parse_iso(survey.get("expiration"))
    if exp is None:
        return False
    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    return exp > ref_now


def pick_best_survey(
    surveys: list[dict[str, Any]],
    waypoint_symbol: str,
    *,
    preferred_goods: set[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Pick the highest-value non-expired survey for `waypoint_symbol`."""
    valid = [s for s in surveys if is_survey_valid(s, waypoint_symbol, now=now)]
    if not valid:
        return None

    size_rank = {"LARGE": 3, "MODERATE": 2, "SMALL": 1}

    def _score(survey: dict[str, Any]) -> tuple[int, int]:
        deposits = survey.get("deposits", [])
        if preferred_goods:
            matches = sum(
                1
                for d in deposits
                if isinstance(d, dict) and str(d.get("symbol") or "") in preferred_goods
            )
        else:
            matches = len(deposits)
        rank = size_rank.get(str(survey.get("size") or "").upper(), 0)
        return (matches, rank)

    return max(valid, key=_score)
