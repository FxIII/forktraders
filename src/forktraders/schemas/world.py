"""World, system, waypoint, faction, market, and shipyard schemas."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from forktraders.schemas.common import SystemSymbol, TradeGood, WaypointSymbol
from forktraders.schemas.enums import (
    ActivityLevel,
    FactionSymbol,
    FactionTraitSymbol,
    MarketTradeType,
    ShipType,
    SupplyLevel,
    SystemType,
    TradeSymbol,
    WaypointModifierSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.transactions import MarketTransaction, ShipyardTransaction

if TYPE_CHECKING:
    from forktraders.schemas.fleet import (
        ShipEngine,
        ShipFrame,
        ShipModule,
        ShipMount,
        ShipReactor,
    )


class Chart(BaseModel):
    waypointSymbol: WaypointSymbol
    submittedBy: str
    submittedOn: datetime


class WaypointOrbital(BaseModel):
    symbol: str = Field(min_length=1)


class WaypointFaction(BaseModel):
    symbol: FactionSymbol


class WaypointTrait(BaseModel):
    symbol: WaypointTraitSymbol
    name: str
    description: str


class WaypointModifier(BaseModel):
    symbol: WaypointModifierSymbol
    name: str
    description: str


class Waypoint(BaseModel):
    symbol: WaypointSymbol
    type: WaypointType
    systemSymbol: SystemSymbol
    x: int
    y: int
    orbitals: list[WaypointOrbital]
    orbits: str | None = None
    faction: WaypointFaction | None = None
    traits: list[WaypointTrait]
    modifiers: list[WaypointModifier] | None = None
    chart: Chart | None = None
    isUnderConstruction: bool


class SystemWaypoint(BaseModel):
    symbol: WaypointSymbol
    type: WaypointType
    x: int
    y: int
    orbitals: list[WaypointOrbital]
    orbits: str | None = None


class SystemFaction(BaseModel):
    symbol: FactionSymbol


class System(BaseModel):
    symbol: str = Field(min_length=1)
    sectorSymbol: str = Field(min_length=1)
    constellation: str | None = None
    name: str | None = None
    type: SystemType
    x: int
    y: int
    waypoints: list[SystemWaypoint]
    factions: list[SystemFaction]


class FactionTrait(BaseModel):
    symbol: FactionTraitSymbol
    name: str
    description: str


class Faction(BaseModel):
    symbol: FactionSymbol
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    headquarters: str | None = None
    traits: list[FactionTrait]
    isRecruiting: bool


class ConstructionMaterial(BaseModel):
    tradeSymbol: TradeSymbol
    required: int
    fulfilled: int


class Construction(BaseModel):
    symbol: str
    materials: list[ConstructionMaterial]
    isComplete: bool


class JumpGate(BaseModel):
    symbol: WaypointSymbol
    connections: list[str]


class MarketTradeGood(BaseModel):
    symbol: TradeSymbol
    type: MarketTradeType
    tradeVolume: int = Field(ge=1)
    supply: SupplyLevel
    activity: ActivityLevel | None = None
    purchasePrice: int = Field(ge=0)
    sellPrice: int = Field(ge=0)


class Market(BaseModel):
    symbol: str
    exports: list[TradeGood]
    imports: list[TradeGood]
    exchange: list[TradeGood]
    transactions: list[MarketTransaction] | None = None
    tradeGoods: list[MarketTradeGood] | None = None


class ShipyardShipType(BaseModel):
    type: ShipType


class ShipyardShipCrew(BaseModel):
    required: int
    capacity: int


class ShipyardShip(BaseModel):
    type: ShipType
    name: str
    description: str
    activity: ActivityLevel | None = None
    supply: SupplyLevel
    purchasePrice: int
    frame: ShipFrame
    reactor: ShipReactor
    engine: ShipEngine
    modules: list[ShipModule]
    mounts: list[ShipMount]
    crew: ShipyardShipCrew


class Shipyard(BaseModel):
    symbol: str = Field(min_length=1)
    shipTypes: list[ShipyardShipType]
    transactions: list[ShipyardTransaction] | None = None
    ships: list[ShipyardShip] | None = None
    modificationsFee: int
