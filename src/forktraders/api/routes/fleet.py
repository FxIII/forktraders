"""Fleet & navigation endpoints (`/v2/my/ships*`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request, Response
from pydantic import BaseModel, Field

from forktraders.api.dependencies import require_agent_token
from forktraders.api.pagination import PaginationDep, build_paginated_response
from forktraders.api.routes.contracts import get_contract_service
from forktraders.domain.simulation import RefineTarget
from forktraders.schemas.agent import Agent, Contract
from forktraders.schemas.envelopes import ApiDataResponse, PaginatedResponse
from forktraders.schemas.enums import (
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipType,
    TradeSymbol,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Extraction,
    ScannedShip,
    ScannedSystem,
    ScannedWaypoint,
    Ship,
    ShipCargo,
    ShipConditionEvent,
    ShipFuel,
    ShipModule,
    ShipMount,
    ShipNav,
    Siphon,
    Survey,
)
from forktraders.schemas.transactions import (
    ChartTransaction,
    MarketTransaction,
    RepairTransaction,
    ScrapTransaction,
    ShipModificationTransaction,
    ShipyardTransaction,
)
from forktraders.schemas.world import Chart, Waypoint, WaypointModifier
from forktraders.services.auth_service import AgentClaims
from forktraders.services.contract_service import ContractService
from forktraders.services.fleet_cargo import FleetCargoService
from forktraders.services.fleet_nav import FleetNavService
from forktraders.services.fleet_resources import FleetResourcesService
from forktraders.services.fleet_scan import FleetScanService
from forktraders.services.fleet_shipyard import FleetShipyardService
from forktraders.services.survey_signer import SurveySigner

router = APIRouter(tags=["Fleet"])


# ------------------------------------------------------------------
# Request / Response Models (OpenAPI v2.3.0 exact shapes)
# ------------------------------------------------------------------


class PatchShipNavRequest(BaseModel):
    flightMode: ShipNavFlightMode | None = None


class WaypointTargetRequest(BaseModel):
    waypointSymbol: str = Field(min_length=1)


class ShipNavEnvelopeData(BaseModel):
    nav: ShipNav


class ShipTransitEnvelopeData(BaseModel):
    nav: ShipNav
    fuel: ShipFuel
    events: list[ShipConditionEvent]


class ShipJumpEnvelopeData(BaseModel):
    nav: ShipNav
    cooldown: Cooldown
    transaction: MarketTransaction
    agent: Agent


class PurchaseShipRequest(BaseModel):
    shipType: ShipType
    waypointSymbol: str = Field(min_length=1)


class PurchaseShipEnvelopeData(BaseModel):
    agent: Agent
    ship: Ship
    transaction: ShipyardTransaction


class CargoTradeRequest(BaseModel):
    symbol: TradeSymbol
    units: int = Field(ge=1)


class CargoTradeEnvelopeData(BaseModel):
    agent: Agent
    cargo: ShipCargo
    transaction: MarketTransaction


class RefuelShipRequest(BaseModel):
    units: int | None = Field(default=None, ge=1)
    fromCargo: bool | None = None


class RefuelShipEnvelopeData(BaseModel):
    agent: Agent
    fuel: ShipFuel
    cargo: ShipCargo | None = None
    transaction: MarketTransaction


class ShipCargoEnvelopeData(BaseModel):
    cargo: ShipCargo


class TransferCargoRequest(BaseModel):
    tradeSymbol: TradeSymbol
    units: int = Field(ge=1)
    shipSymbol: str = Field(min_length=1)


class RepairQuoteEnvelopeData(BaseModel):
    transaction: RepairTransaction


class RepairShipEnvelopeData(BaseModel):
    agent: Agent
    ship: Ship
    transaction: RepairTransaction


class ScrapQuoteEnvelopeData(BaseModel):
    transaction: ScrapTransaction


class ScrapShipEnvelopeData(BaseModel):
    agent: Agent
    transaction: ScrapTransaction


class ShipModuleSymbolRequest(BaseModel):
    symbol: ShipModuleSymbol


class ShipModuleModificationEnvelopeData(BaseModel):
    agent: Agent
    modules: list[ShipModule]
    cargo: ShipCargo
    transaction: ShipModificationTransaction


class ShipMountSymbolRequest(BaseModel):
    symbol: ShipMountSymbol


class ShipMountModificationEnvelopeData(BaseModel):
    agent: Agent
    mounts: list[ShipMount]
    cargo: ShipCargo
    transaction: ShipModificationTransaction


class CreateChartEnvelopeData(BaseModel):
    chart: Chart
    waypoint: Waypoint
    transaction: ChartTransaction


class CreateSurveyEnvelopeData(BaseModel):
    cooldown: Cooldown
    surveys: list[Survey]


class ExtractResourcesEnvelopeData(BaseModel):
    cooldown: Cooldown
    extraction: Extraction
    cargo: ShipCargo
    modifiers: list[WaypointModifier] | None = None
    events: list[ShipConditionEvent]


class SiphonResourcesEnvelopeData(BaseModel):
    cooldown: Cooldown
    siphon: Siphon
    cargo: ShipCargo
    events: list[ShipConditionEvent]


class ShipRefineRequest(BaseModel):
    produce: RefineTarget


class RefineTradeItem(BaseModel):
    tradeSymbol: TradeSymbol
    units: int = Field(ge=1)


class ShipRefineEnvelopeData(BaseModel):
    cargo: ShipCargo
    cooldown: Cooldown
    produced: list[RefineTradeItem]
    consumed: list[RefineTradeItem]


class ScanSystemsEnvelopeData(BaseModel):
    cooldown: Cooldown
    systems: list[ScannedSystem]


class ScanWaypointsEnvelopeData(BaseModel):
    cooldown: Cooldown
    waypoints: list[ScannedWaypoint]


class ScanShipsEnvelopeData(BaseModel):
    cooldown: Cooldown
    ships: list[ScannedShip]


class NegotiateContractEnvelopeData(BaseModel):
    contract: Contract


def get_fleet_nav_service(request: Request) -> FleetNavService:
    svc = getattr(request.app.state, "fleet_nav_service", None)
    if isinstance(svc, FleetNavService):
        return svc
    bundle = request.app.state.sim_bundle
    publisher = getattr(request.app.state, "departure_publisher", None)
    svc = FleetNavService(
        request.app.state.db,
        bundle.navigation,
        bundle.market,
        publisher,
        exploration=bundle.exploration,
    )
    request.app.state.fleet_nav_service = svc
    return svc


def get_fleet_cargo_service(request: Request) -> FleetCargoService:
    svc = getattr(request.app.state, "fleet_cargo_service", None)
    if isinstance(svc, FleetCargoService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = FleetCargoService(request.app.state.db, bundle.market)
    request.app.state.fleet_cargo_service = svc
    return svc


def get_fleet_shipyard_service(request: Request) -> FleetShipyardService:
    svc = getattr(request.app.state, "fleet_shipyard_service", None)
    if isinstance(svc, FleetShipyardService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = FleetShipyardService(request.app.state.db, bundle.shipyard)
    request.app.state.fleet_shipyard_service = svc
    return svc


def get_fleet_resources_service(request: Request) -> FleetResourcesService:
    svc = getattr(request.app.state, "fleet_resources_service", None)
    if isinstance(svc, FleetResourcesService):
        return svc
    bundle = request.app.state.sim_bundle
    signer = getattr(request.app.state, "survey_signer", None)
    if not isinstance(signer, SurveySigner):
        signer = SurveySigner(request.app.state.settings)
        request.app.state.survey_signer = signer
    svc = FleetResourcesService(request.app.state.db, bundle.extraction, signer)
    request.app.state.fleet_resources_service = svc
    return svc


def get_fleet_scan_service(request: Request) -> FleetScanService:
    svc = getattr(request.app.state, "fleet_scan_service", None)
    if isinstance(svc, FleetScanService):
        return svc
    bundle = request.app.state.sim_bundle
    svc = FleetScanService(request.app.state.db, bundle.exploration)
    request.app.state.fleet_scan_service = svc
    return svc


# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------


@router.get(
    "/my/ships",
    operation_id="get-my-ships",
    response_model=PaginatedResponse[Ship],
    response_model_exclude_none=True,
)
async def list_my_ships(
    pagination: PaginationDep,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> PaginatedResponse[Ship]:
    """Return a paginated list of all ships owned by the authenticated agent."""
    items, total = await service.list_ships(
        claims.agent_symbol,
        page=pagination.page,
        limit=pagination.limit,
    )
    return build_paginated_response(items, total=total, params=pagination)


@router.get(
    "/my/ships/{shipSymbol}",
    operation_id="get-my-ship",
    response_model=ApiDataResponse[Ship],
    response_model_exclude_none=True,
)
async def get_my_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[Ship]:
    """Retrieve the details of a ship under the authenticated agent's control."""
    ship = await service.get_ship(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=ship)


