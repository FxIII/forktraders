"""Account endpoints: `POST /v2/register` and `GET /v2/my/account`."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from forktraders.api.dependencies import (
    require_account_token,
    require_agent_or_account_token,
)
from forktraders.schemas.agent import Agent, Contract
from forktraders.schemas.envelopes import ApiDataResponse
from forktraders.schemas.enums import FactionSymbol
from forktraders.schemas.fleet import Ship
from forktraders.schemas.world import Faction
from forktraders.services.agent_service import AgentService
from forktraders.services.auth_service import AccountClaims, AgentClaims, AuthService

router = APIRouter(tags=["Accounts"])


class RegisterRequest(BaseModel):
    symbol: str = Field(min_length=3, max_length=14, pattern=r"^[a-zA-Z0-9-_]+$")
    faction: FactionSymbol


class RegisterData(BaseModel):
    token: str
    agent: Agent
    faction: Faction
    contract: Contract
    ships: list[Ship]


class AccountInfo(BaseModel):
    id: str
    email: str | None = None
    token: str | None = None
    createdAt: datetime

    @model_serializer(mode="wrap")
    def _serialize_account(self, nxt: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = nxt(self)
        if data.get("token") is None:
            data.pop("token", None)
        return data


class AccountData(BaseModel):
    account: AccountInfo


def get_agent_service(request: Request) -> AgentService:
    svc = getattr(request.app.state, "agent_service", None)
    if isinstance(svc, AgentService):
        return svc
    auth_service = getattr(request.app.state, "auth_service", None)
    if not isinstance(auth_service, AuthService):
        auth_service = AuthService(request.app.state.settings, request.app.state.db)
        request.app.state.auth_service = auth_service
    onboarding = request.app.state.sim_bundle.onboarding
    svc = AgentService(request.app.state.db, auth_service, onboarding)
    request.app.state.agent_service = svc
    return svc


@router.post(
    "/register",
    operation_id="register",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiDataResponse[RegisterData],
    response_model_exclude_none=True,
)
async def register_agent(
    body: RegisterRequest,
    claims: Annotated[AccountClaims, Depends(require_account_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> ApiDataResponse[RegisterData]:
    """Register a new agent under the authenticated account."""
    result = await service.register_agent(
        account_id=claims.account_id,
        symbol=body.symbol,
        faction_symbol=body.faction,
    )
    return ApiDataResponse(data=RegisterData.model_validate(result))


@router.get(
    "/my/account",
    operation_id="get-my-account",
    response_model=ApiDataResponse[AccountData],
    response_model_exclude_none=False,
)
async def get_my_account(
    claims: Annotated[AgentClaims | AccountClaims, Depends(require_agent_or_account_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> ApiDataResponse[AccountData]:
    """Fetch the authenticated agent's (or account's) persistent account record."""
    data = await service.get_my_account(claims.account_id)
    account_obj = data["account"]
    return ApiDataResponse(
        data=AccountData(
            account=AccountInfo(
                id=account_obj["id"],
                email=account_obj["email"],
                createdAt=account_obj["createdAt"],
            )
        )
    )
