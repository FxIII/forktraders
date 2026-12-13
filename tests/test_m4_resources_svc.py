"""Integration tests for M4 Block D1: FleetResourcesService & FleetNavService.chart_waypoint."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
import random
from typing import Any

import pytest
from surrealdb import AsyncSurreal

from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories import (
    AccountRepository,
    AgentRepository,
    ChartExecutionResult,
    CreateSurveysResult,
    ExtractExecutionResult,
    RefineExecutionResult,
    ShipRepository,
    SiphonExecutionResult,
    SurveyPersistenceItem,
    SurveyRecord,
    SurveyRepository,
    UniverseRepository,
    add_cargo_item,
)
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import RefineTarget
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    FactionSymbol,
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    SurveySize,
    TradeSymbol,
    WaypointModifierSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipFuel,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    SurveyDeposit,
)
from forktraders.schemas.world import Waypoint
from forktraders.services.fleet_nav import ChartResult, FleetNavService
from forktraders.services.fleet_resources import (
    ExtractionResult,
    FleetResourcesService,
    RefineResult,
    SiphonResult,
    SurveyResult,
)
from forktraders.services.survey_signer import SurveySigner
from forktraders.sim.default.catalog import MODULES, MOUNTS
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.exploration import DefaultExplorationSimulator
from forktraders.sim.default.extraction import DefaultExtractionSimulator
from forktraders.sim.default.navigation import DefaultNavigationSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator

IRON_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.IRON_ORE,
    name="Iron Ore",
    description="Raw iron ore extracted from mineral asteroids.",
)
HYDROCARBON_GOOD = TradeGood(
    symbol=TradeSymbol.HYDROCARBON,
    name="Hydrocarbon",
    description="Volatile hydrocarbon gas siphoned from gas giants.",
)
IRON_GOOD = TradeGood(
    symbol=TradeSymbol.IRON,
    name="Iron",
    description="Refined iron ingots.",
)
FUEL_GOOD = TradeGood(
    symbol=TradeSymbol.FUEL,
    name="Fuel",
    description="Refined starship fuel.",
)


def _route_wp(wp: Waypoint) -> ShipNavRouteWaypoint:
    return ShipNavRouteWaypoint(
        symbol=wp.symbol,
        type=wp.type,
        systemSymbol=wp.systemSymbol,
        x=wp.x,
        y=wp.y,
    )


async def _seed_world(
    db: AsyncSurreal,
    *,
    now: datetime,
    agent_symbol: str = "EXCAV",
    ship_specs: list[dict[str, Any]] | None = None,
    starting_credits: int = 100_000,
) -> dict[str, Any]:
    """Seed deterministic universe with asteroid, gas giant, planet, and uncharted moon."""
    sim_settings = DefaultSimSettings(seed=707, system_count=2)
    universe = await DefaultUniverseGenerator(sim_settings).generate(
        reset_id="reset-m4-res-svc",
        now=now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m4-res-svc",
        reset_date="2026-12-11",
        next_reset="2026-12-25T00:00:00Z",
        now=now,
        apply_ddl=False,
    )

    for good in (IRON_GOOD, FUEL_GOOD):
        await db.query(
            """
            UPSERT $cid CONTENT {
                kind: 'GOOD',
                symbol: $sym,
                payload: $payload
            };
            """,
            {
                "cid": record_id("catalog_item", good.symbol.value),
                "sym": good.symbol.value,
                "payload": good.model_dump(mode="json"),
            },
        )

    sys_sym = universe.systems[0].symbol
    asteroid_sym = f"{sys_sym}-AST1"
    gas_sym = f"{sys_sym}-GAS1"
    planet_sym = f"{sys_sym}-PLN1"
    uncharted_sys_sym = "X1-FRONTIER9"
    uncharted_sym = f"{uncharted_sys_sym}-UNC1"

    await db.query(
        """
        UPSERT $unch_sys_id CONTENT {
            symbol: $unch_sys_sym,
            sector_symbol: 'X1',
            constellation: 'Frontier',
            name: 'Uncharted Reach',
            type: 'BLUE_STAR',
            x: 320,
            y: -210,
            waypoints: [],
            factions: [],
            has_charted_waypoint: false
        };
        UPSERT $ast_id CONTENT {
            symbol: $ast_sym,
            system: $sys_id,
            system_symbol: $sys_sym,
            type: 'ASTEROID',
            x: 12,
            y: -18,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [
                { symbol: 'COMMON_METAL_DEPOSITS', name: 'Common Metal Deposits', description: 'Iron and copper.' },
                { symbol: 'MINERAL_DEPOSITS', name: 'Mineral Deposits', description: 'Silicates and quartz.' }
            ],
            modifiers: [],
            chart: {
                waypointSymbol: $ast_sym,
                submittedBy: 'COSMIC',
                submittedOn: $now_iso
            },
            is_under_construction: false,
            version: 1
        };
        UPSERT $gas_id CONTENT {
            symbol: $gas_sym,
            system: $sys_id,
            system_symbol: $sys_sym,
            type: 'GAS_GIANT',
            x: -35,
            y: 42,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [
                { symbol: 'EXPLOSIVE_GASES', name: 'Explosive Gases', description: 'Hydrocarbon clouds.' }
            ],
            modifiers: [],
            chart: {
                waypointSymbol: $gas_sym,
                submittedBy: 'COSMIC',
                submittedOn: $now_iso
            },
            is_under_construction: false,
            version: 1
        };
        UPSERT $pln_id CONTENT {
            symbol: $pln_sym,
            system: $sys_id,
            system_symbol: $sys_sym,
            type: 'PLANET',
            x: 0,
            y: 0,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [
                { symbol: 'TEMPERATE', name: 'Temperate', description: 'Habitable world.' }
            ],
            modifiers: [],
            chart: {
                waypointSymbol: $pln_sym,
                submittedBy: 'COSMIC',
                submittedOn: $now_iso
            },
            is_under_construction: false,
            version: 1
        };
        UPSERT $unc_id CONTENT {
            symbol: $unc_sym,
            system: $unch_sys_id,
            system_symbol: $unch_sys_sym,
            type: 'MOON',
            x: 325,
            y: -205,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [
                { symbol: 'UNCHARTED', name: 'Uncharted', description: 'Unexplored body.' },
                { symbol: 'VAST_RUINS', name: 'Vast Ruins', description: 'Ancient structures.' },
                { symbol: 'RARE_METAL_DEPOSITS', name: 'Rare Metal Deposits', description: 'Precious veins.' }
            ],
            modifiers: [],
            chart: NONE,
            is_under_construction: false,
            version: 1
        };
        """,
        {
            "sys_id": record_id("system", sys_sym),
            "sys_sym": sys_sym,
            "unch_sys_id": record_id("system", uncharted_sys_sym),
            "unch_sys_sym": uncharted_sys_sym,
            "ast_id": record_id("waypoint", asteroid_sym),
            "ast_sym": asteroid_sym,
            "gas_id": record_id("waypoint", gas_sym),
            "gas_sym": gas_sym,
            "pln_id": record_id("waypoint", planet_sym),
            "pln_sym": planet_sym,
            "unc_id": record_id("waypoint", uncharted_sym),
            "unc_sym": uncharted_sym,
            "now_iso": now.isoformat(),
        },
    )

    universe_repo = UniverseRepository(db)
    asteroid_wp = await universe_repo.get_waypoint_raw(asteroid_sym)
    gas_wp = await universe_repo.get_waypoint_raw(gas_sym)
    planet_wp = await universe_repo.get_waypoint_raw(planet_sym)
    uncharted_wp = await universe_repo.get_waypoint_raw(uncharted_sym)
    assert asteroid_wp and gas_wp and planet_wp and uncharted_wp

    waypoints_by_key = {
        "asteroid": asteroid_wp,
        "gas": gas_wp,
        "planet": planet_wp,
        "uncharted": uncharted_wp,
    }

    tmpl = next(iter(universe.ship_templates.values()))
    account_repo = AccountRepository(db)
    agent_repo = AgentRepository(db)
    account = await account_repo.create_account(
        email=f"{agent_symbol.lower()}@forktraders.io",
        now=now,
    )

    specs = ship_specs or [
        {
            "symbol": f"{agent_symbol}-1",
            "wp": "asteroid",
            "status": ShipNavStatus.IN_ORBIT,
            "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I, ShipMountSymbol.MOUNT_MINING_LASER_II],
            "modules": [ShipModuleSymbol.MODULE_ORE_REFINERY_I],
            "cargo_capacity": 60,
        }
    ]

    ships: list[Ship] = []
    for spec in specs:
        wp = waypoints_by_key[spec.get("wp", "asteroid")]
        origin_wp = waypoints_by_key[spec.get("origin_wp", spec.get("wp", "asteroid"))]
        status: ShipNavStatus = spec.get("status", ShipNavStatus.IN_ORBIT)
        arrival: datetime = spec.get("arrival", now)
        departure: datetime = spec.get("departure", now - timedelta(seconds=30))
        sym = spec["symbol"]

        mounts = [MOUNTS[m.value].model_copy(deep=True) for m in spec.get("mounts", [])]
        modules = [MODULES[m.value].model_copy(deep=True) for m in spec.get("modules", [])]
        cargo = spec.get(
            "cargo",
            ShipCargo(capacity=spec.get("cargo_capacity", 60), units=0, inventory=[]),
        )
        cooldown = spec.get(
            "cooldown",
            Cooldown(shipSymbol=sym, totalSeconds=0, remainingSeconds=0, expiration=None),
        )

        ships.append(
            Ship(
                symbol=sym,
                registration={
                    "name": sym,
                    "factionSymbol": FactionSymbol.COSMIC.value,
                    "role": ShipRole.EXCAVATOR,
                },
                nav=ShipNav(
                    systemSymbol=wp.systemSymbol,
                    waypointSymbol=wp.symbol,
                    route=ShipNavRoute(
                        origin=_route_wp(origin_wp),
                        destination=_route_wp(wp),
                        departureTime=departure,
                        arrival=arrival,
                    ),
                    status=status,
                    flightMode=ShipNavFlightMode.CRUISE,
                ),
                crew={
                    "current": min(tmpl.crew.capacity, max(0, tmpl.crew.required)),
                    "required": tmpl.crew.required,
                    "capacity": tmpl.crew.capacity,
                    "rotation": "STRICT",
                    "morale": 100,
                    "wages": 0,
                },
                frame=tmpl.frame.model_copy(update={"condition": 1.0, "integrity": 1.0}),
                reactor=tmpl.reactor.model_copy(update={"condition": 1.0, "integrity": 1.0}),
                engine=tmpl.engine.model_copy(update={"condition": 1.0, "integrity": 1.0}),
                modules=modules,
                mounts=mounts,
                cargo=cargo,
                fuel=ShipFuel(
                    current=max(100, tmpl.frame.fuelCapacity),
                    capacity=max(100, tmpl.frame.fuelCapacity),
                    consumed={"amount": 0, "timestamp": now},
                ),
                cooldown=cooldown,
            )
        )

    agent = Agent(
        accountId=account["id"],
        symbol=agent_symbol,
        headquarters=planet_wp.symbol,
        credits=starting_credits,
        startingFaction=FactionSymbol.COSMIC.value,
        shipCount=len(ships),
    )
    await agent_repo.create_registered_agent(
        account_id=account["id"],
        agent=agent,
        reset_id="reset-m4-res-svc",
        ships=ships,
        contract=None,
        initial_faction_reputation=0,
        visited_systems=[sys_sym],
        now=now,
    )

    return {
        "agent": agent,
        "ships": ships,
        "asteroid_wp": asteroid_wp,
        "gas_wp": gas_wp,
        "planet_wp": planet_wp,
        "uncharted_wp": uncharted_wp,
        "uncharted_sys_sym": uncharted_sys_sym,
    }


# ---------------------------------------------------------------------------
# 1. Architecture & Exports
# ---------------------------------------------------------------------------


def test_exports_and_service_layer_boundaries() -> None:
    """Verify repository exports and strict service layer import boundaries."""
    assert SurveyRepository is not None
    assert SurveyRecord is not None
    assert SurveyPersistenceItem is not None
    assert CreateSurveysResult is not None
    assert ExtractExecutionResult is not None
    assert SiphonExecutionResult is not None
    assert RefineExecutionResult is not None
    assert ChartExecutionResult is not None

    src_root = Path(__file__).resolve().parents[1] / "src" / "forktraders"
    forbidden = ("fastapi", "forktraders.api", "forktraders.sim")
    for rel in (
        Path("services") / "fleet_resources.py",
        Path("services") / "fleet_nav.py",
    ):
        file_path = src_root / rel
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for mod in modules:
                for bad in forbidden:
                    assert not (mod == bad or mod.startswith(f"{bad}.")), (
                        f"Forbidden import {mod!r} in {rel}"
                    )


# ---------------------------------------------------------------------------
# 2. Survey
# ---------------------------------------------------------------------------


async def test_create_survey_success_lazy_arrival_and_preconditions(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify `create_survey` happy path, cooldown guard, lazy arrival, and precondition errors."""
    t0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    await _seed_world(
        surreal_db,
        now=t0,
        ship_specs=[
            {
                "symbol": "EXCAV-1",
                "wp": "asteroid",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I],
            },
            {
                "symbol": "EXCAV-DOCK",
                "wp": "asteroid",
                "status": ShipNavStatus.DOCKED,
                "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I],
            },
            {
                "symbol": "EXCAV-NOMOUNT",
                "wp": "asteroid",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_MINING_LASER_I],
            },
            {
                "symbol": "EXCAV-PLANET",
                "wp": "planet",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I],
            },
            {
                "symbol": "EXCAV-ARRIVED",
                "wp": "asteroid",
                "origin_wp": "planet",
                "status": ShipNavStatus.IN_TRANSIT,
                "arrival": t0 - timedelta(seconds=1),
                "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I],
            },
        ],
    )

    sim = DefaultExtractionSimulator(DefaultSimSettings(), rng=random.Random(42))
    signer = SurveySigner("m4-svc-survey-secret")
    svc = FleetResourcesService(surreal_db, sim, signer)
    survey_repo = SurveyRepository(surreal_db)

    res = await svc.create_survey("EXCAV", "EXCAV-1", now=t0)
    assert isinstance(res, SurveyResult)
    assert len(res.surveys) >= 1
    assert res.cooldown.totalSeconds > 0
    assert res.cooldown.remainingSeconds == res.cooldown.totalSeconds

    for s in res.surveys:
        assert signer.is_valid(s, waypoint_symbol=s.symbol, now=t0)
        persisted = await survey_repo.get_survey(s.signature)
        assert persisted is not None
        assert persisted.uses_remaining >= 1

    # Immediate second survey -> COOLDOWN_CONFLICT (409)
    with pytest.raises(AppError) as cd_exc:
        await svc.create_survey("EXCAV", "EXCAV-1", now=t0 + timedelta(seconds=5))
    assert cd_exc.value.code == ErrorCode.COOLDOWN_CONFLICT
    assert cd_exc.value.status_code == 409

    # Docked ship -> SHIP_NOT_IN_ORBIT
    with pytest.raises(AppError) as dock_exc:
        await svc.create_survey("EXCAV", "EXCAV-DOCK", now=t0)
    assert dock_exc.value.code == ErrorCode.SHIP_NOT_IN_ORBIT

    # Missing surveyor mount -> SHIP_MISSING_MOUNT
    with pytest.raises(AppError) as mount_exc:
        await svc.create_survey("EXCAV", "EXCAV-NOMOUNT", now=t0)
    assert mount_exc.value.code == ErrorCode.SHIP_MISSING_MOUNT

    # Planet waypoint -> VALIDATION_ERROR
    with pytest.raises(AppError) as wp_exc:
        await svc.create_survey("EXCAV", "EXCAV-PLANET", now=t0)
    assert wp_exc.value.code == ErrorCode.VALIDATION_ERROR

    # Lazy arrival reconciliation: IN_TRANSIT with arrival <= now succeeds
    arrived_res = await svc.create_survey("EXCAV", "EXCAV-ARRIVED", now=t0)
    assert len(arrived_res.surveys) >= 1