@router.get(
    "/my/ships/{shipSymbol}/nav",
    operation_id="get-ship-nav",
    response_model=ApiDataResponse[ShipNav],
    response_model_exclude_none=True,
)
async def get_ship_nav(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipNav]:
    """Get the current nav status of a ship."""
    nav = await service.get_ship_nav(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=nav)


@router.patch(
    "/my/ships/{shipSymbol}/nav",
    operation_id="patch-ship-nav",
    response_model=ApiDataResponse[ShipTransitEnvelopeData],
    response_model_exclude_none=True,
)
async def patch_ship_nav(
    shipSymbol: str,
    body: PatchShipNavRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipTransitEnvelopeData]:
    """Update the nav configuration (flightMode) of a ship."""
    result = await service.patch_ship_nav(
        claims.agent_symbol,
        shipSymbol,
        flight_mode=body.flightMode,
    )
    return ApiDataResponse(
        data=ShipTransitEnvelopeData(
            nav=result.nav,
            fuel=result.fuel,
            events=result.events,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/dock",
    operation_id="dock-ship",
    response_model=ApiDataResponse[ShipNavEnvelopeData],
    response_model_exclude_none=True,
)
async def dock_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipNavEnvelopeData]:
    """Attempt to dock a ship at its current location."""
    nav = await service.dock_ship(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=ShipNavEnvelopeData(nav=nav))


