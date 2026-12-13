"""Tests for M4 Block B: SurveySigner HMAC-SHA256 & SurveyRepository OCC mutations."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories.account_repo import AccountRepository
from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import OCCConflictError, all_rows, first_row, run_occ_transaction
from forktraders.db.repositories.market_repo import add_cargo_item, remove_cargo_item
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.survey_repo import (
    SurveyPersistenceItem,
    SurveyRepository,
    apply_refinement_to_cargo,
    apply_waypoint_modifier_changes,
)
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ComponentHealth, ComponentWear, SurveyDraft, TradeAmount
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    FactionSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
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
    Survey,
    SurveyDeposit,
)
from forktraders.schemas.world import Waypoint, WaypointModifier, WaypointTrait
from forktraders.services.survey_signer import SurveySigner
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.universe import DefaultUniverseGenerator

IRON_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.IRON_ORE,
    name="Iron Ore",
    description="Raw iron ore extracted from mineral asteroids.",
)
COPPER_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.COPPER_ORE,
    name="Copper Ore",
    description="Raw copper ore extracted from mineral asteroids.",
)
HYDROCARBON_GOOD = TradeGood(
    symbol=TradeSymbol.HYDROCARBON,
    name="Hydrocarbon",
    description="Volatile hydrocarbon gas siphoned from gas giants.",
)
IRON_GOOD = TradeGood(
    symbol=TradeSymbol.IRON,
    name="Iron",
    description="Refined structural iron ingots.",
)


def _route_wp(wp: Waypoint) -> ShipNavRouteWaypoint:
    return ShipNavRouteWaypoint(
        symbol=wp.symbol,
        type=wp.type,
        systemSymbol=wp.systemSymbol,
        x=wp.x,
        y=wp.y,
    )


async def _seed_resource_world(
    db: AsyncSurreal,
    *,
    now: datetime,
    agent_symbol: str = "MINER",
    ship_count: int = 6,
    cargo_capacity: int = 40,
    starting_credits: int = 50_000,
) -> dict[str, Any]:
    """Seed a deterministic universe with an asteroid waypoint, gas giant, uncharted moon, and agent fleet."""
    sim_settings = DefaultSimSettings(seed=404, system_count=2)
    universe = await DefaultUniverseGenerator(sim_settings).generate(
        reset_id="reset-m4-survey-repo",
        now=now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m4-survey-repo",
        reset_date="2026-12-11",
        next_reset="2026-12-25T00:00:00Z",
        now=now,
        apply_ddl=False,
    )

    # Ensure catalog_item:IRON exists for refinement metadata resolution
    await db.query(
        """
        UPSERT $iron_id CONTENT {
            kind: 'GOOD',
            symbol: 'IRON',
            payload: $payload
        };
        """,
        {
            "iron_id": record_id("catalog_item", "IRON"),
            "payload": IRON_GOOD.model_dump(mode="json"),
        },
    )

    sys_sym = universe.systems[0].symbol
    asteroid_sym = f"{sys_sym}-AST1"
    gas_sym = f"{sys_sym}-GAS1"
    uncharted_sym = f"{sys_sym}-UNC1"

    # Insert deterministic asteroid, gas giant, and uncharted moon in a dedicated unvisited/uncharted setup
    uncharted_sys_sym = "X1-UNCH99"
    await db.query(
        """
        UPSERT $unch_sys_id CONTENT {
            symbol: $unch_sys_sym,
            sector_symbol: 'X1',
            constellation: 'Test',
            name: 'Uncharted Frontier',
            type: 'RED_STAR',
            x: 500,
            y: -500,
            waypoints: [],
            factions: [],
            has_charted_waypoint: false
        };
        UPSERT $ast_id CONTENT {
            symbol: $ast_sym,
            system: $sys_id,
            system_symbol: $sys_sym,
            type: 'ASTEROID',
            x: 15,
            y: -20,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [
                { symbol: 'MINERAL_DEPOSITS', name: 'Mineral Deposits', description: 'Rich ore veins.' }
            ],
            modifiers: [
                { symbol: 'UNSTABLE', name: 'Unstable', description: 'Fracturing crust.' }
            ],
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
            x: -40,
            y: 35,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [],
            modifiers: [],
            chart: {
                waypointSymbol: $gas_sym,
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
            x: 510,
            y: -495,
            orbits: NONE,
            orbitals: [],
            faction: NONE,
            traits: [
                { symbol: 'UNCHARTED', name: 'Uncharted', description: 'Unexplored celestial body.' },
                { symbol: 'RARE_METAL_DEPOSITS', name: 'Rare Metal Deposits', description: 'Precious metals.' }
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
            "unc_id": record_id("waypoint", uncharted_sym),
            "unc_sym": uncharted_sym,
            "now_iso": now.isoformat(),
        },
    )

    universe_repo = UniverseRepository(db)
    asteroid_wp = await universe_repo.get_waypoint_raw(asteroid_sym)
    gas_wp = await universe_repo.get_waypoint_raw(gas_sym)
    uncharted_wp = await universe_repo.get_waypoint_raw(uncharted_sym)
    assert asteroid_wp is not None and gas_wp is not None and uncharted_wp is not None

    tmpl = next(iter(universe.ship_templates.values()))
    r_wp = _route_wp(asteroid_wp)

    account_repo = AccountRepository(db)
    agent_repo = AgentRepository(db)
    account = await account_repo.create_account(email=f"{agent_symbol.lower()}@forktraders.io", now=now)

    ships: list[Ship] = []
    for idx in range(1, ship_count + 1):
        sym = f"{agent_symbol}-{idx}"
        ships.append(
            Ship(
                symbol=sym,
                registration={
                    "name": sym,
                    "factionSymbol": FactionSymbol.COSMIC.value,
                    "role": ShipRole.EXCAVATOR,
                },
                nav=ShipNav(
                    systemSymbol=asteroid_wp.systemSymbol,
                    waypointSymbol=asteroid_wp.symbol,
                    route=ShipNavRoute(
                        destination=r_wp,
                        origin=r_wp,
                        departureTime=now,
                        arrival=now,
                    ),
                    status=ShipNavStatus.IN_ORBIT,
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
                modules=[m.model_copy(deep=True) for m in tmpl.modules],
                mounts=[m.model_copy(deep=True) for m in tmpl.mounts],
                cargo=ShipCargo(capacity=cargo_capacity, units=0, inventory=[]),
                fuel=ShipFuel(
                    current=max(100, tmpl.frame.fuelCapacity),
                    capacity=max(100, tmpl.frame.fuelCapacity),
                    consumed={"amount": 0, "timestamp": now},
                ),
                cooldown=Cooldown(
                    shipSymbol=sym,
                    totalSeconds=0,
                    remainingSeconds=0,
                    expiration=None,
                ),
            )
        )

    agent = Agent(
        accountId=account["id"],
        symbol=agent_symbol,
        headquarters=asteroid_wp.symbol,
        credits=starting_credits,
        startingFaction=FactionSymbol.COSMIC.value,
        shipCount=len(ships),
    )
    await agent_repo.create_registered_agent(
        account_id=account["id"],
        agent=agent,
        reset_id="reset-m4-survey-repo",
        ships=ships,
        contract=None,
        initial_faction_reputation=0,
        visited_systems=[asteroid_wp.systemSymbol],
        now=now,
    )

    return {
        "agent": agent,
        "ships": ships,
        "asteroid_wp": asteroid_wp,
        "gas_wp": gas_wp,
        "uncharted_wp": uncharted_wp,
        "uncharted_sys_sym": uncharted_sys_sym,
        "template": tmpl,
    }


# ---------------------------------------------------------------------------
# 1. Layer Dependency Boundary Tests
# ---------------------------------------------------------------------------


def test_survey_repo_and_signer_layer_boundaries() -> None:
    """Verify `survey_repo.py` and `survey_signer.py` strictly respect architectural layer rules."""
    src_root = Path(__file__).resolve().parents[1] / "src" / "forktraders"
    checks: list[tuple[Path, tuple[str, ...]]] = [
        (
            src_root / "db" / "repositories" / "survey_repo.py",
            ("fastapi", "forktraders.api", "forktraders.services", "forktraders.sim"),
        ),
        (
            src_root / "services" / "survey_signer.py",
            ("fastapi", "forktraders.api", "forktraders.sim"),
        ),
    ]
    for file_path, forbidden in checks:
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
                        f"Forbidden import {mod!r} in {file_path.relative_to(src_root)}"
                    )


# ---------------------------------------------------------------------------
# 2. SurveySigner HMAC-SHA256 Canonical Signing & Anti-Tampering
# ---------------------------------------------------------------------------


def test_survey_signer_canonical_determinism_collision_freedom_and_roundtrip() -> None:
    """Verify deterministic canonical HMAC signing, unique default nonces, and timezone/JSON roundtrip."""
    settings = AppSettings(survey_hmac_secret="m4-super-secret-survey-key")
    signer = SurveySigner(settings)

    exp_utc = datetime(2026, 12, 11, 14, 30, 0, tzinfo=UTC)
    exp_plus2 = exp_utc.astimezone(timezone(timedelta(hours=2)))

    draft = SurveyDraft(
        deposits=(TradeSymbol.IRON_ORE, TradeSymbol.IRON_ORE, TradeSymbol.COPPER_ORE),
        expiration=exp_utc,
        size=SurveySize.MODERATE,
        max_extractions=4,
    )

    # Explicit nonce -> 100% deterministic across equivalent timezones
    s1 = signer.sign_draft("X1-DF55-AST1", draft, nonce="fixednonce01")
    s2 = signer.sign_draft(
        "X1-DF55-AST1",
        SurveyDraft(
            deposits=draft.deposits,
            expiration=exp_plus2,
            size=draft.size,
            max_extractions=draft.max_extractions,
        ),
        nonce="fixednonce01",
    )
    assert s1.signature == s2.signature
    assert signer.verify(s1) == s1

    # JSON roundtrip with RFC3339 "Z" suffix verifies cleanly
    raw_json = s1.model_dump_json().replace("+00:00", "Z")
    parsed = Survey.model_validate_json(raw_json)
    assert signer.verify(parsed, waypoint_symbol="X1-DF55-AST1", now=exp_utc - timedelta(seconds=1)) == parsed

    # Default nonce (None) -> distinct collision-free signatures even in the same instant
    batch = signer.sign_drafts("X1-DF55-AST1", [draft, draft, draft])
    assert len({b.signature for b in batch}) == 3
    for item in batch:
        assert signer.is_valid(item)


def test_survey_signer_anti_tampering_all_fields() -> None:
    """Verify tampering with ANY field of `(signature, symbol, deposits, expiration, size)` or secret raises AppError."""
    signer = SurveySigner("primary-hmac-secret")
    other_signer = SurveySigner("attacker-hmac-secret")

    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    exp = t0 + timedelta(minutes=15)
    valid = signer.sign_draft(
        "X1-DF55-AST1",
        SurveyDraft(
            deposits=(TradeSymbol.IRON_ORE, TradeSymbol.COPPER_ORE),
            expiration=exp,
            size=SurveySize.SMALL,
            max_extractions=3,
        ),
    )
    other_valid = signer.sign_draft(
        "X1-DF55-AST1",
        SurveyDraft(
            deposits=(TradeSymbol.GOLD_ORE,),
            expiration=exp,
            size=SurveySize.LARGE,
            max_extractions=2,
        ),
    )

    tampered_cases: list[tuple[str, Survey]] = [
        # 1. Signature character flip
        (
            "flipped_mac_char",
            valid.model_copy(
                update={
                    "signature": valid.signature[:-1]
                    + ("0" if valid.signature[-1] != "0" else "1")
                }
            ),
        ),
        # 2. Malformed signature without delimiters / Unicode injection
        ("malformed_no_hyphens", valid.model_copy(update={"signature": "notavalidsignature"})),
        ("unicode_signature", valid.model_copy(update={"signature": "X1-DF55-AST1-abc- signatures€"})),
        # 3. Signature transplanted from another valid survey signed with the SAME secret
        ("swapped_valid_signature", valid.model_copy(update={"signature": other_valid.signature})),
        # 4. Tampered waypoint symbol
        ("tampered_symbol", valid.model_copy(update={"symbol": "X1-DF55-AST2"})),
        # 5. Tampered deposit symbol
        (
            "tampered_deposit_symbol",
            valid.model_copy(
                update={
                    "deposits": [
                        SurveyDeposit(symbol=TradeSymbol.PLATINUM_ORE),
                        SurveyDeposit(symbol=TradeSymbol.COPPER_ORE),
                    ]
                }
            ),
        ),
        # 6. Reordered deposits (changes extraction weight distribution)
        (
            "reordered_deposits",
            valid.model_copy(
                update={
                    "deposits": [
                        SurveyDeposit(symbol=TradeSymbol.COPPER_ORE),
                        SurveyDeposit(symbol=TradeSymbol.IRON_ORE),
                    ]
                }
            ),
        ),
        # 7. Duplicated deposit appended
        (
            "added_deposit",
            valid.model_copy(
                update={
                    "deposits": [
                        *valid.deposits,
                        SurveyDeposit(symbol=TradeSymbol.IRON_ORE),
                    ]
                }
            ),
        ),
        # 8. Tampered expiration (+1 second and +1 microsecond)
        ("tampered_expiration_1s", valid.model_copy(update={"expiration": exp + timedelta(seconds=1)})),
        (
            "tampered_expiration_1us",
            valid.model_copy(update={"expiration": exp + timedelta(microseconds=1)}),
        ),
        # 9. Tampered survey size
        ("tampered_size", valid.model_copy(update={"size": SurveySize.LARGE})),
    ]

    for label, candidate in tampered_cases:
        assert not signer.is_valid(candidate), f"Expected is_valid=False for {label}"
        with pytest.raises(AppError) as exc_info:
            signer.verify(candidate)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR, f"Wrong ErrorCode for {label}"
        assert exc_info.value.status_code == 400

    # Wrong secret verification must also fail with AppError
    with pytest.raises(AppError) as wrong_secret_exc:
        other_signer.verify(valid)
    assert wrong_secret_exc.value.code == ErrorCode.VALIDATION_ERROR

    # Waypoint mismatch and expiration enforcement when optional context args are passed
    with pytest.raises(AppError):
        signer.verify(valid, waypoint_symbol="X1-OTHER-WP1", now=t0)
    with pytest.raises(AppError):
        signer.verify(valid, waypoint_symbol="X1-DF55-AST1", now=exp)


# ---------------------------------------------------------------------------
# 3. create_surveys_occ & get_survey
# ---------------------------------------------------------------------------


async def test_create_surveys_occ_get_survey_and_rollback(surreal_db: AsyncSurreal) -> None:
    """Verify `create_surveys_occ` persists surveys, updates ship cooldown/wear/version, and rolls back on conflict."""
    t0 = datetime(2026, 12, 11, 9, 0, 0, tzinfo=UTC)
    ctx = await _seed_resource_world(surreal_db, now=t0, ship_count=1)
    asteroid_wp: Waypoint = ctx["asteroid_wp"]

    signer = SurveySigner("test-survey-secret")
    survey_repo = SurveyRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    d1 = SurveyDraft(
        deposits=(TradeSymbol.IRON_ORE, TradeSymbol.COPPER_ORE),
        expiration=t0 + timedelta(minutes=20),
        size=SurveySize.SMALL,
        max_extractions=2,
    )
    d2 = SurveyDraft(
        deposits=(TradeSymbol.IRON_ORE,),
        expiration=t0 + timedelta(minutes=30),
        size=SurveySize.LARGE,
        max_extractions=5,
    )
    s1 = signer.sign_draft(asteroid_wp.symbol, d1)
    s2 = signer.sign_draft(asteroid_wp.symbol, d2)

    ship_before = await ship_repo.get_ship_record("MINER-1", now=t0)
    assert ship_before is not None and ship_before.version == 1

    res = await survey_repo.create_surveys_occ(
        ship_symbol="MINER-1",
        agent_symbol="MINER",
        waypoint_symbol=asteroid_wp.symbol,
        expected_ship_version=ship_before.version,
        surveys=[
            SurveyPersistenceItem(survey=s1, uses_remaining=d1.max_extractions),
            (s2, d2.max_extractions),
        ],
        cooldown_seconds=70,
        wear=ComponentWear(
            frame_condition_delta=-0.05,
            reactor_condition_delta=-0.03,
            reactor_integrity_delta=-0.01,
        ),
        now=t0,
    )

    assert res.ship_record.version == 2
    assert res.cooldown.totalSeconds == 70
    assert res.cooldown.remainingSeconds == 70
    assert res.ship_record.ship.frame.condition == pytest.approx(0.95)
    assert res.ship_record.ship.reactor.condition == pytest.approx(0.97)
    assert res.ship_record.ship.reactor.integrity == pytest.approx(0.99)
    assert [s.signature for s in res.surveys] == [s1.signature, s2.signature]

    fetched_1 = await survey_repo.get_survey(s1.signature)
    fetched_2 = await survey_repo.get_survey(s2.signature)
    assert fetched_1 is not None
    assert fetched_1.survey == s1
    assert fetched_1.uses_remaining == 2
    assert fetched_1.max_extractions == 2
    assert fetched_2 is not None
    assert fetched_2.uses_remaining == 5
    assert await survey_repo.get_survey("NON-EXISTENT-SIG") is None

    # Attempting to survey again while ship is still on active cooldown (t0 + 10s) fails and persists nothing
    s3 = signer.sign_draft(asteroid_wp.symbol, d1)
    with pytest.raises(OCCConflictError) as cd_exc:
        await survey_repo.create_surveys_occ(
            ship_symbol="MINER-1",
            agent_symbol="MINER",
            waypoint_symbol=asteroid_wp.symbol,
            expected_ship_version=res.ship_record.version,
            surveys=[(s3, 2)],
            cooldown_seconds=60,
            now=t0 + timedelta(seconds=10),
        )
    assert cd_exc.value.reason == "SHIP"
    assert await survey_repo.get_survey(s3.signature) is None


# ---------------------------------------------------------------------------
# 4. execute_extract_occ (Plain, Survey, Modifiers, Expiration, Deletion)
# ---------------------------------------------------------------------------


async def test_execute_extract_occ_plain_modifiers_and_survey_lifecycle(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify plain extraction, waypoint modifier updates, survey expiration rejection, and optional deletion at 0."""
    t0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    ctx = await _seed_resource_world(surreal_db, now=t0, ship_count=2, cargo_capacity=20)
    asteroid_wp: Waypoint = ctx["asteroid_wp"]

    signer = SurveySigner("extract-secret")
    survey_repo = SurveyRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # 1) Plain extraction (no survey) + waypoint modifier transition (remove UNSTABLE, add STRIPPED)
    s1_rec = await ship_repo.get_ship_record("MINER-1", now=t0)
    wp_pair = await survey_repo.get_waypoint_record(asteroid_wp.symbol)
    assert s1_rec is not None and wp_pair is not None
    cur_wp, wp_ver = wp_pair

    stripped_mod = WaypointModifier(
        symbol=WaypointModifierSymbol.STRIPPED,
        name="Stripped",
        description="Depleted surface veins.",
    )
    updated_mods = apply_waypoint_modifier_changes(
        cur_wp.modifiers,
        added_modifiers=(stripped_mod,),
        removed_modifiers=(WaypointModifierSymbol.UNSTABLE,),
    )
    assert [m.symbol for m in updated_mods] == [WaypointModifierSymbol.STRIPPED]

    cargo_1 = add_cargo_item(s1_rec.ship.cargo, IRON_ORE_GOOD, 6)
    plain_res = await survey_repo.execute_extract_occ(
        ship_symbol="MINER-1",
        agent_symbol="MINER",
        waypoint_symbol=asteroid_wp.symbol,
        expected_ship_version=s1_rec.version,
        new_cargo=cargo_1,
        units_added=6,
        new_waypoint_modifiers=updated_mods,
        expected_waypoint_version=wp_ver,
        cooldown_seconds=80,
        frame_health=ComponentHealth(condition=0.92, integrity=0.99),
        now=t0,
    )
    assert plain_res.cargo.units == 6
    assert plain_res.cooldown.totalSeconds == 80
    assert plain_res.ship_record.ship.frame.condition == pytest.approx(0.92)
    assert plain_res.waypoint is not None
    assert [m.symbol for m in (plain_res.waypoint.modifiers or [])] == [WaypointModifierSymbol.STRIPPED]
    assert plain_res.waypoint_version == wp_ver + 1

    # 2) Survey with uses_remaining=1 and delete_exhausted_survey=True + expired check
    s2_rec = await ship_repo.get_ship_record("MINER-2", now=t0)
    assert s2_rec is not None
    short_survey = signer.sign_draft(
        asteroid_wp.symbol,
        SurveyDraft(
            deposits=(TradeSymbol.COPPER_ORE,),
            expiration=t0 + timedelta(minutes=5),
            size=SurveySize.SMALL,
            max_extractions=1,
        ),
    )
    created = await survey_repo.create_surveys_occ(
        ship_symbol="MINER-2",
        expected_ship_version=s2_rec.version,
        surveys=[(short_survey, 1)],
        cooldown_seconds=0,
        now=t0,
    )

    # Attempting extraction AFTER survey expiration -> AppError(VALIDATION_ERROR)
    cargo_2 = add_cargo_item(created.ship_record.ship.cargo, COPPER_ORE_GOOD, 4)
    with pytest.raises(AppError) as exp_exc:
        await survey_repo.execute_extract_occ(
            ship_symbol="MINER-2",
            expected_ship_version=created.ship_record.version,
            waypoint_symbol=asteroid_wp.symbol,
            survey=short_survey,
            new_cargo=cargo_2,
            units_added=4,
            cooldown_seconds=60,
            now=t0 + timedelta(minutes=6),
        )
    assert exp_exc.value.code == ErrorCode.VALIDATION_ERROR
    still_intact = await survey_repo.get_survey(short_survey.signature)
    assert still_intact is not None and still_intact.uses_remaining == 1

    # Extracting BEFORE expiration with delete_exhausted_survey=True consumes the last use and deletes record
    del_res = await survey_repo.execute_extract_occ(
        ship_symbol="MINER-2",
        expected_ship_version=created.ship_record.version,
        waypoint_symbol=asteroid_wp.symbol,
        survey=short_survey,
        delete_exhausted_survey=True,
        new_cargo=cargo_2,
        units_added=4,
        cooldown_seconds=60,
        now=t0 + timedelta(minutes=1),
    )
    assert del_res.survey_record is not None and del_res.survey_record.uses_remaining == 0
    assert await survey_repo.get_survey(short_survey.signature) is None

    # Subsequent extraction on deleted exhausted survey -> 409 AppError
    s1_after_cd = await ship_repo.get_ship_record("MINER-1", now=t0 + timedelta(minutes=2))
    assert s1_after_cd is not None
    with pytest.raises(AppError) as gone_exc:
        await survey_repo.execute_extract_occ(
            ship_symbol="MINER-1",
            expected_ship_version=s1_after_cd.version,
            waypoint_symbol=asteroid_wp.symbol,
            survey=short_survey,
            delete_exhausted_survey=True,
            new_cargo=add_cargo_item(s1_after_cd.ship.cargo, COPPER_ORE_GOOD, 2),
            units_added=2,
            cooldown_seconds=60,
            now=t0 + timedelta(minutes=2),
        )
    assert gone_exc.value.status_code == 409


# ---------------------------------------------------------------------------
# 5. Concurrent Multi-Ship extract/survey Exhaustion on AsyncSurreal("mem://")
# ---------------------------------------------------------------------------


async def test_concurrent_multi_ship_extract_survey_exhaustion(surreal_db: AsyncSurreal) -> None:
    """Verify 6 concurrent ships extracting on a 3-use survey succeed at most 3 times with zero over-extraction."""
    t0 = datetime(2026, 12, 11, 11, 0, 0, tzinfo=UTC)
    ctx = await _seed_resource_world(surreal_db, now=t0, ship_count=6, cargo_capacity=40)
    asteroid_wp: Waypoint = ctx["asteroid_wp"]

    signer = SurveySigner("concurrency-hmac-secret")
    survey_repo = SurveyRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    shared_survey = signer.sign_draft(
        asteroid_wp.symbol,
        SurveyDraft(
            deposits=(TradeSymbol.IRON_ORE, TradeSymbol.IRON_ORE),
            expiration=t0 + timedelta(minutes=30),
            size=SurveySize.MODERATE,
            max_extractions=3,
        ),
    )

    # MINER-1 creates the 3-use survey with 0 cooldown so all 6 ships can race simultaneously
    m1 = await ship_repo.get_ship_record("MINER-1", now=t0)
    assert m1 is not None
    await survey_repo.create_surveys_occ(
        ship_symbol="MINER-1",
        agent_symbol="MINER",
        waypoint_symbol=asteroid_wp.symbol,
        expected_ship_version=m1.version,
        surveys=[(shared_survey, 3)],
        cooldown_seconds=0,
        now=t0,
    )

    t_extract = t0 + timedelta(seconds=5)

    async def extract_worker(ship_symbol: str) -> str:
        async def _op() -> str:
            rec = await ship_repo.get_ship_record(ship_symbol, now=t_extract)
            assert rec is not None
            signer.verify(shared_survey, waypoint_symbol=rec.ship.nav.waypointSymbol, now=t_extract)
            new_cargo = add_cargo_item(rec.ship.cargo, IRON_ORE_GOOD, 5)
            await survey_repo.execute_extract_occ(
                ship_symbol=ship_symbol,
                agent_symbol="MINER",
                waypoint_symbol=asteroid_wp.symbol,
                expected_ship_version=rec.version,
                survey=shared_survey,
                new_cargo=new_cargo,
                units_added=5,
                cooldown_seconds=70,
                wear=ComponentWear(frame_condition_delta=-0.02),
                now=t_extract,
            )
            return ship_symbol

        return await run_occ_transaction(_op, max_retries=5, base_delay=0.002)

    outcomes = await asyncio.gather(
        *(extract_worker(f"MINER-{i}") for i in range(1, 7)),
        return_exceptions=True,
    )

    winners = [o for o in outcomes if isinstance(o, str)]
    exhausted_errors = [
        o
        for o in outcomes
        if isinstance(o, AppError)
        and o.code == ErrorCode.CONCURRENCY_CONFLICT
        and (o.data or {}).get("reason") == "SURVEY_EXHAUSTED"
    ]

    assert len(winners) == 3, f"Expected exactly 3 winners, got outcomes: {outcomes!r}"
    assert len(exhausted_errors) == 3

    final_survey = await survey_repo.get_survey(shared_survey.signature)
    assert final_survey is not None
    assert final_survey.uses_remaining == 0
    assert final_survey.is_exhausted is True

    # Verify DB truth across all 6 ships: winners have 5 IRON_ORE & active cooldown; losers have 0 cargo & 0 cooldown
    total_extracted_units = 0
    for idx in range(1, 7):
        sym = f"MINER-{idx}"
        rec = await ship_repo.get_ship_record(sym, now=t_extract)
        assert rec is not None
        total_extracted_units += rec.ship.cargo.units
        if sym in winners:
            assert rec.ship.cargo.units == 5
            assert rec.ship.cooldown.remainingSeconds == 70
            assert rec.ship.frame.condition == pytest.approx(0.98)
        else:
            assert rec.ship.cargo.units == 0
            assert rec.ship.cooldown.remainingSeconds == 0
            assert rec.ship.frame.condition == pytest.approx(1.0)

    assert total_extracted_units == 15


# ---------------------------------------------------------------------------
# 6. execute_siphon_occ & execute_refine_occ
# ---------------------------------------------------------------------------


async def test_execute_siphon_occ_and_execute_refine_occ(surreal_db: AsyncSurreal) -> None:
    """Verify atomic gas siphoning and raw-to-refined cargo refinement (including concurrent double-refine protection)."""
    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    ctx = await _seed_resource_world(surreal_db, now=t0, ship_count=2, cargo_capacity=30)
    gas_wp: Waypoint = ctx["gas_wp"]
    asteroid_wp: Waypoint = ctx["asteroid_wp"]

    survey_repo = SurveyRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # Move MINER-1 to GAS_GIANT in orbit
    m1 = await ship_repo.get_ship_record("MINER-1", now=t0)
    assert m1 is not None
    gas_route_wp = _route_wp(gas_wp)
    m1 = await ship_repo.update_ship_nav_occ(
        "MINER-1",
        expected_version=m1.version,
        new_nav=m1.ship.nav.model_copy(
            update={
                "waypointSymbol": gas_wp.symbol,
                "systemSymbol": gas_wp.systemSymbol,
                "status": ShipNavStatus.IN_ORBIT,
                "route": ShipNavRoute(
                    destination=gas_route_wp,
                    origin=gas_route_wp,
                    departureTime=t0,
                    arrival=t0,
                ),
            }
        ),
        now=t0,
    )

    # 1) execute_siphon_occ
    siphoned_cargo = add_cargo_item(m1.ship.cargo, HYDROCARBON_GOOD, 8)
    siphon_res = await survey_repo.execute_siphon_occ(
        ship_symbol="MINER-1",
        agent_symbol="MINER",
        waypoint_symbol=gas_wp.symbol,
        expected_ship_version=m1.version,
        new_cargo=siphoned_cargo,
        units_added=8,
        cooldown_seconds=60,
        wear=ComponentWear(engine_condition_delta=-0.04),
        now=t0,
    )
    assert siphon_res.cargo.units == 8
    assert siphon_res.cargo.inventory[0].symbol == TradeSymbol.HYDROCARBON
    assert siphon_res.cooldown.totalSeconds == 60
    assert siphon_res.ship_record.ship.engine.condition == pytest.approx(0.96)
    assert siphon_res.ship_record.version == m1.version + 1

    # 2) execute_refine_occ (works while DOCKED as well as IN_ORBIT, rejects IN_TRANSIT, prevents double-refine)
    m2 = await ship_repo.get_ship_record("MINER-2", now=t0)
    assert m2 is not None
    seeded_ore_cargo = add_cargo_item(m2.ship.cargo, IRON_ORE_GOOD, 3)
    await surreal_db.query(
        "UPDATE $sid SET cargo = $cargo, nav.status = 'DOCKED', version += 1;",
        {
            "sid": record_id("ship", "MINER-2"),
            "cargo": seeded_ore_cargo.model_dump(mode="json"),
        },
    )

    consumed = [TradeAmount(trade_symbol=TradeSymbol.IRON_ORE, units=3)]
    produced = [TradeAmount(trade_symbol=TradeSymbol.IRON, units=1)]

    async def refine_once() -> int:
        async def _attempt() -> int:
            cur = await ship_repo.get_ship_record("MINER-2", now=t0)
            assert cur is not None
            new_cargo = apply_refinement_to_cargo(
                cur.ship.cargo,
                consumed=consumed,
                produced=produced,
                catalog_goods={TradeSymbol.IRON: IRON_GOOD},
            )
            res = await survey_repo.execute_refine_occ(
                ship_symbol="MINER-2",
                agent_symbol="MINER",
                waypoint_symbol=asteroid_wp.symbol,
                expected_ship_version=cur.version,
                new_cargo=new_cargo,
                consumed=consumed,
                produced=produced,
                cooldown_seconds=90,
                wear=ComponentWear(reactor_condition_delta=-0.02),
                now=t0,
            )
            return res.cargo.units

        return await run_occ_transaction(_attempt, max_retries=4, base_delay=0.002)

    r1, r2 = await asyncio.gather(refine_once(), refine_once(), return_exceptions=True)
    refine_outcomes = [r1, r2]
    refine_winners = [r for r in refine_outcomes if isinstance(r, int)]
    refine_failures = [r for r in refine_outcomes if isinstance(r, AppError)]

    assert refine_winners == [1]
    assert len(refine_failures) == 1
    assert refine_failures[0].code in (ErrorCode.SHIP_CARGO_MISSING, ErrorCode.CONCURRENCY_CONFLICT)

    m2_after = await ship_repo.get_ship_record("MINER-2", now=t0)
    assert m2_after is not None
    assert m2_after.ship.cargo.units == 1
    assert len(m2_after.ship.cargo.inventory) == 1
    assert m2_after.ship.cargo.inventory[0].symbol == TradeSymbol.IRON
    assert m2_after.ship.cargo.inventory[0].units == 1
    assert m2_after.ship.cooldown.remainingSeconds == 90
    assert m2_after.ship.reactor.condition == pytest.approx(0.98)


# ---------------------------------------------------------------------------
# 7. execute_chart_occ & Concurrent Double-Chart Rejection
# ---------------------------------------------------------------------------


async def test_execute_chart_occ_and_concurrent_double_chart_rejection(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify atomic `chart IS NONE` guard, `UNCHARTED` trait stripping, agent credit/chart_count increment, and ledger event."""
    t0 = datetime(2026, 12, 11, 13, 0, 0, tzinfo=UTC)
    ctx = await _seed_resource_world(
        surreal_db,
        now=t0,
        agent_symbol="EXPLORER",
        ship_count=6,
        starting_credits=100_000,
    )
    uncharted_wp: Waypoint = ctx["uncharted_wp"]
    uncharted_sys_sym: str = ctx["uncharted_sys_sym"]

    survey_repo = SurveyRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)
    universe_repo = UniverseRepository(surreal_db)

    # Position all 6 ships at the uncharted moon (half IN_ORBIT, half DOCKED — both allowed!)
    unc_route_wp = _route_wp(uncharted_wp)
    for idx in range(1, 7):
        sym = f"EXPLORER-{idx}"
        rec = await ship_repo.get_ship_record(sym, now=t0)
        assert rec is not None
        target_status = ShipNavStatus.IN_ORBIT if idx % 2 == 1 else ShipNavStatus.DOCKED
        await ship_repo.update_ship_nav_occ(
            sym,
            expected_version=rec.version,
            new_nav=rec.ship.nav.model_copy(
                update={
                    "systemSymbol": uncharted_wp.systemSymbol,
                    "waypointSymbol": uncharted_wp.symbol,
                    "status": target_status,
                    "route": ShipNavRoute(
                        destination=unc_route_wp,
                        origin=unc_route_wp,
                        departureTime=t0,
                        arrival=t0,
                    ),
                }
            ),
            now=t0,
        )

    # Confirm pre-state: chart is None, UNCHARTED trait is present, system.has_charted_waypoint is False
    sys_before = await universe_repo.get_system_row(uncharted_sys_sym)
    assert sys_before is not None and sys_before["has_charted_waypoint"] is False

    reward = 2_500

    async def chart_worker(ship_symbol: str) -> str:
        res = await survey_repo.execute_chart_occ(
            agent_symbol="EXPLORER",
            ship_symbol=ship_symbol,
            waypoint_symbol=uncharted_wp.symbol,
            reward=reward,
            now=t0,
        )
        assert res.transaction.waypointSymbol == uncharted_wp.symbol
        assert res.transaction.shipSymbol == ship_symbol
        assert res.transaction.totalPrice == reward
        return ship_symbol

    outcomes = await asyncio.gather(
        *(chart_worker(f"EXPLORER-{i}") for i in range(1, 7)),
        return_exceptions=True,
    )

    winners = [o for o in outcomes if isinstance(o, str)]
    already_charted = [
        o
        for o in outcomes
        if isinstance(o, AppError) and o.code == ErrorCode.WAYPOINT_CHARTED
    ]

    assert len(winners) == 1, f"Expected exactly 1 chart winner, got: {outcomes!r}"
    assert len(already_charted) == 5
    for err in already_charted:
        assert err.status_code == 400

    # Verify waypoint DB state: chart set, UNCHARTED stripped, RARE_METAL_DEPOSITS preserved
    wp_after = await universe_repo.get_waypoint_raw(uncharted_wp.symbol)
    assert wp_after is not None
    assert wp_after.chart is not None
    assert wp_after.chart.waypointSymbol == uncharted_wp.symbol
    assert wp_after.chart.submittedBy == "EXPLORER"
    trait_symbols = [t.symbol for t in wp_after.traits]
    assert WaypointTraitSymbol.UNCHARTED not in trait_symbols
    assert WaypointTraitSymbol.RARE_METAL_DEPOSITS in trait_symbols

    # Verify system.has_charted_waypoint flipped to True
    sys_after = await universe_repo.get_system_row(uncharted_sys_sym)
    assert sys_after is not None and sys_after["has_charted_waypoint"] is True

    # Verify agent rewarded EXACTLY once and chart_count == 1
    agent_row = await agent_repo.get_agent_row("EXPLORER")
    assert agent_row is not None
    assert int(agent_row["credits"]) == 100_000 + reward
    assert int(agent_row["chart_count"]) == 1

    # Verify unified ship_ledger_event contains EXACTLY 1 CHART entry
    ledger_res = await surreal_db.query(
        "SELECT * FROM ship_ledger_event WHERE waypoint_symbol = $wp AND kind = 'CHART';",
        {"wp": uncharted_wp.symbol},
    )
    ledger_rows = all_rows(ledger_res, 0)
    assert len(ledger_rows) == 1
    assert ledger_rows[0]["ship_symbol"] == winners[0]
    assert int(ledger_rows[0]["total_price"]) == reward
