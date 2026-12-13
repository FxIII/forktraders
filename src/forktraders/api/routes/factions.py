"""Faction endpoints: public `GET /v2/factions*` and authenticated `GET /v2/my/factions`."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from forktraders.api.dependencies import optional_agent_token, require_agent_token
from forktraders.api.pagination import PaginationDep, build_paginated_response
from forktraders.api.routes.accounts import get_agent_service
from forktraders.schemas.envelopes import ApiDataResponse, PaginatedResponse
from forktraders.schemas.world import Faction
from forktraders.services.agent_service import AgentService
from forktraders.services.auth_service import AgentClaims

router = APIRouter(tags=["Factions"])


class MyFactionReputation(BaseModel):
    symbol: str
    reputation: int


@router.get(
    "/factions",
    operation_id="get-factions",
    response_model=PaginatedResponse[Faction],
    response_model_exclude_none=True,
)
async def list_factions(
    pagination: PaginationDep,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> PaginatedResponse[Faction]:
    """Return a paginated list of all factions in the universe."""
    items, total = await service.list_factions(
        page=pagination.page,
        limit=pagination.limit,
    )
    return build_paginated_response(items, total=total, params=pagination)


@router.get(
    "/factions/{factionSymbol}",
    operation_id="get-faction",
    response_model=ApiDataResponse[Faction],
    response_model_exclude_none=True,
)
async def get_faction(
    factionSymbol: str,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> ApiDataResponse[Faction]:
    """Return details of a single faction (public/optional auth per OpenAPI quirk resolution)."""
    faction = await service.get_faction(factionSymbol)
    return ApiDataResponse(data=faction)


@router.get(
    "/my/factions",
    operation_id="get-my-factions",
    response_model=PaginatedResponse[MyFactionReputation],
    response_model_exclude_none=True,
)
async def list_my_factions(
    pagination: PaginationDep,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> PaginatedResponse[MyFactionReputation]:
    """Return factions with which the authenticated agent has reputation (`AgentToken` required)."""
    raw_items, total = await service.list_my_factions(
        agent_symbol=claims.agent_symbol,
        page=pagination.page,
        limit=pagination.limit,
    )
    items = [MyFactionReputation.model_validate(item) for item in raw_items]
    return build_paginated_response(items, total=total, params=pagination)
