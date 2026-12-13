"""Agent endpoints: `GET /v2/agents*` and `GET /v2/my/agent*`."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from forktraders.api.dependencies import optional_agent_token, require_agent_token
from forktraders.api.pagination import PaginationDep, build_paginated_response
from forktraders.api.routes.accounts import get_agent_service
from forktraders.schemas.agent import Agent, AgentEvent, PublicAgent
from forktraders.schemas.envelopes import ApiDataResponse, PaginatedResponse
from forktraders.services.agent_service import AgentService
from forktraders.services.auth_service import AgentClaims

router = APIRouter(tags=["Agents"])


@router.get(
    "/agents",
    operation_id="get-agents",
    response_model=PaginatedResponse[PublicAgent],
    response_model_exclude_none=True,
)
async def list_agents(
    pagination: PaginationDep,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> PaginatedResponse[PublicAgent]:
    """List public details for all registered agents."""
    items, total = await service.list_public_agents(
        page=pagination.page,
        limit=pagination.limit,
    )
    return build_paginated_response(items, total=total, params=pagination)


@router.get(
    "/agents/{agentSymbol}",
    operation_id="get-agent",
    response_model=ApiDataResponse[PublicAgent],
    response_model_exclude_none=True,
)
async def get_agent(
    agentSymbol: str,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> ApiDataResponse[PublicAgent]:
    """Fetch public details for a single agent."""
    agent = await service.get_public_agent(agentSymbol)
    return ApiDataResponse(data=agent)


@router.get(
    "/my/agent",
    operation_id="get-my-agent",
    response_model=ApiDataResponse[Agent],
    response_model_exclude_none=True,
)
async def get_my_agent(
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> ApiDataResponse[Agent]:
    """Fetch private details for the authenticated agent."""
    agent = await service.get_my_agent(claims.agent_symbol)
    return ApiDataResponse(data=agent)


@router.get(
    "/my/agent/events",
    operation_id="get-my-agent-events",
    response_model=ApiDataResponse[list[AgentEvent]],
    response_model_exclude_none=True,
)
async def get_my_agent_events(
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[AgentService, Depends(get_agent_service)],
) -> ApiDataResponse[list[AgentEvent]]:
    """Fetch recent events for the authenticated agent."""
    events = await service.get_my_agent_events(claims.agent_symbol)
    return ApiDataResponse(data=events)