@router.post(
    "/my/ships/{shipSymbol}/orbit",
    operation_id="orbit-ship",
    response_model=ApiDataResponse[ShipNavEnvelopeData],
    response_model_exclude_none=True,
)
async def orbit_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipNavEnvelopeData]:
    """Attempt to move a ship into orbit at its current location."""
    nav = await service.orbit_ship(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=ShipNavEnvelopeData(nav=nav))


@router.post(
    "/my/ships/{shipSymbol}/navigate",
    operation_id="navigate-ship",
    response_model=ApiDataResponse[ShipTransitEnvelopeData],
    response_model_exclude_none=True,
)
async def navigate_ship(
    shipSymbol: str,
    body: WaypointTargetRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipTransitEnvelopeData]:
    """Navigate a ship to a target waypoint in the same system."""
    result = await service.navigate_ship(
        claims.agent_symbol,
        shipSymbol,
        body.waypointSymbol,
    )
    return ApiDataResponse(
        data=ShipTransitEnvelopeData(
            nav=result.nav,
            fuel=result.fuel,
            events=result.events,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/warp",
    operation_id="warp-ship",
    response_model=ApiDataResponse[ShipTransitEnvelopeData],
    response_model_exclude_none=True,
)
async def warp_ship(
    shipSymbol: str,
    body: WaypointTargetRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipTransitEnvelopeData]:
    """Warp a ship to a target waypoint in another system."""
    result = await service.warp_ship(
        claims.agent_symbol,
        shipSymbol,
        body.waypointSymbol,
    )
    return ApiDataResponse(
        data=ShipTransitEnvelopeData(
            nav=result.nav,
            fuel=result.fuel,
            events=result.events,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/jump",
    operation_id="jump-ship",
    response_model=ApiDataResponse[ShipJumpEnvelopeData],
    response_model_exclude_none=True,
)
async def jump_ship(
    shipSymbol: str,
    body: WaypointTargetRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[ShipJumpEnvelopeData]:
    """Jump a ship instantly to a connected jump gate in another system."""
    result = await service.jump_ship(
        claims.agent_symbol,
        shipSymbol,
        body.waypointSymbol,
    )
    return ApiDataResponse(
        data=ShipJumpEnvelopeData(
            nav=result.nav,
            cooldown=result.cooldown,
            transaction=result.transaction,
            agent=result.agent,
        )
    )


@router.get(
    "/my/ships/{shipSymbol}/cooldown",
    operation_id="get-ship-cooldown",
    response_model=ApiDataResponse[Cooldown],
    response_model_exclude_none=True,
    responses={204: {"description": "No cooldown."}},
)
async def get_ship_cooldown(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[Cooldown] | Response:
    """Retrieve the active reactor cooldown of a ship, or 204 No Content if inactive."""
    cooldown = await service.get_ship_cooldown(claims.agent_symbol, shipSymbol)
    if cooldown is None:
        return Response(status_code=204)
    return ApiDataResponse(data=cooldown)


@router.post(
    "/my/ships",
    operation_id="purchase-ship",
    status_code=201,
    response_model=ApiDataResponse[PurchaseShipEnvelopeData],
    response_model_exclude_none=True,
)
async def purchase_ship(
    body: PurchaseShipRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[PurchaseShipEnvelopeData]:
    """Purchase a ship from a shipyard where the agent has a ship present."""
    result = await service.purchase_ship(
        claims.agent_symbol,
        body.shipType,
        body.waypointSymbol,
    )
    return ApiDataResponse(
        data=PurchaseShipEnvelopeData(
            agent=result.agent,
            ship=result.ship,
            transaction=result.transaction,
        )
    )


@router.get(
    "/my/ships/{shipSymbol}/cargo",
    operation_id="get-my-ship-cargo",
    response_model=ApiDataResponse[ShipCargo],
    response_model_exclude_none=True,
)
async def get_my_ship_cargo(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetCargoService, Depends(get_fleet_cargo_service)],
) -> ApiDataResponse[ShipCargo]:
    """Retrieve the cargo of a ship."""
    cargo = await service.get_cargo(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=cargo)


@router.post(
    "/my/ships/{shipSymbol}/purchase",
    operation_id="purchase-cargo",
    status_code=201,
    response_model=ApiDataResponse[CargoTradeEnvelopeData],
    response_model_exclude_none=True,
)
async def purchase_cargo(
    shipSymbol: str,
    body: CargoTradeRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetCargoService, Depends(get_fleet_cargo_service)],
) -> ApiDataResponse[CargoTradeEnvelopeData]:
    """Purchase cargo from the local marketplace."""
    result = await service.purchase_cargo(
        claims.agent_symbol,
        shipSymbol,
        body.symbol,
        body.units,
    )
    return ApiDataResponse(
        data=CargoTradeEnvelopeData(
            agent=result.agent,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/sell",
    operation_id="sell-cargo",
    status_code=201,
    response_model=ApiDataResponse[CargoTradeEnvelopeData],
    response_model_exclude_none=True,
)
async def sell_cargo(
    shipSymbol: str,
    body: CargoTradeRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetCargoService, Depends(get_fleet_cargo_service)],
) -> ApiDataResponse[CargoTradeEnvelopeData]:
    """Sell cargo to the local marketplace."""
    result = await service.sell_cargo(
        claims.agent_symbol,
        shipSymbol,
        body.symbol,
        body.units,
    )
    return ApiDataResponse(
        data=CargoTradeEnvelopeData(
            agent=result.agent,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/refuel",
    operation_id="refuel-ship",
    response_model=ApiDataResponse[RefuelShipEnvelopeData],
    response_model_exclude_none=True,
)
async def refuel_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetCargoService, Depends(get_fleet_cargo_service)],
    body: Annotated[RefuelShipRequest | None, Body()] = None,
) -> ApiDataResponse[RefuelShipEnvelopeData]:
    """Refuel a ship from the local marketplace or from FUEL in the ship's cargo."""
    units = body.units if body is not None else None
    from_cargo = bool(body.fromCargo) if body is not None and body.fromCargo is not None else False
    result = await service.refuel_ship(
        claims.agent_symbol,
        shipSymbol,
        units=units,
        from_cargo=from_cargo,
    )
    return ApiDataResponse(
        data=RefuelShipEnvelopeData(
            agent=result.agent,
            fuel=result.fuel,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/jettison",
    operation_id="jettison",
    response_model=ApiDataResponse[ShipCargoEnvelopeData],
    response_model_exclude_none=True,
)
async def jettison_cargo(
    shipSymbol: str,
    body: CargoTradeRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetCargoService, Depends(get_fleet_cargo_service)],
) -> ApiDataResponse[ShipCargoEnvelopeData]:
    """Jettison cargo from a ship."""
    cargo = await service.jettison_cargo(
        claims.agent_symbol,
        shipSymbol,
        body.symbol,
        body.units,
    )
    return ApiDataResponse(data=ShipCargoEnvelopeData(cargo=cargo))


@router.post(
    "/my/ships/{shipSymbol}/transfer",
    operation_id="transfer-cargo",
    response_model=ApiDataResponse[ShipCargoEnvelopeData],
    response_model_exclude_none=True,
)
async def transfer_cargo(
    shipSymbol: str,
    body: TransferCargoRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetCargoService, Depends(get_fleet_cargo_service)],
) -> ApiDataResponse[ShipCargoEnvelopeData]:
    """Transfer cargo from this ship to another ship owned by the same agent."""
    cargo = await service.transfer_cargo(
        claims.agent_symbol,
        shipSymbol,
        body.shipSymbol,
        body.tradeSymbol,
        body.units,
    )
    return ApiDataResponse(data=ShipCargoEnvelopeData(cargo=cargo))


@router.get(
    "/my/ships/{shipSymbol}/repair",
    operation_id="get-repair-ship",
    response_model=ApiDataResponse[RepairQuoteEnvelopeData],
    response_model_exclude_none=True,
)
async def get_repair_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[RepairQuoteEnvelopeData]:
    """Get a quote for repairing a docked ship at a shipyard."""
    tx = await service.get_repair_quote(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=RepairQuoteEnvelopeData(transaction=tx))


@router.post(
    "/my/ships/{shipSymbol}/repair",
    operation_id="repair-ship",
    response_model=ApiDataResponse[RepairShipEnvelopeData],
    response_model_exclude_none=True,
)
async def repair_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[RepairShipEnvelopeData]:
    """Repair a docked ship at a shipyard."""
    result = await service.repair_ship(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=RepairShipEnvelopeData(
            agent=result.agent,
            ship=result.ship,
            transaction=result.transaction,
        )
    )


@router.get(
    "/my/ships/{shipSymbol}/scrap",
    operation_id="get-scrap-ship",
    response_model=ApiDataResponse[ScrapQuoteEnvelopeData],
    response_model_exclude_none=True,
)
async def get_scrap_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[ScrapQuoteEnvelopeData]:
    """Get a quote for scrapping a docked ship at a shipyard."""
    tx = await service.get_scrap_quote(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=ScrapQuoteEnvelopeData(transaction=tx))


@router.post(
    "/my/ships/{shipSymbol}/scrap",
    operation_id="scrap-ship",
    response_model=ApiDataResponse[ScrapShipEnvelopeData],
    response_model_exclude_none=True,
)
async def scrap_ship(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[ScrapShipEnvelopeData]:
    """Scrap a docked ship at a shipyard in exchange for credits."""
    result = await service.scrap_ship(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=ScrapShipEnvelopeData(
            agent=result.agent,
            transaction=result.transaction,
        )
    )


@router.get(
    "/my/ships/{shipSymbol}/modules",
    operation_id="get-ship-modules",
    response_model=ApiDataResponse[list[ShipModule]],
    response_model_exclude_none=True,
)
async def get_ship_modules(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[list[ShipModule]]:
    """Retrieve the modules installed on a ship."""
    modules = await service.get_modules(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=modules)


@router.post(
    "/my/ships/{shipSymbol}/modules/install",
    operation_id="install-ship-module",
    status_code=201,
    response_model=ApiDataResponse[ShipModuleModificationEnvelopeData],
    response_model_exclude_none=True,
)
async def install_ship_module(
    shipSymbol: str,
    body: ShipModuleSymbolRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[ShipModuleModificationEnvelopeData]:
    """Install a module from cargo onto a docked ship at a shipyard."""
    result = await service.install_module(claims.agent_symbol, shipSymbol, body.symbol)
    return ApiDataResponse(
        data=ShipModuleModificationEnvelopeData(
            agent=result.agent,
            modules=result.modules,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/modules/remove",
    operation_id="remove-ship-module",
    status_code=201,
    response_model=ApiDataResponse[ShipModuleModificationEnvelopeData],
    response_model_exclude_none=True,
)
async def remove_ship_module(
    shipSymbol: str,
    body: ShipModuleSymbolRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[ShipModuleModificationEnvelopeData]:
    """Remove an installed module from a docked ship into cargo at a shipyard."""
    result = await service.remove_module(claims.agent_symbol, shipSymbol, body.symbol)
    return ApiDataResponse(
        data=ShipModuleModificationEnvelopeData(
            agent=result.agent,
            modules=result.modules,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.get(
    "/my/ships/{shipSymbol}/mounts",
    operation_id="get-mounts",
    response_model=ApiDataResponse[list[ShipMount]],
    response_model_exclude_none=True,
)
async def get_mounts(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[list[ShipMount]]:
    """Retrieve the mounts installed on a ship."""
    mounts = await service.get_mounts(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=mounts)


@router.post(
    "/my/ships/{shipSymbol}/mounts/install",
    operation_id="install-mount",
    status_code=201,
    response_model=ApiDataResponse[ShipMountModificationEnvelopeData],
    response_model_exclude_none=True,
)
async def install_mount(
    shipSymbol: str,
    body: ShipMountSymbolRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[ShipMountModificationEnvelopeData]:
    """Install a mount from cargo onto a docked ship at a shipyard."""
    result = await service.install_mount(claims.agent_symbol, shipSymbol, body.symbol)
    return ApiDataResponse(
        data=ShipMountModificationEnvelopeData(
            agent=result.agent,
            mounts=result.mounts,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/mounts/remove",
    operation_id="remove-mount",
    status_code=201,
    response_model=ApiDataResponse[ShipMountModificationEnvelopeData],
    response_model_exclude_none=True,
)
async def remove_mount(
    shipSymbol: str,
    body: ShipMountSymbolRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetShipyardService, Depends(get_fleet_shipyard_service)],
) -> ApiDataResponse[ShipMountModificationEnvelopeData]:
    """Remove an installed mount from a docked ship into cargo at a shipyard."""
    result = await service.remove_mount(claims.agent_symbol, shipSymbol, body.symbol)
    return ApiDataResponse(
        data=ShipMountModificationEnvelopeData(
            agent=result.agent,
            mounts=result.mounts,
            cargo=result.cargo,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/chart",
    operation_id="create-chart",
    status_code=201,
    response_model=ApiDataResponse[CreateChartEnvelopeData],
    response_model_exclude_none=True,
)
async def create_chart(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetNavService, Depends(get_fleet_nav_service)],
) -> ApiDataResponse[CreateChartEnvelopeData]:
    """Command a ship to chart the waypoint at its current location."""
    result = await service.chart_waypoint(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=CreateChartEnvelopeData(
            chart=result.chart,
            waypoint=result.waypoint,
            transaction=result.transaction,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/negotiate/contract",
    operation_id="negotiate-contract",
    tags=["Contracts"],
    status_code=201,
    response_model=ApiDataResponse[NegotiateContractEnvelopeData],
    response_model_exclude_none=True,
)
async def negotiate_contract(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[ContractService, Depends(get_contract_service)],
) -> ApiDataResponse[NegotiateContractEnvelopeData]:
    """Negotiate a new contract using a ship stationed at a faction waypoint."""
    contract = await service.negotiate_contract(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(data=NegotiateContractEnvelopeData(contract=contract))


@router.post(
    "/my/ships/{shipSymbol}/survey",
    operation_id="create-survey",
    status_code=201,
    response_model=ApiDataResponse[CreateSurveyEnvelopeData],
    response_model_exclude_none=True,
)
async def create_survey(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetResourcesService, Depends(get_fleet_resources_service)],
) -> ApiDataResponse[CreateSurveyEnvelopeData]:
    """Create surveys on a waypoint that can be extracted such as asteroid fields."""
    result = await service.create_survey(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=CreateSurveyEnvelopeData(
            cooldown=result.cooldown,
            surveys=result.surveys,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/extract",
    operation_id="extract-resources",
    status_code=201,
    response_model=ApiDataResponse[ExtractResourcesEnvelopeData],
    response_model_exclude_none=True,
    response_model_by_alias=True,
)
async def extract_resources(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetResourcesService, Depends(get_fleet_resources_service)],
) -> ApiDataResponse[ExtractResourcesEnvelopeData]:
    """Extract resources from a waypoint that can be extracted."""
    result = await service.extract_resources(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=ExtractResourcesEnvelopeData(
            cooldown=result.cooldown,
            extraction=result.extraction,
            cargo=result.cargo,
            modifiers=result.modifiers,
            events=result.events,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/extract/survey",
    operation_id="extract-resources-with-survey",
    status_code=201,
    response_model=ApiDataResponse[ExtractResourcesEnvelopeData],
    response_model_exclude_none=True,
    response_model_by_alias=True,
)
async def extract_resources_with_survey(
    shipSymbol: str,
    body: Survey,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetResourcesService, Depends(get_fleet_resources_service)],
) -> ApiDataResponse[ExtractResourcesEnvelopeData]:
    """Use a survey when extracting resources from a waypoint."""
    result = await service.extract_with_survey(claims.agent_symbol, shipSymbol, body)
    return ApiDataResponse(
        data=ExtractResourcesEnvelopeData(
            cooldown=result.cooldown,
            extraction=result.extraction,
            cargo=result.cargo,
            modifiers=result.modifiers,
            events=result.events,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/siphon",
    operation_id="siphon-resources",
    status_code=201,
    response_model=ApiDataResponse[SiphonResourcesEnvelopeData],
    response_model_exclude_none=True,
    response_model_by_alias=True,
)
async def siphon_resources(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetResourcesService, Depends(get_fleet_resources_service)],
) -> ApiDataResponse[SiphonResourcesEnvelopeData]:
    """Siphon gases, such as hydrocarbon, from gas giants."""
    result = await service.siphon_resources(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=SiphonResourcesEnvelopeData(
            cooldown=result.cooldown,
            siphon=result.siphon,
            cargo=result.cargo,
            events=result.events,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/refine",
    operation_id="ship-refine",
    status_code=201,
    response_model=ApiDataResponse[ShipRefineEnvelopeData],
    response_model_exclude_none=True,
)
async def ship_refine(
    shipSymbol: str,
    body: ShipRefineRequest,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetResourcesService, Depends(get_fleet_resources_service)],
) -> ApiDataResponse[ShipRefineEnvelopeData]:
    """Attempt to refine the raw materials on your ship."""
    result = await service.refine_materials(claims.agent_symbol, shipSymbol, body.produce)
    return ApiDataResponse(
        data=ShipRefineEnvelopeData(
            cargo=result.cargo,
            cooldown=result.cooldown,
            produced=[
                RefineTradeItem(tradeSymbol=item.trade_symbol, units=item.units)
                for item in result.produced
            ],
            consumed=[
                RefineTradeItem(tradeSymbol=item.trade_symbol, units=item.units)
                for item in result.consumed
            ],
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/scan/systems",
    operation_id="create-ship-system-scan",
    status_code=201,
    response_model=ApiDataResponse[ScanSystemsEnvelopeData],
    response_model_exclude_none=True,
)
async def create_ship_system_scan(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetScanService, Depends(get_fleet_scan_service)],
) -> ApiDataResponse[ScanSystemsEnvelopeData]:
    """Scan for nearby systems, retrieving information on the systems' distance from the ship."""
    cooldown, systems = await service.scan_systems(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=ScanSystemsEnvelopeData(
            cooldown=cooldown,
            systems=systems,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/scan/waypoints",
    operation_id="create-ship-waypoint-scan",
    status_code=201,
    response_model=ApiDataResponse[ScanWaypointsEnvelopeData],
    response_model_exclude_none=True,
)
async def create_ship_waypoint_scan(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetScanService, Depends(get_fleet_scan_service)],
) -> ApiDataResponse[ScanWaypointsEnvelopeData]:
    """Scan for nearby waypoints, retrieving detailed information on each waypoint in range."""
    cooldown, waypoints = await service.scan_waypoints(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=ScanWaypointsEnvelopeData(
            cooldown=cooldown,
            waypoints=waypoints,
        )
    )


@router.post(
    "/my/ships/{shipSymbol}/scan/ships",
    operation_id="create-ship-ship-scan",
    status_code=201,
    response_model=ApiDataResponse[ScanShipsEnvelopeData],
    response_model_exclude_none=True,
)
async def create_ship_ship_scan(
    shipSymbol: str,
    claims: Annotated[AgentClaims, Depends(require_agent_token)],
    service: Annotated[FleetScanService, Depends(get_fleet_scan_service)],
) -> ApiDataResponse[ScanShipsEnvelopeData]:
    """Scan for nearby ships, retrieving information for all ships in range."""
    cooldown, ships = await service.scan_ships(claims.agent_symbol, shipSymbol)
    return ApiDataResponse(
        data=ScanShipsEnvelopeData(
            cooldown=cooldown,
            ships=ships,
        )
    )
