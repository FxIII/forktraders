"""Systems & waypoints endpoints (`/v2/systems*`) with `UNCHARTED` and `visited_system` fog-of-war."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from forktraders.api.dependencies import optional_agent_token, require_agent_token
from forktraders.api.pagination import PaginationDep, build_paginated_response
from forktraders.schemas import Market, Shipyard
from forktraders.schemas.envelopes import ApiDataResponse, PaginatedResponse
from forktraders.schemas.enums import TradeSymbol, WaypointTraitSymbol, WaypointType
from forktraders.schemas.fleet import ShipCargo
from forktraders.schemas.world import Construction, JumpGate, System, Waypoint
from forktraders.services.auth_service import AgentClaims
from forktraders.services.market_service import MarketService
from forktraders.services.shipyard_service import ShipyardService
from forktraders.services.system_service import SystemService

router = APIRouter(tags=["Systems"])


class SupplyConstructionRequest(BaseModel):
    shipSymbol: str = Field(min_length=1)
    tradeSymbol: TradeSymbol
    units: int = Field(ge=1)


class SupplyConstructionEnvelopeData(BaseModel):
    construction: Construction
    cargo: ShipCargo


def get_system_service(request: Request) -> SystemService:
    svc = getattr(request.app.state, "system_service", None)
    if isinstance(svc, SystemService):
        return svc
    svc = SystemService(request.app.state.db)
    request.app.state.system_service = svc
    return svc


def get_market_service(request: Request) -> MarketService:
    svc = getattr(request.app.state, "market_service", None)
    if isinstance(svc, MarketService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = MarketService(request.app.state.db, bundle.market)
    request.app.state.market_service = svc
    return svc


def get_shipyard_service(request: Request) -> ShipyardService:
    svc = getattr(request.app.state, "shipyard_service", None)
    if isinstance(svc, ShipyardService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = ShipyardService(request.app.state.db, bundle.shipyard)
    request.app.state.shipyard_service = svc
    return svc


@router.get(
    "/systems",
    operation_id="get-systems",
    response_model=PaginatedResponse[System],
    response_model_exclude_none=True,
)
async def list_systems(
    pagination: PaginationDep,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
) -> PaginatedResponse[System]:
    """Return a paginated list of all systems."""
    items, total = await service.list_systems(
        page=pagination.page,
        limit=pagination.limit,
    )
    return build_paginated_response(items, total=total, params=pagination)


@router.get(
    "/systems/{systemSymbol}",
    operation_id="get-system",
    response_model=ApiDataResponse[System],
    response_model_exclude_none=True,
)
async def get_system(
    systemSymbol: str,
    claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
) -> ApiDataResponse[System]:
    """Return system details if charted or visited/arrived by the authenticated agent."""
    system = await service.get_system(
        systemSymbol,
        agent_symbol=claims.agent_symbol if claims is not None else None,
    )
    return ApiDataResponse(data=system)


@router.get(
    "/systems/{systemSymbol}/waypoints",
    operation_id="get-system-waypoints",
    response_model=PaginatedResponse[Waypoint],
    response_model_exclude_none=True,
)
async def list_system_waypoints(
    systemSymbol: str,
    pagination: PaginationDep,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
    waypoint_type: Annotated[WaypointType | None, Query(alias="type")] = None,
    traits: Annotated[list[WaypointTraitSymbol] | None, Query()] = None,
) -> PaginatedResponse[Waypoint]:
    """Return waypoints in a system, masking uncharted waypoint traits as `[UNCHARTED]`."""
    items, total = await service.list_waypoints(
        systemSymbol,
        page=pagination.page,
        limit=pagination.limit,
        waypoint_type=waypoint_type,
        traits=traits,
    )
    return build_paginated_response(items, total=total, params=pagination)


@router.get(
    "/systems/{systemSymbol}/waypoints/{waypointSymbol}",
    operation_id="get-waypoint",
    response_model=ApiDataResponse[Waypoint],
    response_model_exclude_none=True,
)
async def get_waypoint(
    systemSymbol: str,
    waypointSymbol: str,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
) -> ApiDataResponse[Waypoint]:
    """Return a single waypoint in a system, masking uncharted traits as `[UNCHARTED]`."""
    waypoint = await service.get_waypoint(systemSymbol, waypointSymbol)
    return ApiDataResponse(data=waypoint)


@router.get(
    "/systems/{systemSymbol}/waypoints/{waypointSymbol}/jump-gate",
    operation_id="get-jump-gate",
    response_model=ApiDataResponse[JumpGate],
    response_model_exclude_none=True,
)
async def get_jump_gate(
    systemSymbol: str,
    waypointSymbol: str,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
) -> ApiDataResponse[JumpGate]:
    """Return jump gate connections for a `JUMP_GATE` waypoint."""
    gate = await service.get_jump_gate(systemSymbol, waypointSymbol)
    return ApiDataResponse(data=gate)


@router.get(
    "/systems/{systemSymbol}/waypoints/{waypointSymbol}/construction",
    operation_id="get-construction",
    response_model=ApiDataResponse[Construction],
    response_model_exclude_none=True,
)
async def get_construction(
    systemSymbol: str,
    waypointSymbol: str,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
) -> ApiDataResponse[Construction]:
    """Return construction details for a waypoint under construction."""
    construction = await service.get_construction(systemSymbol, waypointSymbol)
    return ApiDataResponse(data=construction)


@router.post(
    "/systems/{systemSymbol}/waypoints/{waypointSymbol}/construction/supply",
    operation_id="supply-construction",
    status_code=201,
    response_model=ApiDataResponse[SupplyConstructionEnvelopeData],
    response_model_exclude_none=True,
)
async def supply_construction(
    systemSymbol: str,
    waypointSymbol: str,
    body: SupplyConstructionRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[SystemService, Depends(get_system_service)],
) -> ApiDataResponse[SupplyConstructionEnvelopeData]:
    """Supply cargo from a stationed ship to a waypoint construction site."""
    construction, cargo = await service.supply_construction(
        claims.agent_symbol,
        systemSymbol,
        waypointSymbol,
        body.shipSymbol,
        body.tradeSymbol,
        body.units,
    )
    return ApiDataResponse(
        data=SupplyConstructionEnvelopeData(
            construction=construction,
            cargo=cargo,
        )
    )


@router.get(
    "/systems/{systemSymbol}/waypoints/{waypointSymbol}/market",
    operation_id="get-market",
    response_model=ApiDataResponse[Market],
    response_model_exclude_none=True,
)
async def get_market(
    systemSymbol: str,
    waypointSymbol: str,
    claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[MarketService, Depends(get_market_service)],
) -> ApiDataResponse[Market]:
    """Return market details for a waypoint, applying fog-of-war and lazy arrival."""
    market = await service.get_market(
        systemSymbol,
        waypointSymbol,
        agent_symbol=claims.agent_symbol if claims is not None else None,
    )
    return ApiDataResponse(data=market)


@router.get(
    "/systems/{systemSymbol}/waypoints/{waypointSymbol}/shipyard",
    operation_id="get-shipyard",
    response_model=ApiDataResponse[Shipyard],
    response_model_exclude_none=True,
)
async def get_shipyard(
    systemSymbol: str,
    waypointSymbol: str,
    claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
    service: Annotated[ShipyardService, Depends(get_shipyard_service)],
) -> ApiDataResponse[Shipyard]:
    """Return shipyard details for a waypoint, applying fog-of-war and lazy arrival."""
    shipyard = await service.get_shipyard(
        systemSymbol,
        waypointSymbol,
        agent_symbol=claims.agent_symbol if claims is not None else None,
    )
    return ApiDataResponse(data=shipyard)
