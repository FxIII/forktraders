"""Pure domain simulation protocols and immutable I/O value objects."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from forktraders.schemas.agent import Agent, Contract, ContractTerms
from forktraders.schemas.common import Announcement, ServerLink
from forktraders.schemas.enums import (
    ActivityLevel,
    ContractType,
    ShipNavFlightMode,
    ShipRole,
    ShipType,
    SupplyLevel,
    SurveySize,
    TradeSymbol,
    WaypointModifierSymbol,
)
from forktraders.schemas.fleet import (
    Ship,
    ShipCargo,
    ShipComponentCondition,
    ShipComponentIntegrity,
    ShipConditionEvent,
    ShipModule,
    ShipMount,
    Survey,
)
from forktraders.schemas.transactions import MarketTransaction, ShipyardTransaction
from forktraders.schemas.world import (
    Construction,
    Faction,
    Market,
    MarketTradeGood,
    Shipyard,
    ShipyardShip,
    System,
    TradeGood,
    Waypoint,
    WaypointModifier,
)


class ScanScope(StrEnum):
    SYSTEM = "SYSTEM"
    WAYPOINT = "WAYPOINT"
    SHIP = "SHIP"


class MarketTradeKind(StrEnum):
    PURCHASE = "PURCHASE"
    SELL = "SELL"


class RefineTarget(StrEnum):
    IRON = "IRON"
    COPPER = "COPPER"
    SILVER = "SILVER"
    GOLD = "GOLD"
    ALUMINUM = "ALUMINUM"
    PLATINUM = "PLATINUM"
    URANITE = "URANITE"
    MERITIUM = "MERITIUM"
    FUEL = "FUEL"


@dataclass(frozen=True, slots=True)
class ComponentHealth:
    condition: ShipComponentCondition
    integrity: ShipComponentIntegrity


@dataclass(frozen=True, slots=True)
class ComponentWear:
    frame_condition_delta: float = 0.0
    frame_integrity_delta: float = 0.0
    reactor_condition_delta: float = 0.0
    reactor_integrity_delta: float = 0.0
    engine_condition_delta: float = 0.0
    engine_integrity_delta: float = 0.0


@dataclass(frozen=True, slots=True)
class TradeAmount:
    trade_symbol: TradeSymbol
    units: int


@dataclass(frozen=True, slots=True)
class TransitEndpoint:
    waypoint: Waypoint
    system: System


@dataclass(frozen=True, slots=True)
class TransitPlan:
    duration_seconds: int
    fuel_consumed: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class TransitAdjustment:
    remaining_seconds: int
    additional_fuel_consumed: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class JumpPlan:
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class ScanProfile:
    max_distance: int
    cooldown_seconds: int


@dataclass(frozen=True, slots=True)
class SurveyDraft:
    deposits: tuple[TradeSymbol, ...]
    expiration: datetime
    size: SurveySize
    max_extractions: int


@dataclass(frozen=True, slots=True)
class SurveyOutcome:
    surveys: tuple[SurveyDraft, ...]
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractionOutcome:
    yield_good: TradeGood
    units: int
    cooldown_seconds: int
    added_modifiers: tuple[WaypointModifier, ...] = ()
    removed_modifiers: tuple[WaypointModifierSymbol, ...] = ()
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class SiphonOutcome:
    yield_good: TradeGood
    units: int
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class RefinePlan:
    consumed: tuple[TradeAmount, ...]
    produced: tuple[TradeAmount, ...]
    cooldown_seconds: int
    wear: ComponentWear = field(default_factory=ComponentWear)
    events: tuple[ShipConditionEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class TradeQuote:
    price_per_unit: int
    total_price: int
    updated_good: MarketTradeGood


@dataclass(frozen=True, slots=True)
class ShipPurchaseQuote:
    purchase_price: int
    updated_supply: SupplyLevel
    updated_activity: ActivityLevel | None


@dataclass(frozen=True, slots=True)
class RepairQuote:
    total_price: int
    frame: ComponentHealth
    reactor: ComponentHealth
    engine: ComponentHealth


@dataclass(frozen=True, slots=True)
class ScrapQuote:
    total_price: int


@dataclass(frozen=True, slots=True)
class ContractDraft:
    type: ContractType
    terms: ContractTerms
    deadline_to_accept: datetime


@dataclass(frozen=True, slots=True)
class StartingShipSpec:
    ship_type: ShipType
    role: ShipRole
    template: ShipyardShip


@dataclass(frozen=True, slots=True)
class OnboardingPlan:
    starting_credits: int
    headquarters_waypoint_symbol: str
    starting_ships: tuple[StartingShipSpec, ...]
    initial_contract: ContractDraft | None
    initial_faction_reputation: int = 0


@dataclass(frozen=True, slots=True)
class MarketSeed:
    waypoint_symbol: str
    exports: tuple[TradeGood, ...]
    imports: tuple[TradeGood, ...]
    exchange: tuple[TradeGood, ...]
    trade_goods: tuple[MarketTradeGood, ...]


@dataclass(frozen=True, slots=True)
class ShipyardSeed:
    waypoint_symbol: str
    ship_types: tuple[ShipType, ...]
    ships: tuple[ShipyardShip, ...]
    modifications_fee: int


@dataclass(frozen=True, slots=True)
class GeneratedUniverse:
    factions: tuple[Faction, ...]
    systems: tuple[System, ...]
    waypoints: tuple[Waypoint, ...]
    jump_gate_links: tuple[tuple[str, str], ...]
    constructions: tuple[Construction, ...]
    markets: tuple[MarketSeed, ...]
    shipyards: tuple[ShipyardSeed, ...]
    supply_chain: Mapping[TradeSymbol, tuple[TradeSymbol, ...]]
    ship_templates: Mapping[ShipType, ShipyardShip]
    trade_goods: tuple[TradeGood, ...] = ()
    modules: Mapping[str, ShipModule] = field(default_factory=dict)
    mounts: Mapping[str, ShipMount] = field(default_factory=dict)
    announcements: tuple[Announcement, ...] = ()
    links: tuple[ServerLink, ...] = ()


@runtime_checkable
class UniverseGenerator(Protocol):
    async def generate(self, reset_id: str, now: datetime) -> GeneratedUniverse: ...


@runtime_checkable
class OnboardingSimulator(Protocol):
    async def plan_agent_onboarding(
        self,
        agent_symbol: str,
        faction: Faction,
        faction_waypoints: Sequence[Waypoint],
        ship_templates: Mapping[ShipType, ShipyardShip],
        now: datetime,
    ) -> OnboardingPlan: ...


@runtime_checkable
class NavigationSimulator(Protocol):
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
        self,
        ship: Ship,
        origin_system: System,
        destination_system: System,
        now: datetime,
    ) -> JumpPlan: ...


@runtime_checkable
class ExplorationSimulator(Protocol):
    async def get_scan_profile(
        self,
        ship: Ship,
        scope: ScanScope,
        now: datetime,
    ) -> ScanProfile: ...

    async def is_ship_detected(
        self,
        scanner: Ship,
        target: Ship,
        distance: float,
        now: datetime,
    ) -> bool: ...

    async def evaluate_chart_reward(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
    ) -> int: ...


@runtime_checkable
class ExtractionSimulator(Protocol):
    async def create_surveys(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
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
        self,
        ship: Ship,
        waypoint: Waypoint,
        available_cargo_space: int,
        now: datetime,
    ) -> SiphonOutcome: ...

    async def plan_refinement(
        self,
        ship: Ship,
        produce: RefineTarget,
        cargo: ShipCargo,
        now: datetime,
    ) -> RefinePlan: ...


@runtime_checkable
class MarketSimulator(Protocol):
    async def quote_trade(
        self,
        waypoint: Waypoint,
        good: MarketTradeGood,
        trade_type: MarketTradeKind,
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


@runtime_checkable
class ShipyardSimulator(Protocol):
    async def quote_ship_purchase(
        self,
        waypoint: Waypoint,
        ship_listing: ShipyardShip,
        now: datetime,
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


@runtime_checkable
class ContractSimulator(Protocol):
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
        self,
        agent: Agent,
        contract: Contract,
        current_reputation: int,
        now: datetime,
    ) -> int: ...
