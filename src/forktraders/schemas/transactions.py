"""Transaction schemas for SpaceTraders API v2.3.0."""

from datetime import datetime

from pydantic import BaseModel, Field

from forktraders.schemas.common import WaypointSymbol
from forktraders.schemas.enums import MarketTransactionType


class MarketTransaction(BaseModel):
    waypointSymbol: WaypointSymbol
    shipSymbol: str
    tradeSymbol: str
    type: MarketTransactionType
    units: int = Field(ge=0)
    pricePerUnit: int = Field(ge=0)
    totalPrice: int = Field(ge=0)
    timestamp: datetime


class ShipyardTransaction(BaseModel):
    waypointSymbol: WaypointSymbol
    shipSymbol: str  # deprecated: true, required in OpenAPI v2.3.0 (holds shipType)
    shipType: str
    price: int = Field(ge=0)
    agentSymbol: str
    timestamp: datetime


class ChartTransaction(BaseModel):
    waypointSymbol: WaypointSymbol
    shipSymbol: str
    totalPrice: int = Field(ge=0)
    timestamp: datetime


class RepairTransaction(BaseModel):
    waypointSymbol: WaypointSymbol
    shipSymbol: str
    totalPrice: int = Field(ge=0)
    timestamp: datetime


class ScrapTransaction(BaseModel):
    waypointSymbol: WaypointSymbol
    shipSymbol: str
    totalPrice: int = Field(ge=0)
    timestamp: datetime


class ShipModificationTransaction(BaseModel):
    waypointSymbol: str
    shipSymbol: str
    tradeSymbol: str
    totalPrice: int = Field(ge=0)
    timestamp: datetime
