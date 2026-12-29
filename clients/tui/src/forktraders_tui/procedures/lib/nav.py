"""Navigation, fuel planning, and in-transit speedup helpers for ShipProcedures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import heapq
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


@dataclass(frozen=True, slots=True)
class RouteLeg:
    """Single hop in a planned multi-stop route."""

    from_waypoint: str
    to_waypoint: str
    flight_mode: str
    duration_seconds: int
    fuel_cost: int


@dataclass(frozen=True, slots=True)
class RoutePlan:
    """Fastest route result with waypoints, estimated final fuel, and total time."""

    waypoints: list[str]
    estimated_final_fuel: int
    estimated_seconds: float
    legs: tuple[RouteLeg, ...] = ()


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
    wp_by_sym = {str(w.get("symbol") or ""): w for w in ctx.wps if w.get("symbol")}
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
        ctx.wps,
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


def _can_refuel_at(
    wp: dict[str, Any],
    markets: dict[str, dict[str, Any]] | None,
) -> bool:
    sym = str(wp.get("symbol") or "")
    if markets and sym in markets:
        return _market_sells_fuel(markets[sym])
    traits = {
        str(t.get("symbol") or "")
        for t in wp.get("traits", [])
        if isinstance(t, dict)
    }
    return bool(traits & _REFUEL_TRAITS)


def _run_route_dijkstra(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    target_waypoint: str,
    *,
    modes: tuple[str, ...],
    markets: dict[str, dict[str, Any]] | None = None,
    origin_waypoint: str | None = None,
    initial_fuel: int | None = None,
    refuel_overhead_seconds: float = 2.0,
) -> RoutePlan | None:
    """Find the fastest route across `modes` (preferring faster mode per edge)."""
    start_sym = origin_waypoint or str(ship.get("nav", {}).get("waypointSymbol") or "")
    if not start_sym or not target_waypoint:
        return None

    fuel = ship.get("fuel", {}) if isinstance(ship.get("fuel"), dict) else {}
    fuel_current = int(fuel.get("current") or 0) if initial_fuel is None else max(0, int(initial_fuel))
    fuel_capacity = int(fuel.get("capacity") or 0)
    engine_speed = int(ship.get("engine", {}).get("speed") or 30)

    if start_sym == target_waypoint:
        return RoutePlan(
            waypoints=[],
            estimated_final_fuel=fuel_current,
            estimated_seconds=0.0,
            legs=(),
        )

    wp_by_sym = {str(w.get("symbol") or ""): w for w in waypoints if w.get("symbol")}
    if start_sym not in wp_by_sym or target_waypoint not in wp_by_sym:
        return None

    if fuel_capacity <= 0:
        dist = distance(wp_by_sym[start_sym], wp_by_sym[target_waypoint])
        mode = modes[0]
        dur = estimate_duration(dist, engine_speed, mode)
        return RoutePlan(
            waypoints=[target_waypoint],
            estimated_final_fuel=0,
            estimated_seconds=float(dur),
            legs=(RouteLeg(start_sym, target_waypoint, mode, dur, 0),),
        )

    refuel_syms = {
        sym for sym, wp in wp_by_sym.items() if _can_refuel_at(wp, markets)
    }
    candidate_nodes = sorted(refuel_syms | {target_waypoint})

    # State: (waypoint_symbol, refueled_at_start_flag)
    start_state = (start_sym, False)
    best_cost: dict[tuple[str, bool], float] = {start_state: 0.0}
    parent: dict[tuple[str, bool], tuple[tuple[str, bool], RouteLeg | None] | None] = {
        start_state: None
    }
    remaining_fuel_at: dict[tuple[str, bool], int] = {start_state: fuel_current}
    heap: list[tuple[float, str, bool]] = [(0.0, start_sym, False)]

    while heap:
        cost, cur_sym, refueled_here = heapq.heappop(heap)
        state = (cur_sym, refueled_here)
        if cost > best_cost.get(state, math.inf):
            continue
        if cur_sym == target_waypoint:
            legs: list[RouteLeg] = []
            cursor: tuple[str, bool] | None = state
            while cursor is not None and cursor != start_state:
                step = parent.get(cursor)
                if step is None:
                    break
                prev_state, leg = step
                if leg is not None:
                    legs.append(leg)
                cursor = prev_state
            legs.reverse()
            return RoutePlan(
                waypoints=[leg.to_waypoint for leg in legs],
                estimated_final_fuel=remaining_fuel_at[state],
                estimated_seconds=cost,
                legs=tuple(legs),
            )

        cur_wp = wp_by_sym[cur_sym]
        if cur_sym == start_sym and not refueled_here and cur_sym in refuel_syms:
            next_state = (start_sym, True)
            next_cost = cost + refuel_overhead_seconds
            if next_cost < best_cost.get(next_state, math.inf):
                best_cost[next_state] = next_cost
                parent[next_state] = (state, None)
                remaining_fuel_at[next_state] = fuel_capacity
                heapq.heappush(heap, (next_cost, start_sym, True))

        avail_fuel = fuel_capacity if (cur_sym != start_sym or refueled_here) else fuel_current

        for nxt_sym in candidate_nodes:
            if nxt_sym == cur_sym:
                continue
            dist = distance(cur_wp, wp_by_sym[nxt_sym])
            chosen_mode: str | None = None
            chosen_cost = 0
            chosen_dur = 0
            for mode in modes:
                needed = estimate_fuel(dist, mode, fuel_capacity=fuel_capacity)
                if needed <= avail_fuel:
                    dur = estimate_duration(dist, engine_speed, mode)
                    if chosen_mode is None or dur < chosen_dur:
                        chosen_mode = mode
                        chosen_cost = needed
                        chosen_dur = dur
            if chosen_mode is None:
                continue

            leg_time = float(chosen_dur)
            if nxt_sym != target_waypoint:
                leg_time += refuel_overhead_seconds
            nxt_state = (nxt_sym, False)
            nxt_cost = cost + leg_time
            if nxt_cost < best_cost.get(nxt_state, math.inf):
                best_cost[nxt_state] = nxt_cost
                parent[nxt_state] = (
                    state,
                    RouteLeg(cur_sym, nxt_sym, chosen_mode, chosen_dur, chosen_cost),
                )
                remaining_fuel_at[nxt_state] = avail_fuel - chosen_cost
                heapq.heappush(heap, (nxt_cost, nxt_sym, False))

    return None


def plan_burn_route(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    target_waypoint: str,
    *,
    markets: dict[str, dict[str, Any]] | None = None,
    origin_waypoint: str | None = None,
    refuel_overhead_seconds: float = 2.0,
) -> list[str] | None:
    """Find the fastest pure-BURN route (with refuel stops if needed) to `target_waypoint`.

    Returns the ordered list of waypoints to visit (`[stop1, ..., target_waypoint]`),
    `[]` if already at `target_waypoint`, or `None` if no pure-BURN path exists.
    """
    plan = _run_route_dijkstra(
        ship,
        waypoints,
        target_waypoint,
        modes=("BURN",),
        markets=markets,
        origin_waypoint=origin_waypoint,
        refuel_overhead_seconds=refuel_overhead_seconds,
    )
    return plan.waypoints if plan is not None else None


def plan_fastest_route(
    ship: dict[str, Any],
    waypoints: list[dict[str, Any]],
    target_waypoint: str,
    *,
    origin_waypoint: str | None = None,
    initial_fuel: int | None = None,
    markets: dict[str, dict[str, Any]] | None = None,
    refuel_overhead_seconds: float = 2.0,
) -> RoutePlan | None:
    """Find the fastest route using `BURN` and `CRUISE` edges (with refuel stops if faster).

    Returns a `RoutePlan(waypoints, estimated_final_fuel, estimated_seconds, legs)`,
    or `None` if unreachable within `CRUISE`/`BURN` range.
    """
    return _run_route_dijkstra(
        ship,
        waypoints,
        target_waypoint,
        modes=("BURN", "CRUISE"),
        markets=markets,
        origin_waypoint=origin_waypoint,
        initial_fuel=initial_fuel,
        refuel_overhead_seconds=refuel_overhead_seconds,
    )
