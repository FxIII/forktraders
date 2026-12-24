"""Navigation, fuel planning, and in-transit speedup helpers for ShipProcedures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from forktraders_tui.procedures.protocol import ProcedureContext

# Standard SpaceTraders v2 flight mode duration multipliers (inverse speed factor).
_MODE_DURATION_FACTOR: dict[str, float] = {
    "CRUISE": 25.0,
    "DRIFT": 250.0,
    "BURN": 12.5,
    "STEALTH": 30.0,
}

_REFUEL_TRAITS = {"MARKETPLACE", "FUEL_STATION"}


@dataclass(frozen=True, slots=True)
class SpeedupPlan:
    """Scheduled in-transit `patch_nav` plan to switch to a faster flight mode."""

    target_mode: str
    wait_seconds: float
    remaining_distance: float
    estimated_extra_fuel: int


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def distance(wp_a: dict[str, Any], wp_b: dict[str, Any]) -> float:
    """Return Euclidean distance between two waypoint dicts."""
    ax = float(wp_a.get("x", 0))
    ay = float(wp_a.get("y", 0))
    bx = float(wp_b.get("x", 0))
    by = float(wp_b.get("y", 0))
    return math.hypot(bx - ax, by - ay)


def estimate_fuel(
    dist: float,
    flight_mode: str = "CRUISE",
    *,
    fuel_capacity: int = 1,
) -> int:
    """Estimate SpaceTraders v2 fuel cost for `dist` and `flight_mode`."""
    if fuel_capacity <= 0:
        return 0
    mode = flight_mode.upper()
    rounded = max(1, round(dist))
    if mode == "DRIFT":
        return 1
    if mode == "BURN":
        return 2 * rounded
    return rounded


def estimate_duration(dist: float, engine_speed: int, flight_mode: str = "CRUISE") -> int:
    """Estimate transit duration in seconds."""
    speed = max(1, int(engine_speed))
    factor = _MODE_DURATION_FACTOR.get(flight_mode.upper(), 25.0)
    return max(1, round(max(1.0, dist) * (factor / speed) + 15.0))


def choose_flight_mode(
    ship: dict[str, Any],
    dist: float,
    *,
    prefer_fast: bool = True,
    fuel_reserve: int = 0,
) -> str:
    """Select the fastest affordable flight mode (`BURN` / `CRUISE` / `DRIFT`)."""
    fuel = ship.get("fuel", {})
    capacity = int(fuel.get("capacity") or 0)
    if capacity <= 0:
        return "BURN" if prefer_fast else "CRUISE"

    available = max(0, int(fuel.get("current") or 0) - max(0, fuel_reserve))
    candidates = ("BURN", "CRUISE", "DRIFT") if prefer_fast else ("CRUISE", "DRIFT")
    for mode in candidates:
        if estimate_fuel(dist, mode, fuel_capacity=capacity) <= available:
            return mode
    return "DRIFT"


def _waypoint_has_trait(wp: dict[str, Any], traits: set[str]) -> bool:
    for trait in wp.get("traits", []):
        if isinstance(trait, dict) and str(trait.get("symbol") or "") in traits:
            return True
    return False


def _market_sells_fuel(market: dict[str, Any] | None) -> bool:
    if not isinstance(market, dict):
        return False
    for key in ("tradeGoods", "exports", "exchange", "imports"):
        for item in market.get(key, []):
            if isinstance(item, dict) and item.get("symbol") == "FUEL":
                return True
    return False


def find_nearest_refuel(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    markets: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Find the nearest waypoint likely to sell FUEL (preferring known FUEL markets)."""
    current_sym = str(ship.get("nav", {}).get("waypointSymbol") or "")
    wp_by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
    origin = wp_by_sym.get(current_sym)

    candidates = [w for w in waypoints if _waypoint_has_trait(w, _REFUEL_TRAITS)]
    if not candidates:
        return None

    def _sort_key(wp: dict[str, Any]) -> tuple[int, float]:
        sym = str(wp.get("symbol") or "")
        known_fuel = 0 if (markets and _market_sells_fuel(markets.get(sym))) else 1
        dist = distance(origin, wp) if origin is not None else 0.0
        return (known_fuel, dist)

    return min(candidates, key=_sort_key)


