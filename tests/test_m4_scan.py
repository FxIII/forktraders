"""Tests for M4 Block C: FleetScanService (bounding-box queries, DTO projection, stealth & lazy visibility)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.db.client import record_id
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ExplorationSimulator, ScanProfile, ScanScope
from forktraders.schemas.enums import (
    FactionSymbol,
    ShipCrewRotation,
    ShipEngineSymbol,
    ShipFrameSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipReactorSymbol,
    ShipRole,
    SystemType,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    ScannedShip,
    ScannedSystem,
    ScannedWaypoint,
    Ship,
    ShipCargo,
    ShipCrew,
    ShipEngine,
    ShipFrame,
    ShipFuel,
    ShipMount,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipReactor,
    ShipRegistration,
    ShipRequirements,
)
from forktraders.schemas.world import Chart, Waypoint, WaypointTrait
from forktraders.services.fleet_scan import FleetScanService


class FakeExplorationSimulator:
    """Deterministic ExplorationSimulator for testing FleetScanService."""

    def __init__(
        self,
        *,
        system_range: int = 100,
        waypoint_range: int = 100,
        ship_range: int = 100,
        cooldown_seconds: int = 60,
        stealth_max_distance: float = 15.0,
    ) -> None:
        self.system_range = system_range
        self.waypoint_range = waypoint_range
        self.ship_range = ship_range
        self.cooldown_seconds = cooldown_seconds
        self.stealth_max_distance = stealth_max_distance
        self.profile_calls: list[tuple[str, ScanScope]] = []
        self.detection_calls: list[tuple[str, str, float, ShipNavStatus, ShipNavFlightMode]] = []

    async def get_scan_profile(
        self,
        ship: Ship,
        scope: ScanScope,
        now: datetime,
    ) -> ScanProfile:
        self.profile_calls.append((ship.symbol, scope))
        if scope == ScanScope.SYSTEM:
            return ScanProfile(max_distance=self.system_range, cooldown_seconds=self.cooldown_seconds)
        if scope == ScanScope.WAYPOINT:
            return ScanProfile(max_distance=self.waypoint_range, cooldown_seconds=self.cooldown_seconds)
        return ScanProfile(max_distance=self.ship_range, cooldown_seconds=self.cooldown_seconds)

    async def is_ship_detected(
        self,
        scanner: Ship,
        target: Ship,
        distance: float,
        now: datetime,
    ) -> bool:
        self.detection_calls.append(
            (scanner.symbol, target.symbol, distance, target.nav.status, target.nav.flightMode)
        )
        if target.nav.flightMode == ShipNavFlightMode.STEALTH:
            return distance <= self.stealth_max_distance
        return True

    async def evaluate_chart_reward(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
    ) -> int:
        return 1000


assert isinstance(FakeExplorationSimulator(), ExplorationSimulator)


def _sensor_mount(symbol: ShipMountSymbol = ShipMountSymbol.MOUNT_SENSOR_ARRAY_II) -> ShipMount:
    return ShipMount(
        symbol=symbol,
        name="Sensor Array II",
        description="Advanced sensor array.",
        strength=2,
        requirements=ShipRequirements(power=2, crew=2),
    )


def _mining_mount() -> ShipMount:
    return ShipMount(
        symbol=ShipMountSymbol.MOUNT_MINING_LASER_I,
        name="Mining Laser I",
        description="Basic mining laser.",
        strength=10,
        requirements=ShipRequirements(power=1, crew=1),
    )


def _make_ship(
    *,
    symbol: str,
    system_symbol: str,
    waypoint_symbol: str,
    x: int = 0,
    y: int = 0,
    status: ShipNavStatus = ShipNavStatus.IN_ORBIT,
    flight_mode: ShipNavFlightMode = ShipNavFlightMode.CRUISE,
    origin_symbol: str | None = None,
    origin_system: str | None = None,
    origin_x: int | None = None,
    origin_y: int | None = None,
    departure_time: datetime | None = None,
    arrival_time: datetime | None = None,
    mounts: list[ShipMount] | None = None,
    cooldown: Cooldown | None = None,
    now: datetime,
) -> Ship:
    dest_wp = ShipNavRouteWaypoint(
        symbol=waypoint_symbol,
        type=WaypointType.PLANET,
        systemSymbol=system_symbol,
        x=x,
        y=y,
    )
    orig_wp = ShipNavRouteWaypoint(
        symbol=origin_symbol or waypoint_symbol,
        type=WaypointType.PLANET,
        systemSymbol=origin_system or system_symbol,
        x=origin_x if origin_x is not None else x,
        y=origin_y if origin_y is not None else y,
    )
    return Ship(
        symbol=symbol,
        registration=ShipRegistration(
            name=symbol,
            factionSymbol=FactionSymbol.COSMIC.value,
            role=ShipRole.EXPLORER,
        ),
        nav=ShipNav(
            systemSymbol=system_symbol,
            waypointSymbol=waypoint_symbol,
            route=ShipNavRoute(
                origin=orig_wp,
                destination=dest_wp,
                departureTime=departure_time or now,
                arrival=arrival_time or now,
            ),
            status=status,
            flightMode=flight_mode,
        ),
        crew=ShipCrew(
            current=10,
            required=10,
            capacity=20,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=ShipFrame(
            symbol=ShipFrameSymbol.FRAME_EXPLORER,
            name="Explorer",
            condition=1.0,
            integrity=1.0,
            description="Explorer frame.",
            moduleSlots=4,
            mountingPoints=3,
            fuelCapacity=400,
            requirements=ShipRequirements(power=1, crew=2),
            quality=1.0,
        ),
        reactor=ShipReactor(
            symbol=ShipReactorSymbol.REACTOR_FUSION_I,
            name="Fusion I",
            condition=1.0,
            integrity=1.0,
            description="Fusion reactor.",
            powerOutput=40,
            requirements=ShipRequirements(crew=4),
            quality=1.0,
        ),
        engine=ShipEngine(
            symbol=ShipEngineSymbol.ENGINE_ION_DRIVE_II,
            name="Ion Drive II",
            condition=1.0,
            integrity=1.0,
            description="Ion drive.",
            speed=30,
            requirements=ShipRequirements(power=6, crew=4),
            quality=1.0,
        ),
        modules=[],
        mounts=mounts if mounts is not None else [_sensor_mount()],
        cargo=ShipCargo(capacity=40, units=0, inventory=[]),
        fuel=ShipFuel(current=400, capacity=400),
        cooldown=cooldown
        or Cooldown(
            shipSymbol=symbol,
            totalSeconds=0,
            remainingSeconds=0,
            expiration=None,
        ),
    )


async def _insert_system(
    db: AsyncSurreal,
    *,
    symbol: str,
    x: int,
    y: int,
    sector: str = "X1",
    system_type: SystemType = SystemType.NEUTRON_STAR,
) -> None:
    await db.query(
        "CREATE $id CONTENT $doc;",
        {
            "id": record_id("system", symbol),
            "doc": {
                "symbol": symbol,
                "sector_symbol": sector,
                "constellation": "ALPHA",
                "name": symbol,
                "type": system_type.value,
                "x": x,
                "y": y,
                "waypoints": [],
                "factions": [],
                "has_charted_waypoint": True,
            },
        },
    )


async def _insert_waypoint(
    db: AsyncSurreal,
    *,
    symbol: str,
    system_symbol: str,
    x: int,
    y: int,
    waypoint_type: WaypointType = WaypointType.PLANET,
    traits: list[WaypointTrait] | None = None,
    chart: Chart | None = None,
) -> None:
    await db.query(
        "CREATE $id CONTENT $doc;",
        {
            "id": record_id("waypoint", symbol),
            "doc": {
                "symbol": symbol,
                "system": record_id("system", system_symbol),
                "system_symbol": system_symbol,
                "type": waypoint_type.value,
                "x": x,
                "y": y,
                "orbitals": [],
                "orbits": None,
                "faction": {"symbol": FactionSymbol.COSMIC.value},
                "traits": [t.model_dump(mode="json") for t in (traits or [])],
                "modifiers": [],
                "chart": chart.model_dump(mode="json") if chart is not None else None,
                "is_under_construction": False,
                "version": 1,
            },
        },
    )


async def _insert_ship(
    db: AsyncSurreal,
    *,
    agent_symbol: str,
    ship: Ship,
) -> None:
    await db.query(
        "CREATE $id CONTENT $doc;",
        {
            "id": record_id("ship", ship.symbol),
            "doc": {
                "symbol": ship.symbol,
                "agent": record_id("agent", agent_symbol.upper()),
                "registration": ship.registration.model_dump(mode="json"),
                "nav": ship.nav.model_dump(mode="json"),
                "crew": ship.crew.model_dump(mode="json"),
                "frame": ship.frame.model_dump(mode="json"),
                "reactor": ship.reactor.model_dump(mode="json"),
                "engine": ship.engine.model_dump(mode="json"),
                "modules": [m.model_dump(mode="json") for m in ship.modules],
                "mounts": [m.model_dump(mode="json") for m in ship.mounts],
                "cargo": ship.cargo.model_dump(mode="json"),
                "fuel": ship.fuel.model_dump(mode="json"),
                "cooldown": {
                    "shipSymbol": ship.symbol,
                    "totalSeconds": ship.cooldown.totalSeconds,
                    "expiration": (
                        ship.cooldown.expiration.astimezone(UTC).isoformat()
                        if ship.cooldown.expiration is not None
                        else None
                    ),
                },
                "version": 1,
            },
        },
    )


async def _seed_basic_sector(db: AsyncSurreal, now: datetime) -> None:
    # Origin system at (0, 0)
    await _insert_system(db, symbol="X1-ORIGIN", x=0, y=0, system_type=SystemType.BLUE_STAR)
    # Inside Euclidean circle: hypot(60, 80) == 100.0 <= 100
    await _insert_system(db, symbol="X1-EDGE", x=60, y=80, system_type=SystemType.RED_STAR)
    # Inside bounding box (|x|<=100, |y|<=100) but outside Euclidean circle: hypot(80, 80) == 113.14 > 100
    await _insert_system(db, symbol="X1-CORNER", x=80, y=80, system_type=SystemType.ORANGE_STAR)
    # Outside bounding box
    await _insert_system(db, symbol="X1-FAR", x=250, y=0, system_type=SystemType.NEBULA)

    # Waypoints in X1-ORIGIN
    await _insert_waypoint(
        db,
        symbol="X1-ORIGIN-A1",
        system_symbol="X1-ORIGIN",
        x=0,
        y=0,
        traits=[
            WaypointTrait(
                symbol=WaypointTraitSymbol.MARKETPLACE,
                name="Marketplace",
                description="Trade hub.",
            )
        ],
        chart=Chart(waypointSymbol="X1-ORIGIN-A1", submittedBy="COSMIC", submittedOn=now),
    )
    # UNCHARTED waypoint (chart is None) within range with real traits
    await _insert_waypoint(
        db,
        symbol="X1-ORIGIN-B2",
        system_symbol="X1-ORIGIN",
        x=30,
        y=40,
        waypoint_type=WaypointType.ASTEROID,
        traits=[
            WaypointTrait(
                symbol=WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS,
                name="Precious Metal Deposits",
                description="Rich veins of precious metals.",
            ),
            WaypointTrait(
                symbol=WaypointTraitSymbol.VOLCANIC,
                name="Volcanic",
                description="Active volcanic terrain.",
            ),
        ],
        chart=None,
    )
    # Inside bounding box but outside Euclidean circle (hypot(80, 80) > 100)
    await _insert_waypoint(
        db,
        symbol="X1-ORIGIN-C3",
        system_symbol="X1-ORIGIN",
        x=80,
        y=80,
        waypoint_type=WaypointType.MOON,
        traits=[],
        chart=None,
    )
    # Waypoint in a different system (must never appear in scan_waypoints for X1-ORIGIN)
    await _insert_waypoint(
        db,
        symbol="X1-EDGE-A1",
        system_symbol="X1-EDGE",
        x=0,
        y=0,
        waypoint_type=WaypointType.PLANET,
        traits=[],
        chart=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ShipNavStatus.DOCKED, ShipNavStatus.IN_ORBIT])
async def test_scan_allowed_when_docked_and_in_orbit(
    surreal_db: AsyncSurreal,
    status: ShipNavStatus,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_basic_sector(surreal_db, now)

    ship = _make_ship(
        symbol=f"SCOUT-{status.value}",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        status=status,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=ship)

    sim = FakeExplorationSimulator(system_range=100, waypoint_range=100, ship_range=100, cooldown_seconds=45)
    svc = FleetScanService(surreal_db, sim, clock=lambda: now)

    # 1. scan_systems
    cd_sys, systems = await svc.scan_systems("ALPHA", ship.symbol, now=now)
    assert isinstance(cd_sys, Cooldown)
    assert cd_sys.totalSeconds == 45
    assert cd_sys.remainingSeconds == 45
    assert cd_sys.expiration == now + timedelta(seconds=45)
    assert [s.symbol for s in systems] == ["X1-ORIGIN", "X1-EDGE"]
    assert all(isinstance(s, ScannedSystem) for s in systems)
    assert systems[0].distance == 0
    assert systems[1].distance == 100

    # 2. scan_waypoints after cooldown expires
    t2 = now + timedelta(seconds=46)
    cd_wp, waypoints = await svc.scan_waypoints("ALPHA", ship.symbol, now=t2)
    assert cd_wp.totalSeconds == 45
    assert cd_wp.remainingSeconds == 45
    assert [w.symbol for w in waypoints] == ["X1-ORIGIN-A1", "X1-ORIGIN-B2"]
    assert all(isinstance(w, ScannedWaypoint) for w in waypoints)

    # 3. scan_ships after cooldown expires
    t3 = t2 + timedelta(seconds=46)
    cd_sh, ships = await svc.scan_ships("ALPHA", ship.symbol, now=t3)
    assert cd_sh.totalSeconds == 45
    assert ships == []


@pytest.mark.asyncio
async def test_scan_rejects_in_transit_cooldown_and_missing_sensor_mount(
    surreal_db: AsyncSurreal,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_basic_sector(surreal_db, now)

    sim = FakeExplorationSimulator(cooldown_seconds=60)
    svc = FleetScanService(surreal_db, sim, clock=lambda: now)

    # 1. Ship IN_TRANSIT (arrival in future) -> SHIP_IN_TRANSIT
    transit_ship = _make_ship(
        symbol="SCOUT-TRANSIT",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-B2",
        x=30,
        y=40,
        origin_symbol="X1-ORIGIN-A1",
        origin_x=0,
        origin_y=0,
        status=ShipNavStatus.IN_TRANSIT,
        departure_time=now - timedelta(seconds=10),
        arrival_time=now + timedelta(seconds=30),
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=transit_ship)

    with pytest.raises(AppError) as exc_info:
        await svc.scan_systems("ALPHA", "SCOUT-TRANSIT", now=now)
    assert exc_info.value.code == ErrorCode.SHIP_IN_TRANSIT
    assert exc_info.value.status_code == 400

    # 2. Ship with active cooldown -> COOLDOWN_CONFLICT (409)
    cooling_ship = _make_ship(
        symbol="SCOUT-COOLING",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        status=ShipNavStatus.IN_ORBIT,
        cooldown=Cooldown(
            shipSymbol="SCOUT-COOLING",
            totalSeconds=60,
            remainingSeconds=25,
            expiration=now + timedelta(seconds=25),
        ),
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=cooling_ship)

    with pytest.raises(AppError) as exc_info:
        await svc.scan_waypoints("ALPHA", "SCOUT-COOLING", now=now)
    assert exc_info.value.code == ErrorCode.COOLDOWN_CONFLICT
    assert exc_info.value.status_code == 409
    assert exc_info.value.data is not None
    assert exc_info.value.data["cooldown"]["remainingSeconds"] == 25

    # 3. Ship missing MOUNT_SENSOR_ARRAY_* -> SHIP_MISSING_MOUNT (400)
    no_sensor_ship = _make_ship(
        symbol="MINER-1",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        status=ShipNavStatus.DOCKED,
        mounts=[_mining_mount()],
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=no_sensor_ship)

    with pytest.raises(AppError) as exc_info:
        await svc.scan_ships("ALPHA", "MINER-1", now=now)
    assert exc_info.value.code == ErrorCode.SHIP_MISSING_MOUNT
    assert exc_info.value.status_code == 400

    # 4. Unknown ship -> NOT_FOUND (404)
    with pytest.raises(AppError) as exc_info:
        await svc.scan_systems("ALPHA", "DOES-NOT-EXIST", now=now)
    assert exc_info.value.code == ErrorCode.NOT_FOUND
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_scan_waypoints_exposes_uncharted_real_traits_without_mutating_db(
    surreal_db: AsyncSurreal,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_basic_sector(surreal_db, now)

    ship = _make_ship(
        symbol="EXPLORER-1",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        status=ShipNavStatus.DOCKED,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=ship)

    sim = FakeExplorationSimulator(waypoint_range=100, cooldown_seconds=30)
    svc = FleetScanService(surreal_db, sim, clock=lambda: now)

    cooldown, waypoints = await svc.scan_waypoints("ALPHA", "EXPLORER-1", now=now)
    assert cooldown.totalSeconds == 30

    by_symbol = {w.symbol: w for w in waypoints}
    assert set(by_symbol) == {"X1-ORIGIN-A1", "X1-ORIGIN-B2"}

    uncharted = by_symbol["X1-ORIGIN-B2"]
    assert uncharted.chart is None
    assert [t.symbol for t in uncharted.traits] == [
        WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS,
        WaypointTraitSymbol.VOLCANIC,
    ]

    # Verify DB waypoint remains uncharted and unmutated
    universe_repo = UniverseRepository(surreal_db)
    raw_wp = await universe_repo.get_waypoint_raw("X1-ORIGIN-B2")
    assert raw_wp is not None
    assert raw_wp.chart is None
    assert [t.symbol for t in raw_wp.traits] == [
        WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS,
        WaypointTraitSymbol.VOLCANIC,
    ]


@pytest.mark.asyncio
async def test_scan_ships_stealth_detection_and_lazy_arrival_visibility(
    surreal_db: AsyncSurreal,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_basic_sector(surreal_db, now)

    # Add a close waypoint at (10, 0) for close-range stealth test
    await _insert_waypoint(
        surreal_db,
        symbol="X1-ORIGIN-CLOSE",
        system_symbol="X1-ORIGIN",
        x=10,
        y=0,
        waypoint_type=WaypointType.ORBITAL_STATION,
    )

    scanner = _make_ship(
        symbol="ALPHA-SCAN",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        x=0,
        y=0,
        status=ShipNavStatus.IN_ORBIT,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=scanner)

    # 1. Normal stationary ship at X1-ORIGIN-B2 (dist = 50 <= 100) -> detected
    normal_ship = _make_ship(
        symbol="BETA-NORMAL",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-B2",
        x=30,
        y=40,
        status=ShipNavStatus.IN_ORBIT,
        flight_mode=ShipNavFlightMode.CRUISE,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="BETA", ship=normal_ship)

    # 2. Stealth ship at X1-ORIGIN-B2 (dist = 50 > stealth_max_distance=15) -> hidden
    stealth_far = _make_ship(
        symbol="GAMMA-STEALTH-FAR",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-B2",
        x=30,
        y=40,
        status=ShipNavStatus.IN_ORBIT,
        flight_mode=ShipNavFlightMode.STEALTH,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="GAMMA", ship=stealth_far)

    # 3. Stealth ship at X1-ORIGIN-CLOSE (dist = 10 <= stealth_max_distance=15) -> detected
    stealth_close = _make_ship(
        symbol="GAMMA-STEALTH-CLOSE",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-CLOSE",
        x=10,
        y=0,
        status=ShipNavStatus.IN_ORBIT,
        flight_mode=ShipNavFlightMode.STEALTH,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="GAMMA", ship=stealth_close)

    # 4. Lazy-arrived ship warping from X1-EDGE to X1-ORIGIN-B2 with arrival <= now -> detected as IN_ORBIT
    lazy_arrived = _make_ship(
        symbol="DELTA-LAZY",
        system_symbol="X1-EDGE",
        waypoint_symbol="X1-EDGE-A1",
        x=30,
        y=40,
        origin_symbol="X1-EDGE-A1",
        origin_system="X1-EDGE",
        origin_x=0,
        origin_y=0,
        status=ShipNavStatus.IN_TRANSIT,
        departure_time=now - timedelta(seconds=120),
        arrival_time=now - timedelta(seconds=5),
        now=now,
    )
    # Fix route destination to X1-ORIGIN-B2 while nav.systemSymbol/waypointSymbol still reflect pre-reconcile state
    lazy_arrived = lazy_arrived.model_copy(
        update={
            "nav": lazy_arrived.nav.model_copy(
                update={
                    "route": lazy_arrived.nav.route.model_copy(
                        update={
                            "destination": ShipNavRouteWaypoint(
                                symbol="X1-ORIGIN-B2",
                                type=WaypointType.ASTEROID,
                                systemSymbol="X1-ORIGIN",
                                x=30,
                                y=40,
                            )
                        }
                    )
                }
            )
        }
    )
    await _insert_ship(surreal_db, agent_symbol="DELTA", ship=lazy_arrived)

    # 5. Still-warping ship from X1-EDGE to X1-ORIGIN-A1 with arrival > now -> NOT detected
    still_warping = _make_ship(
        symbol="EPSILON-WARPING",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        x=0,
        y=0,
        origin_symbol="X1-EDGE-A1",
        origin_system="X1-EDGE",
        origin_x=0,
        origin_y=0,
        status=ShipNavStatus.IN_TRANSIT,
        departure_time=now - timedelta(seconds=10),
        arrival_time=now + timedelta(seconds=60),
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="EPSILON", ship=still_warping)

    # 6. Out-of-range ship at X1-ORIGIN-C3 (dist = hypot(80, 80) = 113.14 > 100) -> NOT detected
    far_ship = _make_ship(
        symbol="ZETA-FAR",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-C3",
        x=80,
        y=80,
        status=ShipNavStatus.IN_ORBIT,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ZETA", ship=far_ship)

    sim = FakeExplorationSimulator(ship_range=100, cooldown_seconds=50, stealth_max_distance=15.0)
    svc = FleetScanService(surreal_db, sim, clock=lambda: now)

    cooldown, scanned = await svc.scan_ships("ALPHA", "ALPHA-SCAN", now=now)
    assert cooldown.totalSeconds == 50
    assert all(isinstance(s, ScannedShip) for s in scanned)

    scanned_by_symbol = {s.symbol: s for s in scanned}
    assert set(scanned_by_symbol) == {
        "GAMMA-STEALTH-CLOSE",
        "BETA-NORMAL",
        "DELTA-LAZY",
    }

    # Verify DTO projection fields
    beta = scanned_by_symbol["BETA-NORMAL"]
    assert beta.frame is not None and beta.frame.symbol == ShipFrameSymbol.FRAME_EXPLORER.value
    assert beta.reactor is not None and beta.reactor.symbol == ShipReactorSymbol.REACTOR_FUSION_I.value
    assert beta.engine.symbol == ShipEngineSymbol.ENGINE_ION_DRIVE_II.value
    assert beta.mounts == [
        {"symbol": ShipMountSymbol.MOUNT_SENSOR_ARRAY_II.value}
    ] or [m.symbol for m in (beta.mounts or [])] == [ShipMountSymbol.MOUNT_SENSOR_ARRAY_II.value]

    # Verify lazy-arrived ship is projected as IN_ORBIT at destination without mutating DB
    delta = scanned_by_symbol["DELTA-LAZY"]
    assert delta.nav.status == ShipNavStatus.IN_ORBIT
    assert delta.nav.systemSymbol == "X1-ORIGIN"
    assert delta.nav.waypointSymbol == "X1-ORIGIN-B2"

    ship_repo = ShipRepository(surreal_db)
    raw_delta = await ship_repo.get_ship("DELTA-LAZY", now=now)
    assert raw_delta is not None
    assert raw_delta.nav.status == ShipNavStatus.IN_TRANSIT


@pytest.mark.asyncio
async def test_scanner_lazy_arrival_reconciliation_and_cooldown_occ_persistence(
    surreal_db: AsyncSurreal,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_basic_sector(surreal_db, now)

    # Scanner is still IN_TRANSIT in DB, but arrival <= now -> reconciled to IN_ORBIT at X1-ORIGIN-B2
    arriving_scanner = _make_ship(
        symbol="ALPHA-ARRIVED",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-B2",
        x=30,
        y=40,
        origin_symbol="X1-ORIGIN-A1",
        origin_x=0,
        origin_y=0,
        status=ShipNavStatus.IN_TRANSIT,
        departure_time=now - timedelta(seconds=60),
        arrival_time=now - timedelta(seconds=1),
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=arriving_scanner)

    sim = FakeExplorationSimulator(waypoint_range=10, cooldown_seconds=70)
    svc = FleetScanService(surreal_db, sim, clock=lambda: now)

    cooldown, waypoints = await svc.scan_waypoints("ALPHA", "ALPHA-ARRIVED", now=now)
    assert cooldown.totalSeconds == 70
    assert cooldown.remainingSeconds == 70
    # Range 10 from X1-ORIGIN-B2 (30, 40) only includes X1-ORIGIN-B2
    assert [w.symbol for w in waypoints] == ["X1-ORIGIN-B2"]

    # Check DB persistence: ship reconciled to IN_ORBIT and cooldown persisted with incremented version
    ship_repo = ShipRepository(surreal_db)
    rec = await ship_repo.get_ship_record("ALPHA-ARRIVED", now=now)
    assert rec is not None
    assert rec.ship.nav.status == ShipNavStatus.IN_ORBIT
    assert rec.ship.nav.waypointSymbol == "X1-ORIGIN-B2"
    assert rec.ship.cooldown.totalSeconds == 70
    assert rec.ship.cooldown.remainingSeconds == 70
    assert rec.ship.cooldown.expiration == now + timedelta(seconds=70)
    assert rec.version >= 3  # initial 1 -> reconcile 2 -> scan cooldown 3

    # Immediate second scan must be rejected with COOLDOWN_CONFLICT
    with pytest.raises(AppError) as exc_info:
        await svc.scan_waypoints("ALPHA", "ALPHA-ARRIVED", now=now + timedelta(seconds=10))
    assert exc_info.value.code == ErrorCode.COOLDOWN_CONFLICT
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_scans_enforce_atomic_cooldown_occ(
    surreal_db: AsyncSurreal,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_basic_sector(surreal_db, now)

    ship = _make_ship(
        symbol="ALPHA-CONCURRENT",
        system_symbol="X1-ORIGIN",
        waypoint_symbol="X1-ORIGIN-A1",
        status=ShipNavStatus.IN_ORBIT,
        now=now,
    )
    await _insert_ship(surreal_db, agent_symbol="ALPHA", ship=ship)

    sim = FakeExplorationSimulator(system_range=100, cooldown_seconds=60)
    svc = FleetScanService(surreal_db, sim, clock=lambda: now)

    results = await asyncio.gather(
        svc.scan_systems("ALPHA", "ALPHA-CONCURRENT", now=now),
        svc.scan_systems("ALPHA", "ALPHA-CONCURRENT", now=now),
        svc.scan_systems("ALPHA", "ALPHA-CONCURRENT", now=now),
        return_exceptions=True,
    )

    successes = [r for r in results if not isinstance(r, BaseException)]
    failures = [r for r in results if isinstance(r, BaseException)]

    assert len(successes) == 1
    assert len(failures) == 2
    for err in failures:
        assert isinstance(err, AppError)
        assert err.code in (ErrorCode.COOLDOWN_CONFLICT, ErrorCode.CONCURRENCY_CONFLICT)
        assert err.status_code == 409
