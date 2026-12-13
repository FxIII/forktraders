"""M1 tests: DefaultSimSettings, catalog, DefaultUniverseGenerator, DefaultOnboardingSimulator, and profile registration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.domain.simulation import (
    ContractSimulator,
    ExplorationSimulator,
    ExtractionSimulator,
    MarketSimulator,
    NavigationSimulator,
    OnboardingSimulator,
    ShipyardSimulator,
    UniverseGenerator,
)
from forktraders.schemas.enums import (
    ContractType,
    FactionSymbol,
    MarketTradeType,
    ShipRole,
    ShipType,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.sim.default.catalog import (
    MODULES,
    MOUNTS,
    RECRUITING_FACTIONS,
    SHIP_TEMPLATES,
    SUPPLY_CHAIN,
    TRADE_GOODS,
)
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.onboarding import DefaultOnboardingSimulator
from forktraders.sim.default.profile import (
    create_default_registry,
    register_default_profile,
)
from forktraders.sim.default.universe import DefaultUniverseGenerator
from forktraders.sim.registry import SimulationContext, SimulationRegistry


def test_default_sim_settings_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ST_SIM_DEFAULT__SECTOR_SYMBOL", "X9")
    monkeypatch.setenv("ST_SIM_DEFAULT__STARTING_CREDITS", "250000")
    monkeypatch.setenv("ST_SIM_DEFAULT__GRANT_INITIAL_CONTRACT", "false")

    settings = DefaultSimSettings()
    assert settings.sector_symbol == "X9"
    assert settings.starting_credits == 250_000
    assert settings.grant_initial_contract is False


def test_catalog_completeness() -> None:
    assert set(SHIP_TEMPLATES.keys()) == set(ShipType)
    assert len(TRADE_GOODS) > 20
    assert len(MODULES) > 0
    assert len(MOUNTS) > 0
    assert TradeSymbol.IRON_ORE in SUPPLY_CHAIN
    assert TradeSymbol.IRON in SUPPLY_CHAIN[TradeSymbol.IRON_ORE]
    assert FactionSymbol.COSMIC in RECRUITING_FACTIONS


async def test_default_universe_generator_coherence_and_determinism() -> None:
    gen = DefaultUniverseGenerator()
    assert isinstance(gen, UniverseGenerator)

    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    uni1 = await gen.generate("reset-2026-12-03", now)
    uni2 = await gen.generate("reset-2026-12-03", now)

    # Deterministic given same reset_id + now
    assert uni1 == uni2

    # Factions: all 19 canonical factions, both recruiting and non-recruiting
    assert {f.symbol for f in uni1.factions} == set(FactionSymbol)
    recruiting = [f for f in uni1.factions if f.isRecruiting]
    non_recruiting = [f for f in uni1.factions if not f.isRecruiting]
    assert len(recruiting) >= 10
    assert len(non_recruiting) >= 1

    wp_by_sym = {wp.symbol: wp for wp in uni1.waypoints}
    sys_by_sym = {s.symbol: s for s in uni1.systems}

    # Every recruiting faction has a valid charted HQ waypoint belonging to that faction
    for faction in recruiting:
        assert faction.headquarters is not None
        assert faction.headquarters in wp_by_sym
        hq_wp = wp_by_sym[faction.headquarters]
        assert hq_wp.chart is not None
        assert hq_wp.faction is not None
        assert hq_wp.faction.symbol == faction.symbol

    # System <-> Waypoint consistency and orbital links
    for sys in uni1.systems:
        sys_wps = [wp for wp in uni1.waypoints if wp.systemSymbol == sys.symbol]
        assert {w.symbol for w in sys.waypoints} == {w.symbol for w in sys_wps}
        assert len(sys.waypoints) == len(sys_wps)

    for wp in uni1.waypoints:
        assert wp.systemSymbol in sys_by_sym
        if wp.orbits is not None:
            parent = wp_by_sym[wp.orbits]
            assert any(o.symbol == wp.symbol for o in parent.orbitals)
        for orb in wp.orbitals:
            child = wp_by_sym[orb.symbol]
            assert child.orbits == wp.symbol

    # Fog-of-war coverage:
    # 1) Charted system with an uncharted waypoint (chart=None, real traits stored)
    charted_systems = [
        s for s in uni1.systems if any(wp_by_sym[w.symbol].chart is not None for w in s.waypoints)
    ]
    uncharted_systems = [
        s for s in uni1.systems if all(wp_by_sym[w.symbol].chart is None for w in s.waypoints)
    ]
    assert len(charted_systems) >= 2
    assert len(uncharted_systems) >= 1

    uncharted_in_charted_sys = [
        wp
        for wp in uni1.waypoints
        if wp.chart is None and wp.systemSymbol in {s.symbol for s in charted_systems}
    ]
    assert len(uncharted_in_charted_sys) >= 1
    for wp in uncharted_in_charted_sys:
        assert len(wp.traits) > 0
        assert all(t.symbol != WaypointTraitSymbol.UNCHARTED for t in wp.traits)

    # Markets match MARKETPLACE trait 1:1
    marketplace_wps = {
        wp.symbol
        for wp in uni1.waypoints
        if any(t.symbol == WaypointTraitSymbol.MARKETPLACE for t in wp.traits)
    }
    market_wps = {m.waypoint_symbol for m in uni1.markets}
    assert market_wps == marketplace_wps

    for m in uni1.markets:
        export_syms = {g.symbol for g in m.exports}
        import_syms = {g.symbol for g in m.imports}
        exchange_syms = {g.symbol for g in m.exchange}
        assert export_syms.isdisjoint(import_syms)
        assert export_syms.isdisjoint(exchange_syms)
        assert import_syms.isdisjoint(exchange_syms)

        listed_syms = {g.symbol for g in m.trade_goods}
        assert listed_syms == export_syms | import_syms | exchange_syms
        for tg in m.trade_goods:
            assert tg.purchasePrice >= tg.sellPrice > 0
            assert tg.tradeVolume >= 1
            if tg.symbol in export_syms:
                assert tg.type == MarketTradeType.EXPORT
            elif tg.symbol in import_syms:
                assert tg.type == MarketTradeType.IMPORT
            else:
                assert tg.type == MarketTradeType.EXCHANGE

    # Shipyards match SHIPYARD trait 1:1
    shipyard_wps = {
        wp.symbol
        for wp in uni1.waypoints
        if any(t.symbol == WaypointTraitSymbol.SHIPYARD for t in wp.traits)
    }
    assert {sy.waypoint_symbol for sy in uni1.shipyards} == shipyard_wps
    for sy in uni1.shipyards:
        assert len(sy.ship_types) == len(sy.ships)
        assert {s.type for s in sy.ships} == set(sy.ship_types)

    # Constructions match isUnderConstruction waypoints
    under_construction_wps = {wp.symbol for wp in uni1.waypoints if wp.isUnderConstruction}
    assert len(under_construction_wps) >= 1
    assert {c.symbol for c in uni1.constructions} == under_construction_wps
    for c in uni1.constructions:
        assert c.isComplete is False
        assert len(c.materials) > 0
        wp = wp_by_sym[c.symbol]
        assert any(t.symbol == WaypointTraitSymbol.UNDER_CONSTRUCTION for t in wp.traits)

    # Jump gate links connect real JUMP_GATE waypoints symmetrically
    assert len(uni1.jump_gate_links) >= 2
    link_set = set(uni1.jump_gate_links)
    for a, b in uni1.jump_gate_links:
        assert a != b
        assert wp_by_sym[a].type == WaypointType.JUMP_GATE
        assert wp_by_sym[b].type == WaypointType.JUMP_GATE
        assert (b, a) in link_set

    # Catalog & metadata fields populated
    assert len(uni1.supply_chain) > 0
    assert len(uni1.ship_templates) == len(ShipType)
    assert len(uni1.trade_goods) > 0
    assert len(uni1.modules) > 0
    assert len(uni1.mounts) > 0
    assert len(uni1.announcements) > 0
    assert len(uni1.links) > 0


async def test_default_onboarding_simulator() -> None:
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    uni = await DefaultUniverseGenerator().generate("reset-onboarding", now)
    cosmic = next(f for f in uni.factions if f.symbol == FactionSymbol.COSMIC)
    cosmic_wps = [wp for wp in uni.waypoints if wp.faction and wp.faction.symbol == FactionSymbol.COSMIC]

    sim = DefaultOnboardingSimulator()
    assert isinstance(sim, OnboardingSimulator)

    plan = await sim.plan_agent_onboarding(
        agent_symbol="BADGER",
        faction=cosmic,
        faction_waypoints=cosmic_wps,
        ship_templates=uni.ship_templates,
        now=now,
    )

    assert plan.starting_credits == 175_000
    assert plan.headquarters_waypoint_symbol == cosmic.headquarters
    assert plan.initial_faction_reputation == 0

    assert len(plan.starting_ships) == 2
    assert plan.starting_ships[0].ship_type == ShipType.SHIP_COMMAND_FRIGATE
    assert plan.starting_ships[0].role == ShipRole.COMMAND
    assert plan.starting_ships[1].ship_type == ShipType.SHIP_PROBE
    assert plan.starting_ships[1].role == ShipRole.SATELLITE

    assert plan.initial_contract is not None
    assert plan.initial_contract.type == ContractType.PROCUREMENT
    assert plan.initial_contract.deadline_to_accept == now + timedelta(hours=24)
    assert plan.initial_contract.terms.deadline == now + timedelta(days=7)
    assert plan.initial_contract.terms.deliver is not None
    assert plan.initial_contract.terms.deliver[0].destinationSymbol == cosmic.headquarters
    assert plan.initial_contract.terms.deliver[0].unitsFulfilled == 0

    # Fallback HQ selection when faction.headquarters is None
    cosmic_no_hq = cosmic.model_copy(update={"headquarters": None})
    plan_fallback = await sim.plan_agent_onboarding(
        agent_symbol="SCOUT",
        faction=cosmic_no_hq,
        faction_waypoints=cosmic_wps,
        ship_templates=uni.ship_templates,
        now=now,
    )
    assert plan_fallback.headquarters_waypoint_symbol in {wp.symbol for wp in cosmic_wps}

    # Contract disabled via settings
    sim_no_contract = DefaultOnboardingSimulator(
        DefaultSimSettings(grant_initial_contract=False, starting_credits=50_000)
    )
    plan_no_contract = await sim_no_contract.plan_agent_onboarding(
        agent_symbol="SOLO",
        faction=cosmic,
        faction_waypoints=cosmic_wps,
        ship_templates=uni.ship_templates,
        now=now,
    )
    assert plan_no_contract.starting_credits == 50_000
    assert plan_no_contract.initial_contract is None

    # Error when neither HQ nor waypoints exist
    with pytest.raises(ValueError, match="headquarters"):
        await sim.plan_agent_onboarding(
            agent_symbol="LOST",
            faction=cosmic_no_hq,
            faction_waypoints=[],
            ship_templates=uni.ship_templates,
            now=now,
        )


async def test_default_profile_registration_and_bundle(surreal_db: AsyncSurreal) -> None:
    registry = SimulationRegistry()
    register_default_profile(registry)

    ctx = SimulationContext(db=surreal_db)
    bundle = registry.build(AppSettings(sim_profile="default"), ctx)

    assert isinstance(bundle.universe, UniverseGenerator)
    assert isinstance(bundle.onboarding, OnboardingSimulator)
    assert isinstance(bundle.navigation, NavigationSimulator)
    assert isinstance(bundle.exploration, ExplorationSimulator)
    assert isinstance(bundle.extraction, ExtractionSimulator)
    assert isinstance(bundle.market, MarketSimulator)
    assert isinstance(bundle.shipyard, ShipyardSimulator)
    assert isinstance(bundle.contracts, ContractSimulator)

    # Also test create_default_registry and dotted-path override
    registry2 = create_default_registry()
    bundle2 = registry2.build(
        AppSettings(
            sim_profile="default",
            sim_universe="forktraders.sim.default.profile:make_default_universe",
            sim_onboarding="forktraders.sim.default.profile:make_default_onboarding",
        ),
        ctx,
    )
    assert isinstance(bundle2.universe, DefaultUniverseGenerator)
    assert isinstance(bundle2.onboarding, DefaultOnboardingSimulator)
