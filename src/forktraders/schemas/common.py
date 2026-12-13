"""Common OpenAPI v2.3.0 types and shared models."""

from typing import Annotated, Any

from pydantic import BaseModel, Field

from forktraders.schemas.enums import TradeSymbol

SystemSymbol = Annotated[str, Field(min_length=1)]
WaypointSymbol = Annotated[str, Field(min_length=1)]


class Meta(BaseModel):
    total: int = Field(ge=0)
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=10, ge=1, le=20)


class TradeGood(BaseModel):
    symbol: TradeSymbol
    name: str
    description: str


class ErrorDetail(BaseModel):
    message: str
    code: int
    data: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class Announcement(BaseModel):
    title: str
    body: str


class ServerLink(BaseModel):
    name: str
    url: str
