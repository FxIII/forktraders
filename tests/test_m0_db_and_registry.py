"""M0 tests: SurrealDB mem:// smoke test and SimulationRegistry verification."""

from collections.abc import Mapping, Sequence
from datetime import datetime

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.client import record_id
from forktraders.domain.simulation import (
    ContractDraft,
    ExtractionOutcome,
    GeneratedUniverse,
    JumpPlan,
    OnboardingPlan,
    RefinePlan,
    RefineTarget,
    RepairQuote,
    ScanProfile,
    ScanScope,
    ScrapQuote,
    ShipPurchaseQuote,
    SiphonOutcome,
    SurveyOutcome,
    TradeQuote,
    TransitAdjustment,
    TransitEndpoint,
    TransitPlan,
)
from forktraders.schemas import (
    Agent,
    Construction,
    Contract,
    Faction,
    Market,
    MarketTradeGood,
    Ship,
    ShipCargo,
    ShipNavFlightMode,
    ShipType,
    Shipyard,
    ShipyardShip,
    ShipyardTransaction,
    Survey,
    System,
    Waypoint,
)
from forktraders.schemas.transactions import MarketTransaction
from forktraders.sim.registry import SimulationContext, SimulationProfile, SimulationRegistry


class _StubUniverse:
    async def generate(self, reset_id: str, now: datetime) -> GeneratedUniverse: ...


class _StubOnboarding:
    async def plan_agent_onboarding(
        self,
        agent_symbol: str,
        faction: Faction,
        faction_waypoints: Sequence[Waypoint],
        ship_templates: Mapping[ShipType, ShipyardShip],
        now: datetime,
    ) -> OnboardingPlan: ...


class _StubNav:
    async def plan_navigate(
        self,
        ship: Ship,
        origin: Waypoint,
        destination: Waypoint,
        flight_mode: ShipNavFlightMode,
        now: datetime,
    ) -> TransitPlan: ...

    async def plan_warp(
        self,
        ship: Ship,
        origin: TransitEndpoint,
        destination: TransitEndpoint,
        flight_mode: ShipNavFlightMode,
        now: datetime,
    ) -> TransitPlan: ...

    async def recalculate_transit(
        self,
        ship: Ship,
        origin: TransitEndpoint,
        destination: TransitEndpoint,
        new_flight_mode: ShipNavFlightMode,
        elapsed_seconds: float,
        now: datetime,
    ) -> TransitAdjustment: ...

    async def plan_jump(
        self, ship: Ship, origin_system: System, destination_system: System, now: datetime
    ) -> JumpPlan: ...


class _StubExploration:
    async def get_scan_profile(
        self, ship: Ship, scope: ScanScope, now: datetime
    ) -> ScanProfile: ...

    async def is_ship_detected(
        self, scanner: Ship, target: Ship, distance: float, now: datetime
    ) -> bool: ...

    async def evaluate_chart_reward(
        self, ship: Ship, waypoint: Waypoint, now: datetime
    ) -> int: ...


class _StubExtraction:
    async def create_surveys(
        self, ship: Ship, waypoint: Waypoint, now: datetime
    ) -> SurveyOutcome: ...

    async def extract(
        self,
        ship: Ship,
        waypoint: Waypoint,
        survey: Survey | None,
        available_cargo_space: int,
        now: datetime,
    ) -> ExtractionOutcome: ...

    async def siphon(
        self, ship: Ship, waypoint: Waypoint, available_cargo_space: int, now: datetime
    ) -> SiphonOutcome: ...

    async def plan_refinement(
        self, ship: Ship, produce: RefineTarget, cargo: ShipCargo, now: datetime
    ) -> RefinePlan: ...


class _StubMarket:
    async def quote_trade(
        self,
        waypoint: Waypoint,
        good: MarketTradeGood,
        trade_type: object,
        units: int,
        now: datetime,
    ) -> TradeQuote: ...

    async def evolve_market(
        self,
        waypoint: Waypoint,
        current_goods: Sequence[MarketTradeGood],
        recent_transactions: Sequence[MarketTransaction],
        construction: Construction | None,
        last_updated_at: datetime,
        now: datetime,
    ) -> list[MarketTradeGood]: ...


