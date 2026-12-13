"""Fleet, ship, navigation, cargo, extraction, survey, and scan schemas."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from forktraders.schemas.common import SystemSymbol, TradeGood, WaypointSymbol
from forktraders.schemas.enums import (
    ShipConditionComponent,
    ShipConditionEventSymbol,
    ShipCrewRotation,
    ShipEngineSymbol,
    ShipFrameSymbol,
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipReactorSymbol,
    ShipRole,
    SurveySize,
    SystemType,
    TradeSymbol,
    WaypointType,
)
from forktraders.schemas.world import Chart, WaypointFaction, WaypointOrbital, WaypointTrait

ShipComponentCondition = Annotated[float, Field(ge=0.0, le=1.0)]
ShipComponentIntegrity = Annotated[float, Field(ge=0.0, le=1.0)]
ShipComponentQuality = float


class ShipRequirements(BaseModel):
    power: int | None = None
    crew: int | None = None
    slots: int | None = None


class ShipRegistration(BaseModel):
    name: str = Field(min_length=1)
    factionSymbol: str = Field(min_length=1)
    role: ShipRole


class ShipNavRouteWaypoint(BaseModel):
    symbol: str = Field(min_length=1)
    type: WaypointType
    systemSymbol: SystemSymbol
    x: int
    y: int


class ShipNavRoute(BaseModel):
    destination: ShipNavRouteWaypoint
    origin: ShipNavRouteWaypoint
    departureTime: datetime
    arrival: datetime


class ShipNav(BaseModel):
    systemSymbol: SystemSymbol
    waypointSymbol: WaypointSymbol
    route: ShipNavRoute
    status: ShipNavStatus
    flightMode: ShipNavFlightMode = ShipNavFlightMode.CRUISE


class ShipCrew(BaseModel):
    current: int
    required: int
    capacity: int
    rotation: ShipCrewRotation = ShipCrewRotation.STRICT
    morale: int = Field(ge=0, le=100)
    wages: int = Field(ge=0)


class ShipFrame(BaseModel):
    symbol: ShipFrameSymbol
    name: str
    condition: ShipComponentCondition
    integrity: ShipComponentIntegrity
    description: str
    moduleSlots: int = Field(ge=0)
    mountingPoints: int = Field(ge=0)
    fuelCapacity: int = Field(ge=0)
    requirements: ShipRequirements
    quality: ShipComponentQuality


class ShipReactor(BaseModel):
    symbol: ShipReactorSymbol
    name: str
    condition: ShipComponentCondition
    integrity: ShipComponentIntegrity
    description: str
    powerOutput: int = Field(ge=1)
    requirements: ShipRequirements
    quality: ShipComponentQuality


class ShipEngine(BaseModel):
    symbol: ShipEngineSymbol
    name: str
    condition: ShipComponentCondition
    integrity: ShipComponentIntegrity
    description: str
    speed: int = Field(ge=1)
    requirements: ShipRequirements
    quality: ShipComponentQuality


class ShipModule(BaseModel):
    symbol: ShipModuleSymbol
    name: str
    description: str
    capacity: int | None = Field(default=None, ge=0)
    range: int | None = Field(default=None, ge=0)
    requirements: ShipRequirements


class ShipMount(BaseModel):
    symbol: ShipMountSymbol
    name: str
    description: str
    strength: int | None = Field(default=None, ge=0)
    deposits: list[str] | None = None
    requirements: ShipRequirements


class ShipCargoItem(BaseModel):
    symbol: TradeSymbol
    name: str
    description: str
    units: int = Field(ge=1)


class ShipCargo(BaseModel):
    capacity: int = Field(ge=0)
    units: int = Field(ge=0)
    inventory: list[ShipCargoItem]


class ShipFuelConsumed(BaseModel):
    amount: int = Field(ge=0)
    timestamp: datetime


class ShipFuel(BaseModel):
    current: int = Field(ge=0)
    capacity: int = Field(ge=0)
    consumed: ShipFuelConsumed | None = None


class Cooldown(BaseModel):
    shipSymbol: str = Field(min_length=1)
    totalSeconds: int = Field(ge=0)
    remainingSeconds: int = Field(ge=0)
    expiration: datetime | None = None


class Ship(BaseModel):
    symbol: str
    registration: ShipRegistration
    nav: ShipNav
    crew: ShipCrew
    frame: ShipFrame
    reactor: ShipReactor
    engine: ShipEngine
    modules: list[ShipModule]
    mounts: list[ShipMount]
    cargo: ShipCargo
    fuel: ShipFuel
    cooldown: Cooldown


class ShipConditionEvent(BaseModel):
    symbol: ShipConditionEventSymbol
    component: ShipConditionComponent
    name: str
    description: str


class SurveyDeposit(BaseModel):
    symbol: TradeSymbol


class Survey(BaseModel):
    signature: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    deposits: list[SurveyDeposit]
    expiration: datetime
    size: SurveySize


class ExtractionYield(BaseModel):
    symbol: TradeSymbol
    units: int


class Extraction(BaseModel):
    shipSymbol: str = Field(min_length=1)
    yield_: ExtractionYield = Field(alias="yield")

    model_config = {"populate_by_name": True}


class SiphonYield(BaseModel):
    symbol: TradeSymbol
    units: int


class Siphon(BaseModel):
    shipSymbol: str = Field(min_length=1)
    yield_: SiphonYield = Field(alias="yield")

    model_config = {"populate_by_name": True}


class ScannedShipComponentSymbol(BaseModel):
    symbol: str


class ScannedShip(BaseModel):
    symbol: str
    registration: ShipRegistration
    nav: ShipNav
    frame: ScannedShipComponentSymbol | None = None
    reactor: ScannedShipComponentSymbol | None = None
    engine: ScannedShipComponentSymbol
    mounts: list[ScannedShipComponentSymbol] | None = None


class ScannedSystem(BaseModel):
    symbol: str = Field(min_length=1)
    sectorSymbol: str = Field(min_length=1)
    type: SystemType
    x: int
    y: int
    distance: int


class ScannedWaypoint(BaseModel):
    symbol: WaypointSymbol
    type: WaypointType
    systemSymbol: SystemSymbol
    x: int
    y: int
    orbitals: list[WaypointOrbital]
    faction: WaypointFaction | None = None
    traits: list[WaypointTrait]
    chart: Chart | None = None