# ---------------------------------------------------------------------------
# 3. Plain Extraction & Modifiers
# ---------------------------------------------------------------------------


async def test_extract_resources_cargo_cap_modifiers_and_guards(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify `extract_resources` adds cargo capped by space, persists waypoint modifiers, and enforces guards."""
    t0 = datetime(2026, 12, 11, 11, 0, 0, tzinfo=UTC)
    full_cargo = add_cargo_item(ShipCargo(capacity=10, units=0, inventory=[]), IRON_ORE_GOOD, 10)
    almost_full = add_cargo_item(ShipCargo(capacity=10, units=0, inventory=[]), IRON_ORE_GOOD, 8)
    ctx = await _seed_world(
        surreal_db,
        now=t0,
        ship_specs=[
            {
                "symbol": "EXCAV-1",
                "wp": "asteroid",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_MINING_LASER_II],
                "cargo": almost_full,
            },
            {
                "symbol": "EXCAV-FULL",
                "wp": "asteroid",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_MINING_LASER_I],
                "cargo": full_cargo,
            },
            {
                "symbol": "EXCAV-NOLASER",
                "wp": "asteroid",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I],
            },
        ],
    )
    asteroid_wp: Waypoint = ctx["asteroid_wp"]

    # Force STRIPPED modifier probability = 1.0 to verify atomic waypoint modifier persistence
    settings = DefaultSimSettings(extract_stripped_probability=1.0, extract_unstable_probability=0.0)
    sim = DefaultExtractionSimulator(settings, rng=random.Random(101))
    svc = FleetResourcesService(surreal_db, sim, SurveySigner("extract-secret"))

    res = await svc.extract_resources("EXCAV", "EXCAV-1", now=t0)
    assert isinstance(res, ExtractionResult)
    assert 1 <= res.extraction.yield_.units <= 2
    assert res.cargo.units == 8 + res.extraction.yield_.units
    assert res.cargo.units <= res.cargo.capacity
    assert res.cooldown.totalSeconds > 0
    assert any(m.symbol == WaypointModifierSymbol.STRIPPED for m in res.modifiers)

    # Confirm modifier persisted in DB
    wp_after = await UniverseRepository(surreal_db).get_waypoint_raw(asteroid_wp.symbol)
    assert wp_after is not None
    assert any(m.symbol == WaypointModifierSymbol.STRIPPED for m in (wp_after.modifiers or []))

    # Full cargo -> SHIP_CARGO_EXCEEDS_LIMIT
    with pytest.raises(AppError) as full_exc:
        await svc.extract_resources("EXCAV", "EXCAV-FULL", now=t0)
    assert full_exc.value.code == ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT

    # Missing laser -> SHIP_MISSING_MOUNT
    with pytest.raises(AppError) as laser_exc:
        await svc.extract_resources("EXCAV", "EXCAV-NOLASER", now=t0)
    assert laser_exc.value.code == ErrorCode.SHIP_MISSING_MOUNT


# ---------------------------------------------------------------------------
# 4. Extract with Survey: HMAC Tampering, Expiration, Mismatch & Shared Exhaustion
# ---------------------------------------------------------------------------


async def test_extract_with_survey_hmac_tampering_and_concurrent_exhaustion(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify `extract_with_survey` rejects tampered/expired/mismatched surveys and enforces shared exhaustion."""
    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    specs = [
        {
            "symbol": f"EXCAV-{i}",
            "wp": "asteroid",
            "status": ShipNavStatus.IN_ORBIT,
            "mounts": [ShipMountSymbol.MOUNT_SURVEYOR_I, ShipMountSymbol.MOUNT_MINING_LASER_II],
            "cargo_capacity": 60,
        }
        for i in range(1, 6)
    ]
    specs.append(
        {
            "symbol": "EXCAV-OTHER",
            "wp": "planet",
            "status": ShipNavStatus.IN_ORBIT,
            "mounts": [ShipMountSymbol.MOUNT_MINING_LASER_I],
            "cargo_capacity": 60,
        }
    )
    await _seed_world(surreal_db, now=t0, ship_specs=specs)

    # Force small/moderate/large surveys to have exactly 2 max extractions
    settings = DefaultSimSettings(
        survey_small_max_extractions=2,
        survey_moderate_max_extractions=2,
        survey_large_max_extractions=2,
        extract_stripped_probability=0.0,
        extract_unstable_probability=0.0,
    )
    sim = DefaultExtractionSimulator(settings, rng=random.Random(9))
    signer = SurveySigner("shared-survey-secret")
    svc = FleetResourcesService(surreal_db, sim, signer)
    survey_repo = SurveyRepository(surreal_db)

    survey_res = await svc.create_survey("EXCAV", "EXCAV-1", now=t0)
    survey = survey_res.surveys[0]
    allowed_deposits = {d.symbol for d in survey.deposits}

    t_extract = t0 + timedelta(seconds=survey_res.cooldown.totalSeconds + 5)

    # 1) Tampered deposit -> VALIDATION_ERROR (400)
    tampered_deposits = survey.model_copy(
        update={"deposits": [SurveyDeposit(symbol=TradeSymbol.DIAMONDS)]}
    )
    with pytest.raises(AppError) as tamp_exc:
        await svc.extract_with_survey("EXCAV", "EXCAV-2", tampered_deposits, now=t_extract)
    assert tamp_exc.value.code == ErrorCode.VALIDATION_ERROR
    assert tamp_exc.value.status_code == 400

    # 2) Tampered size -> VALIDATION_ERROR (400)
    other_size = SurveySize.LARGE if survey.size != SurveySize.LARGE else SurveySize.SMALL
    with pytest.raises(AppError) as size_exc:
        await svc.extract_with_survey(
            "EXCAV",
            "EXCAV-2",
            survey.model_copy(update={"size": other_size}),
            now=t_extract,
        )
    assert size_exc.value.code == ErrorCode.VALIDATION_ERROR

    # 3) Expired survey -> VALIDATION_ERROR (400)
    with pytest.raises(AppError) as exp_exc:
        await svc.extract_with_survey(
            "EXCAV",
            "EXCAV-2",
            survey,
            now=survey.expiration + timedelta(seconds=1),
        )
    assert exp_exc.value.code == ErrorCode.VALIDATION_ERROR

    # 4) Wrong waypoint -> VALIDATION_ERROR (400)
    with pytest.raises(AppError) as wp_exc:
        await svc.extract_with_survey("EXCAV", "EXCAV-OTHER", survey, now=t_extract)
    assert wp_exc.value.code == ErrorCode.VALIDATION_ERROR

    # 5) 5 ships concurrently extracting on the 2-use survey -> exactly 2 succeed, 3 get 409 SURVEY_EXHAUSTED
    outcomes = await asyncio.gather(
        *(
            svc.extract_with_survey("EXCAV", f"EXCAV-{i}", survey, now=t_extract)
            for i in range(1, 6)
        ),
        return_exceptions=True,
    )
    winners = [o for o in outcomes if isinstance(o, ExtractionResult)]
    exhausted = [
        o
        for o in outcomes
        if isinstance(o, AppError)
        and o.code == ErrorCode.CONCURRENCY_CONFLICT
        and o.status_code == 409
        and (o.data or {}).get("reason") == "SURVEY_EXHAUSTED"
    ]
    assert len(winners) == 2
    assert len(exhausted) == 3
    for w in winners:
        assert w.extraction.yield_.symbol in allowed_deposits
        assert w.extraction.yield_.units >= 1

    rec = await survey_repo.get_survey(survey.signature)
    assert rec is not None and rec.uses_remaining == 0


# ---------------------------------------------------------------------------
# 5. Siphon
# ---------------------------------------------------------------------------


async def test_siphon_resources_success_and_guards(surreal_db: AsyncSurreal) -> None:
    """Verify `siphon_resources` at GAS_GIANT and rejections for wrong waypoint or missing gear."""
    t0 = datetime(2026, 12, 11, 13, 0, 0, tzinfo=UTC)
    await _seed_world(
        surreal_db,
        now=t0,
        ship_specs=[
            {
                "symbol": "EXCAV-SIPHON",
                "wp": "gas",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_GAS_SIPHON_I],
                "modules": [ShipModuleSymbol.MODULE_GAS_PROCESSOR_I],
                "cargo_capacity": 40,
            },
            {
                "symbol": "EXCAV-NOMOD",
                "wp": "gas",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_GAS_SIPHON_I],
                "modules": [],
            },
            {
                "symbol": "EXCAV-NOMOUNT",
                "wp": "gas",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [],
                "modules": [ShipModuleSymbol.MODULE_GAS_PROCESSOR_I],
            },
            {
                "symbol": "EXCAV-AST",
                "wp": "asteroid",
                "status": ShipNavStatus.IN_ORBIT,
                "mounts": [ShipMountSymbol.MOUNT_GAS_SIPHON_I],
                "modules": [ShipModuleSymbol.MODULE_GAS_PROCESSOR_I],
            },
        ],
    )

    sim = DefaultExtractionSimulator(DefaultSimSettings(), rng=random.Random(55))
    svc = FleetResourcesService(surreal_db, sim, SurveySigner("siphon-secret"))

    res = await svc.siphon_resources("EXCAV", "EXCAV-SIPHON", now=t0)
    assert isinstance(res, SiphonResult)
    assert res.siphon.shipSymbol == "EXCAV-SIPHON"
    assert res.siphon.yield_.symbol in {
        TradeSymbol.HYDROCARBON,
        TradeSymbol.LIQUID_HYDROGEN,
        TradeSymbol.LIQUID_NITROGEN,
    }
    assert res.siphon.yield_.units >= 1
    assert res.cargo.units == res.siphon.yield_.units
    assert res.cooldown.totalSeconds > 0

    with pytest.raises(AppError) as mod_exc:
        await svc.siphon_resources("EXCAV", "EXCAV-NOMOD", now=t0)
    assert mod_exc.value.code == ErrorCode.SHIP_MISSING_MODULE

    with pytest.raises(AppError) as mnt_exc:
        await svc.siphon_resources("EXCAV", "EXCAV-NOMOUNT", now=t0)
    assert mnt_exc.value.code == ErrorCode.SHIP_MISSING_MOUNT

    with pytest.raises(AppError) as wp_exc:
        await svc.siphon_resources("EXCAV", "EXCAV-AST", now=t0)
    assert wp_exc.value.code == ErrorCode.VALIDATION_ERROR


