"""Global market data endpoints (`/v2/market/*`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from forktraders.api.dependencies import require_agent_token
from forktraders.schemas.envelopes import ApiDataResponse
from forktraders.services.auth_service import AgentClaims
from forktraders.services.market_service import MarketService

router = APIRouter(tags=["Data"])


class SupplyChainData(BaseModel):
    exportToImportMap: dict[str, list[str]]


def get_market_service(request: Request) -> MarketService:
    svc = getattr(request.app.state, "market_service", None)
    if isinstance(svc, MarketService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = MarketService(request.app.state.db, bundle.market)
    request.app.state.market_service = svc
    return svc


@router.get(
    "/market/supply-chain",
    operation_id="get-supply-chain",
    response_model=ApiDataResponse[SupplyChainData],
    response_model_exclude_none=True,
)
async def get_supply_chain(
    _claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[MarketService, Depends(get_market_service)],
) -> ApiDataResponse[SupplyChainData]:
    """Return the global export-to-import supply chain map."""
    export_to_import_map = await service.get_supply_chain()
    return ApiDataResponse(data=SupplyChainData(exportToImportMap=export_to_import_map))
