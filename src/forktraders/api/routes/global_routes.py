"""Global endpoints: `GET /v2/` and `GET /v2/error-codes` (top-level without `{data}` wrapper)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from forktraders.api.dependencies import optional_agent_token
from forktraders.services.auth_service import AgentClaims
from forktraders.services.status_service import StatusService

router = APIRouter(tags=["Global"])


def _get_status_service(request: Request) -> StatusService:
    svc = getattr(request.app.state, "status_service", None)
    if isinstance(svc, StatusService):
        return svc
    sim_bundle = getattr(request.app.state, "sim_bundle", None)
    universe_gen = sim_bundle.universe if sim_bundle is not None else None
    return StatusService(request.app.state.db, universe_gen)


@router.get("/", operation_id="get-status")
async def get_status(
    request: Request,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
) -> dict[str, Any]:
    """Return server status, stats, health, leaderboards, serverResets, announcements, and links."""
    return await _get_status_service(request).get_status()


@router.get("/error-codes", operation_id="get-error-codes")
async def get_error_codes(
    request: Request,
    _claims: Annotated[AgentClaims | None, Depends(optional_agent_token)],
) -> dict[str, Any]:
    """Return all domain error codes supported by the server."""
    return _get_status_service(request).get_error_codes()