# ---------------------------------------------------------------------------
# 6. Refine
# ---------------------------------------------------------------------------


async def test_refine_materials_ore_fuel_docked_and_guards(surreal_db: AsyncSurreal) -> None:
    """Verify `refine_materials` works docked/in-orbit, consumes inputs, produces outputs, and enforces guards."""
    t0 = datetime(2026, 12, 11, 14, 0, 0, tzinfo=UTC)
    ore_cargo = add_cargo_item(ShipCargo(capacity=100, units=0, inventory=[]), IRON_ORE_GOOD, 60)
    hc_cargo = add_cargo_item(ShipCargo(capacity=100, units=0, inventory=[]), HYDROCARBON_GOOD, 30)

    await _seed_world(
        surreal_db,
        now=t0,
        ship_specs=[
            {
                "symbol": "EXCAV-ORE",
                "wp": "asteroid",
                "status": ShipNavStatus.DOCKED,
                "modules": [ShipModuleSymbol.MODULE_ORE_REFINERY_I],
                "cargo": ore_cargo,
            },
            {
                "symbol": "EXCAV-FUEL",
                "wp": "gas",
                "status": ShipNavStatus.IN_ORBIT,
                "modules": [ShipModuleSymbol.MODULE_FUEL_REFINERY_I],
                "cargo": hc_cargo,
            },
            {
                "symbol": "EXCAV-TRANSIT",
                "wp": "asteroid",
                "origin_wp": "planet",
                "status": ShipNavStatus.IN_TRANSIT,
                "arrival": t0 + timedelta(minutes=5),
                "modules": [ShipModuleSymbol.MODULE_MICRO_REFINERY_I],
                "cargo": ore_cargo,
            },
        ],
    )

    sim = DefaultExtractionSimulator(DefaultSimSettings(), rng=random.Random(77))
    svc = FleetResourcesService(surreal_db, sim, SurveySigner("refine-secret"))

    # 1) Docked ore refinery refines IRON_ORE -> IRON
    ore_res = await svc.refine_materials("EXCAV", "EXCAV-ORE", RefineTarget.IRON, now=t0)
    assert isinstance(ore_res, RefineResult)
    assert ore_res.consumed[0].trade_symbol == TradeSymbol.IRON_ORE
    assert ore_res.produced[0].trade_symbol == TradeSymbol.IRON
    assert ore_res.cooldown.totalSeconds > 0
    inv_by_sym = {i.symbol: i.units for i in ore_res.cargo.inventory}
    assert inv_by_sym.get(TradeSymbol.IRON_ORE, 0) == 60 - ore_res.consumed[0].units
    assert inv_by_sym[TradeSymbol.IRON] == ore_res.produced[0].units

    # Ore refinery cannot refine FUEL -> SHIP_MISSING_MODULE
    with pytest.raises(AppError) as wrong_mod_exc:
        await svc.refine_materials(
            "EXCAV",
            "EXCAV-ORE",
            RefineTarget.FUEL,
            now=t0 + timedelta(seconds=ore_res.cooldown.totalSeconds + 5),
        )
    assert wrong_mod_exc.value.code == ErrorCode.SHIP_MISSING_MODULE

    # 2) In-orbit fuel refinery refines HYDROCARBON -> FUEL
    fuel_res = await svc.refine_materials("EXCAV", "EXCAV-FUEL", "FUEL", now=t0)
    assert fuel_res.produced[0].trade_symbol == TradeSymbol.FUEL
    assert fuel_res.consumed[0].trade_symbol == TradeSymbol.HYDROCARBON

    # Insufficient input cargo -> SHIP_CARGO_MISSING
    with pytest.raises(AppError) as missing_exc:
        await svc.refine_materials(
            "EXCAV",
            "EXCAV-FUEL",
            RefineTarget.FUEL,
            now=t0 + timedelta(seconds=fuel_res.cooldown.totalSeconds + 5),
        )
    assert missing_exc.value.code == ErrorCode.SHIP_CARGO_MISSING

    # 3) In-transit ship -> SHIP_IN_TRANSIT
    with pytest.raises(AppError) as transit_exc:
        await svc.refine_materials("EXCAV", "EXCAV-TRANSIT", RefineTarget.IRON, now=t0)
    assert transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT


