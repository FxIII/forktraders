"""Agent and contract schemas for SpaceTraders API v2.3.0."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from forktraders.schemas.enums import ContractType


class Agent(BaseModel):
    accountId: str = Field(min_length=1)
    symbol: str = Field(min_length=3, max_length=14)
    headquarters: str = Field(min_length=1)
    credits: int
    startingFaction: str = Field(min_length=1)
    shipCount: int


class PublicAgent(BaseModel):
    symbol: str = Field(min_length=3, max_length=14)
    headquarters: str = Field(min_length=1)
    credits: int
    startingFaction: str = Field(min_length=1)
    shipCount: int


class AgentEvent(BaseModel):
    id: str
    type: str
    message: str
    data: Any = None
    createdAt: datetime


class ContractPayment(BaseModel):
    onAccepted: int
    onFulfilled: int


class ContractDeliverGood(BaseModel):
    tradeSymbol: str = Field(min_length=1)
    destinationSymbol: str = Field(min_length=1)
    unitsRequired: int
    unitsFulfilled: int


class ContractTerms(BaseModel):
    deadline: datetime
    payment: ContractPayment
    deliver: list[ContractDeliverGood] | None = None


class Contract(BaseModel):
    id: str = Field(min_length=1)
    factionSymbol: str = Field(min_length=1)
    type: ContractType
    terms: ContractTerms
    accepted: bool = False
    fulfilled: bool = False
    expiration: datetime
    deadlineToAccept: datetime | None = None
