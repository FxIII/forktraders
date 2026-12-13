"""FastAPI `/v2` router aggregation."""

from fastapi import APIRouter, Depends

from forktraders.api.dependencies import rate_limit
from forktraders.api.routes import (
    accounts,
    agents,
    contracts,
    data,
    factions,
    fleet,
    global_routes,
    systems,
)


def build_v2_router() -> APIRouter:
    """Assemble all SpaceTraders `/v2` route modules with rate-limit dependency."""
    v2 = APIRouter(prefix="/v2", dependencies=[Depends(rate_limit)])
    v2.add_api_route("", global_routes.get_status, methods=["GET"], include_in_schema=False)
    v2.include_router(global_routes.router)
    v2.include_router(accounts.router)
    v2.include_router(agents.router)
    v2.include_router(data.router)
    v2.include_router(factions.router)
    v2.include_router(systems.router)
    v2.include_router(contracts.router)
    v2.include_router(fleet.router)
    return v2


__all__ = [
    "accounts",
    "agents",
    "build_v2_router",
    "contracts",
    "data",
    "factions",
    "fleet",
    "global_routes",
    "systems",
]