class _StubMarketAlt(_StubMarket):
    pass


class _StubShipyard:
    async def quote_ship_purchase(
        self, waypoint: Waypoint, ship_listing: ShipyardShip, now: datetime
    ) -> ShipPurchaseQuote: ...

    async def quote_repair(
        self,
        ship: Ship,
        waypoint: Waypoint,
        shipyard: Shipyard,
        local_market: Market | None,
        now: datetime,
    ) -> RepairQuote: ...

    async def quote_scrap(
        self,
        ship: Ship,
        waypoint: Waypoint,
        shipyard: Shipyard,
        local_market: Market | None,
        now: datetime,
    ) -> ScrapQuote: ...

    async def evolve_shipyard(
        self,
        waypoint: Waypoint,
        current_ships: Sequence[ShipyardShip],
        recent_transactions: Sequence[ShipyardTransaction],
        last_updated_at: datetime,
        now: datetime,
    ) -> list[ShipyardShip]: ...


class _StubContracts:
    async def negotiate_contract(
        self,
        agent: Agent,
        faction: Faction,
        faction_reputation: int,
        ship: Ship,
        system_waypoints: Sequence[Waypoint],
        now: datetime,
    ) -> ContractDraft: ...

    async def evaluate_fulfillment_reputation(
        self, agent: Agent, contract: Contract, current_reputation: int, now: datetime
    ) -> int: ...


async def test_surreal_mem_schema_record_id_and_graph(surreal_db: AsyncSurreal) -> None:
    wp_a = record_id("waypoint", "X1-DF55-A1")
    wp_b = record_id("waypoint", "X1-AB12-B2")
    await surreal_db.query(
        """
        CREATE $a SET symbol = 'X1-DF55-A1', system_symbol = 'X1-DF55', type = 'JUMP_GATE';
        CREATE $b SET symbol = 'X1-AB12-B2', system_symbol = 'X1-AB12', type = 'JUMP_GATE';
        RELATE $a->jump_connected->$b SET distance = 120;
        """,
        {"a": wp_a, "b": wp_b},
    )
    res = await surreal_db.query(
        "SELECT ->jump_connected->waypoint.symbol AS targets FROM $a;",
        {"a": wp_a},
    )
    assert res[0][0]["targets"] == ["X1-AB12-B2"]


async def test_simulation_registry_build_and_override(surreal_db: AsyncSurreal) -> None:
    registry = SimulationRegistry()
    stub_profile = SimulationProfile(
        universe=lambda _ctx: _StubUniverse(),
        onboarding=lambda _ctx: _StubOnboarding(),
        navigation=lambda _ctx: _StubNav(),
        exploration=lambda _ctx: _StubExploration(),
        extraction=lambda _ctx: _StubExtraction(),
        market=lambda _ctx: _StubMarket(),
        shipyard=lambda _ctx: _StubShipyard(),
        contracts=lambda _ctx: _StubContracts(),
    )
    alt_profile = SimulationProfile(
        universe=stub_profile.universe,
        onboarding=stub_profile.onboarding,
        navigation=stub_profile.navigation,
        exploration=stub_profile.exploration,
        extraction=stub_profile.extraction,
        market=lambda _ctx: _StubMarketAlt(),
        shipyard=stub_profile.shipyard,
        contracts=stub_profile.contracts,
    )
    registry.register_profile("stub", stub_profile)
    registry.register_profile("alt", alt_profile)

    ctx = SimulationContext(db=surreal_db)
    bundle = registry.build(AppSettings(sim_profile="stub", sim_market="alt"), ctx)
    assert isinstance(bundle.market, _StubMarketAlt)

    bad_profile = SimulationProfile(
        universe=lambda _ctx: object(),
        onboarding=stub_profile.onboarding,
        navigation=stub_profile.navigation,
        exploration=stub_profile.exploration,
        extraction=stub_profile.extraction,
        market=stub_profile.market,
        shipyard=stub_profile.shipyard,
        contracts=stub_profile.contracts,
    )
    registry.register_profile("bad", bad_profile)
    with pytest.raises(TypeError, match="UniverseGenerator"):
        registry.build(AppSettings(sim_profile="bad"), ctx)