# ---------------------------------------------------------------------------
# 7. Chart Waypoint (FleetNavService.chart_waypoint)
# ---------------------------------------------------------------------------


async def test_chart_waypoint_lazy_arrival_reward_and_concurrent_rejection(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify `chart_waypoint` lazily reconciles arrival, rewards once, and rejects concurrent/repeat charts."""
    t0 = datetime(2026, 12, 11, 15, 0, 0, tzinfo=UTC)
    ctx = await _seed_world(
        surreal_db,
        now=t0,
        starting_credits=10_000,
        ship_specs=[
            {
                "symbol": "EXCAV-1",
                "wp": "uncharted",
                "origin_wp": "planet",
                "status": ShipNavStatus.IN_TRANSIT,
                "arrival": t0 - timedelta(seconds=2),  # lazily arrived
            },
            {
                "symbol": "EXCAV-2",
                "wp": "uncharted",
                "status": ShipNavStatus.IN_ORBIT,
            },
            {
                "symbol": "EXCAV-3",
                "wp": "uncharted",
                "status": ShipNavStatus.IN_ORBIT,
            },
            {
                "symbol": "EXCAV-FLYING",
                "wp": "uncharted",
                "origin_wp": "planet",
                "status": ShipNavStatus.IN_TRANSIT,
                "arrival": t0 + timedelta(minutes=10),
            },
        ],
    )
    uncharted_wp: Waypoint = ctx["uncharted_wp"]
    uncharted_sys_sym: str = ctx["uncharted_sys_sym"]

    nav_sim = DefaultNavigationSimulator(DefaultSimSettings())
    exp_sim = DefaultExplorationSimulator(DefaultSimSettings())
    nav_svc = FleetNavService(surreal_db, nav_sim, exploration=exp_sim)

    # In-transit ship before arrival -> SHIP_IN_TRANSIT
    with pytest.raises(AppError) as transit_exc:
        await nav_svc.chart_waypoint("EXCAV", "EXCAV-FLYING", now=t0)
    assert transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT

    # 3 ships (including lazily arrived EXCAV-1) race to chart the same waypoint
    outcomes = await asyncio.gather(
        nav_svc.chart_waypoint("EXCAV", "EXCAV-1", now=t0),
        nav_svc.chart_waypoint("EXCAV", "EXCAV-2", now=t0),
        nav_svc.chart_waypoint("EXCAV", "EXCAV-3", now=t0),
        return_exceptions=True,
    )
    winners = [o for o in outcomes if isinstance(o, ChartResult)]
    already_charted = [
        o
        for o in outcomes
        if isinstance(o, AppError) and o.code == ErrorCode.WAYPOINT_CHARTED
    ]
    assert len(winners) == 1
    assert len(already_charted) == 2

    win = winners[0]
    assert win.chart.waypointSymbol == uncharted_wp.symbol
    assert win.chart.submittedBy == "EXCAV"
    assert win.transaction.totalPrice > 0
    assert win.agent.credits == 10_000 + win.transaction.totalPrice

    # Real traits preserved, UNCHARTED stripped
    trait_syms = {t.symbol for t in win.waypoint.traits}
    assert WaypointTraitSymbol.UNCHARTED not in trait_syms
    assert WaypointTraitSymbol.VAST_RUINS in trait_syms
    assert WaypointTraitSymbol.RARE_METAL_DEPOSITS in trait_syms

    # System has_charted_waypoint updated to true
    sys_after = await UniverseRepository(surreal_db).get_system_row(uncharted_sys_sym)
    assert sys_after is not None and sys_after.get("has_charted_waypoint") is True

    # Repeat chart after completion -> WAYPOINT_CHARTED
    with pytest.raises(AppError) as repeat_exc:
        await nav_svc.chart_waypoint("EXCAV", "EXCAV-2", now=t0)
    assert repeat_exc.value.code == ErrorCode.WAYPOINT_CHARTED