def plan_in_transit_speedup(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    target_mode: str = "CRUISE",
    *,
    now: datetime | None = None,
    fuel_reserve: int = 1,
) -> SpeedupPlan | None:
    """Compute when an `IN_TRANSIT` ship can switch to `target_mode` with available fuel."""
    nav = ship.get("nav", {})
    if nav.get("status") != "IN_TRANSIT":
        return None

    target = target_mode.upper()
    current_mode = str(nav.get("flightMode") or "CRUISE").upper()
    if current_mode == target:
        return None
    if _MODE_DURATION_FACTOR.get(target, 25.0) >= _MODE_DURATION_FACTOR.get(current_mode, 25.0):
        return None

    fuel = ship.get("fuel", {})
    capacity = int(fuel.get("capacity") or 0)
    if capacity <= 0:
        return None

    available_fuel = max(0, int(fuel.get("current") or 0) - max(0, fuel_reserve))
    if available_fuel <= 0:
        return None

    route = nav.get("route", {})
    dep_dt = _parse_iso(route.get("departureTime"))
    arr_dt = _parse_iso(route.get("arrival"))
    if dep_dt is None or arr_dt is None or arr_dt <= dep_dt:
        return None

    wp_by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
    origin_wp = wp_by_sym.get(str(route.get("origin", {}).get("symbol") or ""))
    dest_wp = wp_by_sym.get(str(route.get("destination", {}).get("symbol") or ""))
    if origin_wp is None or dest_wp is None:
        return None

    total_dist = distance(origin_wp, dest_wp)
    if total_dist <= 0:
        return None

    max_dist_for_fuel = float(available_fuel // 2 if target == "BURN" else available_fuel)
    if max_dist_for_fuel < 1.0:
        return None

    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    total_sec = (arr_dt - dep_dt).total_seconds()
    elapsed_sec = max(0.0, (ref_now - dep_dt).total_seconds())
    remaining_sec_now = max(0.0, (arr_dt - ref_now).total_seconds())
    if remaining_sec_now <= 1.0:
        return None

    # Distance remaining decreases linearly from total_dist (t=0) to 0 (t=total_sec).
    needed_fraction = min(1.0, max_dist_for_fuel / total_dist)
    switch_elapsed = total_sec * (1.0 - needed_fraction)
    wait_seconds = max(0.0, switch_elapsed - elapsed_sec)
    if wait_seconds >= remaining_sec_now - 1.0:
        return None

    rem_dist_at_switch = total_dist * max(0.0, 1.0 - (elapsed_sec + wait_seconds) / total_sec)
    est_fuel = estimate_fuel(rem_dist_at_switch, target, fuel_capacity=capacity)
    if est_fuel > available_fuel:
        return None

    return SpeedupPlan(
        target_mode=target,
        wait_seconds=wait_seconds,
        remaining_distance=rem_dist_at_switch,
        estimated_extra_fuel=est_fuel,
    )


async def ensure_in_orbit(ctx: ProcedureContext) -> bool:
    """Put the ship in orbit if currently `DOCKED`. Returns False if `IN_TRANSIT`."""
    status = ctx.ship.get("nav", {}).get("status")
    if status == "IN_ORBIT":
        return True
    if status == "IN_TRANSIT":
        return False
    await ctx.orbit()
    return ctx.ship.get("nav", {}).get("status") == "IN_ORBIT"


async def ensure_docked(ctx: ProcedureContext) -> bool:
    """Dock the ship if currently `IN_ORBIT`. Returns False if `IN_TRANSIT`."""
    status = ctx.ship.get("nav", {}).get("status")
    if status == "DOCKED":
        return True
    if status == "IN_TRANSIT":
        return False
    await ctx.dock()
    return ctx.ship.get("nav", {}).get("status") == "DOCKED"


async def refuel_if_needed(
    ctx: ProcedureContext,
    *,
    min_ratio: float = 0.25,
    units: int | None = None,
) -> bool:
    """Refuel if fuel is below `min_ratio` (skips `PROBE` ships with capacity 0)."""
    fuel = ctx.ship.get("fuel", {})
    capacity = int(fuel.get("capacity") or 0)
    current = int(fuel.get("current") or 0)
    if capacity <= 0 or current >= capacity * min_ratio:
        return False
    if not await ensure_docked(ctx):
        return False
    await ctx.refuel(units=units)
    return True


async def navigate_with_recovery(
    ctx: ProcedureContext,
    target_waypoint: str,
    *,
    prefer_fast: bool = True,
    schedule_speedup: bool = True,
) -> SpeedupPlan | None:
    """Navigate to `target_waypoint`, choosing affordable mode and scheduling mid-flight speedup."""
    wp_by_sym = {str(w.get("symbol") or ""): w for w in ctx.waypoints if w.get("symbol")}
    current_sym = str(ctx.ship.get("nav", {}).get("waypointSymbol") or "")
    if current_sym == target_waypoint:
        return None
    if not await ensure_in_orbit(ctx):
        return None

    origin_wp = wp_by_sym.get(current_sym)
    dest_wp = wp_by_sym.get(target_waypoint)
    dist = distance(origin_wp, dest_wp) if (origin_wp and dest_wp) else 0.0
    desired_mode = choose_flight_mode(ctx.ship, dist, prefer_fast=prefer_fast)

    current_mode = str(ctx.ship.get("nav", {}).get("flightMode") or "CRUISE").upper()
    if current_mode != desired_mode:
        await ctx.patch_nav(desired_mode)

    await ctx.navigate(target_waypoint)

    if not schedule_speedup or not prefer_fast:
        return None

    # If we had to start in DRIFT or CRUISE due to low fuel, schedule mid-flight upgrade.
    target_upgrade = "BURN" if desired_mode == "CRUISE" else ("CRUISE" if desired_mode == "DRIFT" else None)
    if target_upgrade is None:
        return None

    plan = plan_in_transit_speedup(
        ctx.ship,
        ctx.waypoints,
        target_mode=target_upgrade,
        now=ctx.now,
    )
    if plan is None:
        return None

    async def _do_speedup(inner_ctx: ProcedureContext) -> None:
        if inner_ctx.ship.get("nav", {}).get("status") != "IN_TRANSIT":
            return
        inner_ctx.log(
            f"Speedup -> {plan.target_mode} (~{plan.remaining_distance:.0f}u left)"
        )
        await inner_ctx.patch_nav(plan.target_mode)

    ctx.schedule_after(plan.wait_seconds, _do_speedup)
    return plan
