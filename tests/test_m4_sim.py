"""M4 Block A tests: DefaultExtractionSimulator, DefaultExplorationSimulator, settings, and profile wiring."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.domain.simulation import (
    ExplorationSimulator,
    ExtractionSimulator,
    RefineTarget,
    ScanScope,
)
from forktraders.schemas.enums import (
    ShipConditionComponent,
    ShipConditionEventSymbol,
    ShipCrewRotation,
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipReactorSymbol,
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
    ShipCargoItem,
    ShipCrew,
    ShipFuel,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipRegistration,
    Survey,
    SurveyDeposit,
)
from forktraders.schemas.world import Waypoint, WaypointModifier
from forktraders.sim.default.catalog import MODULES, MOUNTS, SHIP_TEMPLATES, make_waypoint_trait
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.exploration import DefaultExplorationSimulator
from forktraders.sim.default.extraction import DefaultExtractionSimulator
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


def _make_waypoint(
    symbol: str = "X1-A1-B2",
    waypoint_type: WaypointType = WaypointType.ASTEROID,
    traits: list[WaypointTraitSymbol] | None = None,
    modifiers: list[WaypointModifierSymbol] | None = None,
) -> Waypoint:
    return Waypoint(
        symbol=symbol,
        type=waypoint_type,
        systemSymbol="X1-A1",
        x=10,
        y=20,
        orbitals=[],
        traits=[make_waypoint_trait(t) for t in (traits or [])],
        modifiers=(
            [
                WaypointModifier(symbol=m, name=m.value.title(), description=f"Modifier {m.value}")
                for m in modifiers
            ]
            if modifiers is not None
            else None
        ),
        isUnderConstruction=False,
    )


def _make_ship(
    ship_type: ShipType = ShipType.SHIP_ORE_HOUND,
    *,
    symbol: str = "AGENT-1",
    flight_mode: ShipNavFlightMode = ShipNavFlightMode.CRUISE,
    frame_condition: float = 1.0,
    reactor_condition: float = 1.0,
    reactor_power_output: int | None = None,
    extra_mounts: list[ShipMountSymbol] | None = None,
    extra_modules: list[ShipModuleSymbol] | None = None,
) -> Ship:
    tpl = SHIP_TEMPLATES[ship_type]
    now = datetime(2026, 1, 1, tzinfo=UTC)
    wp = ShipNavRouteWaypoint(
        symbol="X1-A1-B2",
        type=WaypointType.ASTEROID,
        systemSymbol="X1-A1",
        x=10,
        y=20,
    )
    frame = tpl.frame.model_copy(update={"condition": frame_condition})
    reactor_updates: dict[str, object] = {"condition": reactor_condition}
    if reactor_power_output is not None:
        reactor_updates["powerOutput"] = reactor_power_output
    reactor = tpl.reactor.model_copy(update=reactor_updates)

    mounts = list(tpl.mounts)
    for m_sym in extra_mounts or []:
        mounts.append(MOUNTS[m_sym.value])

    modules = list(tpl.modules)
    for mod_sym in extra_modules or []:
        modules.append(MODULES[mod_sym.value])

    return Ship(
        symbol=symbol,
        registration=ShipRegistration(
            name=symbol,
            factionSymbol="COSMIC",
            role=ShipRole.EXCAVATOR,
        ),
        nav=ShipNav(
            systemSymbol="X1-A1",
            waypointSymbol="X1-A1-B2",
            route=ShipNavRoute(
                destination=wp,
                origin=wp,
                departureTime=now,
                arrival=now,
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
        engine=tpl.engine.model_copy(),
        modules=modules,
        mounts=mounts,
        cargo=ShipCargo(capacity=40, units=0, inventory=[]),
        fuel=ShipFuel(current=100, capacity=100),
        cooldown=Cooldown(shipSymbol=symbol, totalSeconds=0, remainingSeconds=0),
    )


async def test_profile_wiring_and_protocol_conformance() -> None:
    registry = create_default_registry()
    bundle = registry.build(AppSettings(), SimulationContext(db=AsyncSurreal("mem://")))
    assert isinstance(bundle.extraction, DefaultExtractionSimulator)
    assert isinstance(bundle.extraction, ExtractionSimulator)
    assert isinstance(bundle.exploration, DefaultExplorationSimulator)
    assert isinstance(bundle.exploration, ExplorationSimulator)


async def test_create_surveys_respects_traits_and_cooldown_scaling() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExtractionSimulator(DefaultSimSettings(), rng=random.Random(42))
    waypoint = _make_waypoint(traits=[WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS])

    low_power_ship = _make_ship(ShipType.SHIP_SURVEYOR, reactor_power_output=3)
    high_power_ship = _make_ship(ShipType.SHIP_SURVEYOR, reactor_power_output=60)

    low_outcome = await sim.create_surveys(low_power_ship, waypoint, now)
    high_outcome = await sim.create_surveys(high_power_ship, waypoint, now)

    assert len(low_outcome.surveys) >= 1
    for draft in low_outcome.surveys:
        assert draft.expiration > now
        assert draft.max_extractions > 0
        assert set(draft.deposits).issubset(
            {TradeSymbol.SILVER_ORE, TradeSymbol.GOLD_ORE, TradeSymbol.PLATINUM_ORE}
        )
    assert high_outcome.cooldown_seconds < low_outcome.cooldown_seconds


async def test_extract_with_and_without_survey_and_cargo_cap() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExtractionSimulator(
        DefaultSimSettings(extract_stripped_probability=0.0, extract_unstable_probability=0.0),
        rng=random.Random(7),
    )
    ship = _make_ship(ShipType.SHIP_ORE_HOUND)
    waypoint = _make_waypoint(traits=[WaypointTraitSymbol.COMMON_METAL_DEPOSITS])

    no_survey = await sim.extract(ship, waypoint, None, available_cargo_space=100, now=now)
    assert no_survey.yield_good.symbol in {
        TradeSymbol.IRON_ORE,
        TradeSymbol.COPPER_ORE,
        TradeSymbol.ALUMINUM_ORE,
    }
    assert no_survey.units >= 1

    survey = Survey(
        signature="sig-1",
        symbol=waypoint.symbol,
        deposits=[
            SurveyDeposit(symbol=TradeSymbol.GOLD_ORE),
            SurveyDeposit(symbol=TradeSymbol.GOLD_ORE),
        ],
        expiration=now + timedelta(minutes=30),
        size=SurveySize.LARGE,
    )
    with_survey = await sim.extract(ship, waypoint, survey, available_cargo_space=100, now=now)
    assert with_survey.yield_good.symbol == TradeSymbol.GOLD_ORE
    assert with_survey.units > 0

    capped = await sim.extract(ship, waypoint, survey, available_cargo_space=2, now=now)
    assert capped.units == 2

    full = await sim.extract(ship, waypoint, survey, available_cargo_space=0, now=now)
    assert full.units == 0


async def test_extract_waypoint_modifier_transitions_and_stripped_penalty() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    ship = _make_ship(ShipType.SHIP_ORE_HOUND)

    sim_trigger = DefaultExtractionSimulator(
        DefaultSimSettings(extract_stripped_probability=1.0, extract_unstable_probability=1.0),
        rng=random.Random(1),
    )
    fresh_wp = _make_waypoint(traits=[WaypointTraitSymbol.COMMON_METAL_DEPOSITS])
    outcome = await sim_trigger.extract(ship, fresh_wp, None, available_cargo_space=50, now=now)
    added_syms = {m.symbol for m in outcome.added_modifiers}
    assert added_syms == {WaypointModifierSymbol.STRIPPED, WaypointModifierSymbol.UNSTABLE}

    sim_yield = DefaultExtractionSimulator(
        DefaultSimSettings(
            extract_base_min_yield=10,
            extract_base_max_yield=10,
            extract_stripped_yield_multiplier=0.25,
            extract_stripped_probability=0.0,
            extract_unstable_probability=0.0,
        ),
        rng=random.Random(1),
    )
    stripped_wp = _make_waypoint(
        traits=[WaypointTraitSymbol.COMMON_METAL_DEPOSITS],
        modifiers=[WaypointModifierSymbol.STRIPPED],
    )
    normal_out = await sim_yield.extract(ship, fresh_wp, None, available_cargo_space=100, now=now)
    stripped_out = await sim_yield.extract(ship, stripped_wp, None, available_cargo_space=100, now=now)
    assert stripped_out.units < normal_out.units
    assert stripped_out.added_modifiers == ()


async def test_extract_wear_and_condition_events() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExtractionSimulator(
        DefaultSimSettings(extract_stripped_probability=0.0, extract_unstable_probability=0.0),
        rng=random.Random(3),
    )
    degraded_ship = _make_ship(
        ShipType.SHIP_ORE_HOUND,
        frame_condition=0.2,
        reactor_condition=0.2,
    )
    waypoint = _make_waypoint(traits=[WaypointTraitSymbol.MINERAL_DEPOSITS])
    outcome = await sim.extract(degraded_ship, waypoint, None, available_cargo_space=50, now=now)

    assert outcome.wear.frame_condition_delta < 0.0
    assert outcome.wear.reactor_condition_delta < 0.0
    event_components = {e.component for e in outcome.events}
    assert ShipConditionComponent.FRAME in event_components
    assert ShipConditionComponent.REACTOR in event_components
    assert any(
        e.symbol == ShipConditionEventSymbol.VIBRATION_DAMAGE_FROM_DRILLING
        for e in outcome.events
    )


async def test_siphon_gas_giant_and_non_gas_giant_error() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExtractionSimulator(DefaultSimSettings(), rng=random.Random(5))
    ship = _make_ship(ShipType.SHIP_SIPHON_DRONE)

    gas_giant = _make_waypoint(
        waypoint_type=WaypointType.GAS_GIANT,
        traits=[WaypointTraitSymbol.JOVIAN, WaypointTraitSymbol.EXPLOSIVE_GASES],
    )
    outcome = await sim.siphon(ship, gas_giant, available_cargo_space=20, now=now)
    assert outcome.yield_good.symbol in {
        TradeSymbol.HYDROCARBON,
        TradeSymbol.LIQUID_HYDROGEN,
        TradeSymbol.LIQUID_NITROGEN,
    }
    assert 1 <= outcome.units <= 20
    assert outcome.cooldown_seconds >= 5

    capped = await sim.siphon(ship, gas_giant, available_cargo_space=1, now=now)
    assert capped.units == 1

    planet = _make_waypoint(waypoint_type=WaypointType.PLANET)
    with pytest.raises(ValueError, match="GAS_GIANT"):
        await sim.siphon(ship, planet, available_cargo_space=20, now=now)


@pytest.mark.parametrize(
    ("target", "expected_input", "expected_output"),
    [
        (RefineTarget.IRON, TradeSymbol.IRON_ORE, TradeSymbol.IRON),
        (RefineTarget.COPPER, TradeSymbol.COPPER_ORE, TradeSymbol.COPPER),
        (RefineTarget.SILVER, TradeSymbol.SILVER_ORE, TradeSymbol.SILVER),
        (RefineTarget.GOLD, TradeSymbol.GOLD_ORE, TradeSymbol.GOLD),
        (RefineTarget.ALUMINUM, TradeSymbol.ALUMINUM_ORE, TradeSymbol.ALUMINUM),
        (RefineTarget.PLATINUM, TradeSymbol.PLATINUM_ORE, TradeSymbol.PLATINUM),
        (RefineTarget.URANITE, TradeSymbol.URANITE_ORE, TradeSymbol.URANITE),
        (RefineTarget.MERITIUM, TradeSymbol.MERITIUM_ORE, TradeSymbol.MERITIUM),
        (RefineTarget.FUEL, TradeSymbol.HYDROCARBON, TradeSymbol.FUEL),
    ],
)
async def test_plan_refinement_all_recipes(
    target: RefineTarget,
    expected_input: TradeSymbol,
    expected_output: TradeSymbol,
) -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExtractionSimulator(DefaultSimSettings())
    ship = _make_ship(ShipType.SHIP_REFINING_FREIGHTER)
    cargo = ShipCargo(
        capacity=100,
        units=9,
        inventory=[
            ShipCargoItem(
                symbol=expected_input,
                name=expected_input.value,
                description="Raw material",
                units=9,
            )
        ],
    )
    plan = await sim.plan_refinement(ship, target, cargo, now)
    assert plan.consumed[0].trade_symbol == expected_input
    assert plan.consumed[0].units == 9
    assert plan.produced[0].trade_symbol == expected_output
    assert plan.produced[0].units > 0
    assert plan.cooldown_seconds >= 5


async def test_plan_refinement_insufficient_cargo_raises() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExtractionSimulator(DefaultSimSettings())
    ship = _make_ship(ShipType.SHIP_REFINING_FREIGHTER)
    cargo = ShipCargo(capacity=100, units=0, inventory=[])

    with pytest.raises(ValueError, match="Insufficient"):
        await sim.plan_refinement(ship, RefineTarget.IRON, cargo, now)


async def test_exploration_scan_profile_and_stealth_detection() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExplorationSimulator(DefaultSimSettings())

    probe = _make_ship(ShipType.SHIP_PROBE, reactor_power_output=3)
    explorer = _make_ship(
        ShipType.SHIP_EXPLORER,
        reactor_power_output=40,
        extra_mounts=[ShipMountSymbol.MOUNT_SENSOR_ARRAY_II],
    )

    sys_profile = await sim.get_scan_profile(explorer, ScanScope.SYSTEM, now)
    wp_profile = await sim.get_scan_profile(explorer, ScanScope.WAYPOINT, now)
    ship_profile = await sim.get_scan_profile(explorer, ScanScope.SHIP, now)
    probe_ship_profile = await sim.get_scan_profile(probe, ScanScope.SHIP, now)

    assert sys_profile.max_distance > wp_profile.max_distance > ship_profile.max_distance
    assert ship_profile.max_distance > probe_ship_profile.max_distance
    assert ship_profile.cooldown_seconds < probe_ship_profile.cooldown_seconds

    normal_target = _make_ship(ShipType.SHIP_LIGHT_HAULER, symbol="TARGET-1", flight_mode=ShipNavFlightMode.CRUISE)
    stealth_target = _make_ship(ShipType.SHIP_LIGHT_HAULER, symbol="TARGET-2", flight_mode=ShipNavFlightMode.STEALTH)

    mid_distance = ship_profile.max_distance * 0.6
    assert await sim.is_ship_detected(explorer, normal_target, mid_distance, now) is True
    assert await sim.is_ship_detected(explorer, stealth_target, mid_distance, now) is False
    assert await sim.is_ship_detected(explorer, stealth_target, ship_profile.max_distance * 0.1, now) is True
    assert await sim.is_ship_detected(explorer, normal_target, ship_profile.max_distance + 1.0, now) is False


async def test_exploration_chart_reward_by_type_and_traits() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    sim = DefaultExplorationSimulator(DefaultSimSettings())
    ship = _make_ship(ShipType.SHIP_EXPLORER)

    plain_asteroid = _make_waypoint(
        waypoint_type=WaypointType.ASTEROID,
        traits=[WaypointTraitSymbol.UNCHARTED],
    )
    rare_planet = _make_waypoint(
        waypoint_type=WaypointType.PLANET,
        traits=[
            WaypointTraitSymbol.UNCHARTED,
            WaypointTraitSymbol.TEMPERATE,
            WaypointTraitSymbol.VAST_RUINS,
        ],
    )

    plain_reward = await sim.evaluate_chart_reward(ship, plain_asteroid, now)
    rare_reward = await sim.evaluate_chart_reward(ship, rare_planet, now)

    assert plain_reward >= 500
    assert rare_reward > plain_reward
