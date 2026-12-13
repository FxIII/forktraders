"""Contract endpoints (`/v2/my/contracts*`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from forktraders.api.dependencies import require_agent_token
from forktraders.api.pagination import PaginationDep, build_paginated_response
from forktraders.schemas.agent import Agent, Contract
from forktraders.schemas.envelopes import ApiDataResponse, PaginatedResponse
from forktraders.schemas.fleet import ShipCargo
from forktraders.services.auth_service import AgentClaims
from forktraders.services.contract_service import ContractService

router = APIRouter(tags=["Contracts"])


class ContractAndAgentEnvelopeData(BaseModel):
    contract: Contract
    agent: Agent


class DeliverContractRequest(BaseModel):
    shipSymbol: str = Field(min_length=1)
    tradeSymbol: str = Field(min_length=1)
    units: int = Field(ge=1)


class DeliverContractEnvelopeData(BaseModel):
    contract: Contract
    cargo: ShipCargo


def get_contract_service(request: Request) -> ContractService:
    svc = getattr(request.app.state, "contract_service", None)
    if isinstance(svc, ContractService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = ContractService(request.app.state.db, bundle.contracts)
    request.app.state.contract_service = svc
    return svc


@router.get(
    "/my/contracts",
    operation_id="get-contracts",
    response_model=PaginatedResponse[Contract],
    response_model_exclude_none=True,
)
async def list_contracts(
    pagination: PaginationDep,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[ContractService, Depends(get_contract_service)],
) -> PaginatedResponse[Contract]:
    """Return a paginated list of all contracts for the authenticated agent."""
    items, total = await service.list_contracts(
        claims.agent_symbol,
        page=pagination.page,
        limit=pagination.limit,
    )
    return build_paginated_response(items, total=total, params=pagination)


@router.get(
    "/my/contracts/{contractId}",
    operation_id="get-contract",
    response_model=ApiDataResponse[Contract],
    response_model_exclude_none=True,
)
async def get_contract(
    contractId: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[ContractService, Depends(get_contract_service)],
) -> ApiDataResponse[Contract]:
    """Get the details of a specific contract owned by the authenticated agent."""
    contract = await service.get_contract(claims.agent_symbol, contractId)
    return ApiDataResponse(data=contract)


@router.post(
    "/my/contracts/{contractId}/accept",
    operation_id="accept-contract",
    response_model=ApiDataResponse[ContractAndAgentEnvelopeData],
    response_model_exclude_none=True,
)
async def accept_contract(
    contractId: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[ContractService, Depends(get_contract_service)],
) -> ApiDataResponse[ContractAndAgentEnvelopeData]:
    """Accept an offered contract by ID."""
    contract, agent = await service.accept_contract(claims.agent_symbol, contractId)
    return ApiDataResponse(
        data=ContractAndAgentEnvelopeData(
            contract=contract,
            agent=agent,
        )
    )


@router.post(
    "/my/contracts/{contractId}/deliver",
    operation_id="deliver-contract",
    response_model=ApiDataResponse[DeliverContractEnvelopeData],
    response_model_exclude_none=True,
)
async def deliver_contract(
    contractId: str,
    body: DeliverContractRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[ContractService, Depends(get_contract_service)],
) -> ApiDataResponse[DeliverContractEnvelopeData]:
    """Deliver cargo from a stationed ship to fulfill contract terms."""
    contract, cargo = await service.deliver_contract(
        claims.agent_symbol,
        contractId,
        body.shipSymbol,
        body.tradeSymbol,
        body.units,
    )
    return ApiDataResponse(
        data=DeliverContractEnvelopeData(
            contract=contract,
            cargo=cargo,
        )
    )


@router.post(
    "/my/contracts/{contractId}/fulfill",
    operation_id="fulfill-contract",
    response_model=ApiDataResponse[ContractAndAgentEnvelopeData],
    response_model_exclude_none=True,
)
async def fulfill_contract(
    contractId: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[ContractService, Depends(get_contract_service)],
) -> ApiDataResponse[ContractAndAgentEnvelopeData]:
    """Fulfill an accepted contract once all delivery terms are met."""
    contract, agent = await service.fulfill_contract(claims.agent_symbol, contractId)
    return ApiDataResponse(
        data=ContractAndAgentEnvelopeData(
            contract=contract,
            agent=agent,
        )
    )
