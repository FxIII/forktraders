"""M2 Block A tests: DefaultNavigationSimulator, navigation settings, and profile wiring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.domain.simulation import (
    NavigationSimulator,
    TransitEndpoint,
)
from forktraders.schemas.enums import (
    ShipConditionComponent,
    ShipConditionEventSymbol,
    ShipCrewRotation,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
    SystemType,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipCrew,
    ShipFuel,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipRegistration,
)
from forktraders.schemas.world import System, Waypoint
from forktraders.sim.default.catalog import SHIP_TEMPLATES
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.navigation import DefaultNavigationSimulator
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


def _make_waypoint(symbol: str, system_symbol: str, x: int, y: int) -> Waypoint:
    return Waypoint(
        symbol=symbol,
        type=WaypointType.PLANET,
        systemSymbol=system_symbol,
        x=x,
        y=y,
        orbitals=[],
        traits=[],
        isUnderConstruction=False,
    )


def _make_system(symbol: str, x: int, y: int) -> System:
    return System(
        symbol=symbol,
        sectorSymbol="X1",
        type=SystemType.ORANGE_STAR,
        x=x,
        y=y,
        waypoints=[],
        factions=[],
    )


def _make_ship(
    ship_type: ShipType = ShipType.SHIP_LIGHT_HAULER,
    *,
    frame_condition: float = 1.0,
    frame_integrity: float = 1.0,
    engine_condition: float = 1.0,
    reactor_condition: float = 1.0,
    flight_mode: ShipNavFlightMode = ShipNavFlightMode.CRUISE,
    departure_time: datetime | None = None,
    arrival_time: datetime | None = None,
) -> Ship:
    tpl = SHIP_TEMPLATES[ship_type]
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    dep = departure_time or now
    arr = arrival_time or (dep + timedelta(seconds=60))

    frame = tpl.frame.model_copy(
        update={"condition": frame_condition, "integrity": frame_integrity}
    )
    engine = tpl.engine.model_copy(update={"condition": engine_condition})
    reactor = tpl.reactor.model_copy(update={"condition": reactor_condition})

    wp_route = ShipNavRouteWaypoint(
        symbol="X1-A1-A1",
        type=WaypointType.PLANET,
        systemSymbol="X1-A1",
        x=0,
        y=0,
    )
    return Ship(
        symbol="TEST-1",
        registration=ShipRegistration(
            name="TEST-1",
            factionSymbol="COSMIC",
            role=ShipRole.HAULER,
        ),
        nav=ShipNav(
            systemSymbol="X1-A1",
            waypointSymbol="X1-A1-A1",
            route=ShipNavRoute(
                origin=wp_route,
                destination=wp_route,
                departureTime=dep,
                arrival=arr,
            ),
            status=ShipNavStatus.IN_ORBIT,
            flightMode=flight_mode,
        ),
        crew=ShipCrew(
            current=tpl.crew.required,
            required=tpl.crew.required,
            capacity=tpl.crew.capacity,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=frame,
        reactor=reactor,
        engine=engine,
        modules=list(tpl.modules),
        mounts=list(tpl.mounts),
        cargo=ShipCargo(capacity=tpl.frame.moduleSlots * 10, units=0, inventory=[]),
        fuel=ShipFuel(
            current=tpl.frame.fuelCapacity,
            capacity=tpl.frame.fuelCapacity,
        ),
        cooldown=Cooldown(shipSymbol="TEST-1", totalSeconds=0, remainingSeconds=0),
    )


def test_nav_settings_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ST_SIM_DEFAULT__NAV_MIN_TRANSIT_SECONDS", "5")
    monkeypatch.setenv("ST_SIM_DEFAULT__NAV_BURN_SPEED_MULTIPLIER", "3.0")
    monkeypatch.setenv("ST_SIM_DEFAULT__JUMP_BASE_COOLDOWN_SECONDS", "90")

    settings = DefaultSimSettings()
    assert settings.nav_min_transit_seconds == 5
    assert settings.nav_burn_speed_multiplier == 3.0
    assert settings.jump_base_cooldown_seconds == 90


async def test_profile_wires_default_navigation_simulator(surreal_db: AsyncSurreal) -> None:
    registry = create_default_registry()
    bundle = registry.build(AppSettings(sim_profile="default"), SimulationContext(db=surreal_db))
    assert isinstance(bundle.navigation, NavigationSimulator)
    assert isinstance(bundle.navigation, DefaultNavigationSimulator)


async def test_plan_navigate_flight_modes_and_euclidean_distance() -> None:
    sim = DefaultNavigationSimulator()
    ship = _make_ship()
    origin = _make_waypoint("X1-A1-A1", "X1-A1", 0, 0)
    dest = _make_waypoint("X1-A1-B2", "X1-A1", 30, 40)  # distance = 50
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)

    drift = await sim.plan_navigate(ship, origin, dest, ShipNavFlightMode.DRIFT, now)
    stealth = await sim.plan_navigate(ship, origin, dest, ShipNavFlightMode.STEALTH, now)
    cruise = await sim.plan_navigate(ship, origin, dest, ShipNavFlightMode.CRUISE, now)
    burn = await sim.plan_navigate(ship, origin, dest, ShipNavFlightMode.BURN, now)

    assert burn.duration_seconds < cruise.duration_seconds < stealth.duration_seconds < drift.duration_seconds
    assert drift.fuel_consumed < cruise.fuel_consumed < burn.fuel_consumed
    assert stealth.fuel_consumed == cruise.fuel_consumed
    assert cruise.wear.frame_condition_delta < 0.0
    assert burn.wear.frame_condition_delta < cruise.wear.frame_condition_delta
    assert cruise.events == ()


async def test_plan_navigate_zero_distance_and_zero_fuel_probe() -> None:
    sim = DefaultNavigationSimulator(DefaultSimSettings(nav_min_transit_seconds=3))
    probe = _make_ship(ShipType.SHIP_PROBE)
    origin = _make_waypoint("X1-A1-A1", "X1-A1", 10, 20)
    dest = _make_waypoint("X1-A1-B2", "X1-A1", 40, 60)
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)

    same_wp = await sim.plan_navigate(probe, origin, origin, ShipNavFlightMode.BURN, now)
    assert same_wp.duration_seconds == 3
    assert same_wp.fuel_consumed == 0
    assert same_wp.wear.frame_condition_delta == 0.0
    assert same_wp.events == ()

    probe_move = await sim.plan_navigate(probe, origin, dest, ShipNavFlightMode.BURN, now)
    assert probe_move.fuel_consumed == 0
    assert probe_move.duration_seconds >= 3


async def test_plan_navigate_condition_impact_and_events() -> None:
    sim = DefaultNavigationSimulator()
    healthy = _make_ship(frame_condition=1.0, frame_integrity=1.0, engine_condition=1.0)
    damaged = _make_ship(frame_condition=0.2, frame_integrity=0.5, engine_condition=0.2)
    origin = _make_waypoint("X1-A1-A1", "X1-A1", 0, 0)
    dest = _make_waypoint("X1-A1-B2", "X1-A1", 60, 80)
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)

    healthy_plan = await sim.plan_navigate(healthy, origin, dest, ShipNavFlightMode.CRUISE, now)
    damaged_plan = await sim.plan_navigate(damaged, origin, dest, ShipNavFlightMode.CRUISE, now)

    assert damaged_plan.duration_seconds > healthy_plan.duration_seconds
    event_symbols = {e.symbol for e in damaged_plan.events}
    event_components = {e.component for e in damaged_plan.events}
    assert ShipConditionEventSymbol.STRUCTURAL_STRESS_FRACTURES in event_symbols
    assert ShipConditionEventSymbol.THRUSTER_NOZZLE_WEAR in event_symbols
    assert ShipConditionComponent.FRAME in event_components
    assert ShipConditionComponent.ENGINE in event_components


async def test_plan_warp_uses_system_coordinates() -> None:
    sim = DefaultNavigationSimulator()
    ship = _make_ship(ShipType.SHIP_EXPLORER, reactor_condition=0.2)
    sys_a = _make_system("X1-A1", 0, 0)
    sys_b = _make_system("X1-B2", 60, 80)  # distance = 100
    wp_a = _make_waypoint("X1-A1-A1", "X1-A1", 0, 0)
    wp_b = _make_waypoint("X1-B2-B1", "X1-B2", 0, 0)
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)

    plan = await sim.plan_warp(
        ship,
        TransitEndpoint(waypoint=wp_a, system=sys_a),
        TransitEndpoint(waypoint=wp_b, system=sys_b),
        ShipNavFlightMode.CRUISE,
        now,
    )
    assert plan.duration_seconds >= 1
    assert plan.fuel_consumed == 100
    assert plan.wear.reactor_condition_delta < 0.0
    assert any(e.symbol == ShipConditionEventSymbol.REACTOR_OVERLOAD for e in plan.events)


async def test_recalculate_transit_mode_switches() -> None:
    sim = DefaultNavigationSimulator()
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    dep = now - timedelta(seconds=30)
    arr = now + timedelta(seconds=30)  # 60s total, 30s elapsed => 50% remaining
    ship = _make_ship(
        flight_mode=ShipNavFlightMode.CRUISE,
        departure_time=dep,
        arrival_time=arr,
    )
    sys_a = _make_system("X1-A1", 0, 0)
    origin = TransitEndpoint(waypoint=_make_waypoint("X1-A1-A1", "X1-A1", 0, 0), system=sys_a)
    dest = TransitEndpoint(waypoint=_make_waypoint("X1-A1-B2", "X1-A1", 60, 80), system=sys_a)

    to_burn = await sim.recalculate_transit(
        ship, origin, dest, ShipNavFlightMode.BURN, elapsed_seconds=30.0, now=now
    )
    to_cruise = await sim.recalculate_transit(
        ship, origin, dest, ShipNavFlightMode.CRUISE, elapsed_seconds=30.0, now=now
    )
    to_drift = await sim.recalculate_transit(
        ship, origin, dest, ShipNavFlightMode.DRIFT, elapsed_seconds=30.0, now=now
    )

    assert to_burn.remaining_seconds < to_cruise.remaining_seconds < to_drift.remaining_seconds
    assert to_burn.additional_fuel_consumed > 0
    assert to_cruise.additional_fuel_consumed == 0
    assert to_drift.additional_fuel_consumed == 0

    # Past arrival clamps to min transit seconds and 0 additional fuel
    past_end = await sim.recalculate_transit(
        ship, origin, dest, ShipNavFlightMode.BURN, elapsed_seconds=120.0, now=now
    )
    assert past_end.remaining_seconds == sim._settings.nav_min_transit_seconds
    assert past_end.additional_fuel_consumed == 0


async def test_plan_jump_cooldown_wear_and_events() -> None:
    sim = DefaultNavigationSimulator()
    ship = _make_ship(reactor_condition=0.2)
    sys_a = _make_system("X1-A1", 0, 0)
    sys_b = _make_system("X1-B2", 120, 160)  # distance = 200
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)

    same_sys = await sim.plan_jump(ship, sys_a, sys_a, now)
    assert same_sys.cooldown_seconds == sim._settings.jump_min_cooldown_seconds
    assert same_sys.wear.reactor_condition_delta == 0.0
    assert same_sys.events == ()

    jump = await sim.plan_jump(ship, sys_a, sys_b, now)
    assert jump.cooldown_seconds > sim._settings.jump_base_cooldown_seconds
    assert jump.wear.reactor_condition_delta < 0.0
    assert jump.wear.frame_condition_delta < 0.0
    assert any(e.symbol == ShipConditionEventSymbol.REACTOR_OVERLOAD for e in jump.events)
