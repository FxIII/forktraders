"""ForkTraders ASGI entrypoint (`create_app` + SurrealDB, SimulationBundle, and Socket.IO)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI
import socketio
from surrealdb import AsyncSurreal

from forktraders.api.exception_handlers import register_exception_handlers
from forktraders.api.routes import build_v2_router
from forktraders.api.socketio import (
    SocketIODeparturePublisher,
    create_socketio_asgi_app,
    create_socketio_server,
)
from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal
from forktraders.db.repositories.server_repo import ServerRepository
from forktraders.services.agent_service import AgentService
from forktraders.services.auth_service import AuthService
from forktraders.services.contract_service import ContractService
from forktraders.services.fleet_cargo import FleetCargoService
from forktraders.services.fleet_nav import FleetNavService
from forktraders.services.fleet_resources import FleetResourcesService
from forktraders.services.fleet_scan import FleetScanService
from forktraders.services.fleet_shipyard import FleetShipyardService
from forktraders.services.market_service import MarketService
from forktraders.services.rate_limiter import RateLimiter
from forktraders.services.shipyard_service import ShipyardService
from forktraders.services.status_service import StatusService, perform_universe_reset
from forktraders.services.survey_signer import SurveySigner
from forktraders.services.system_service import SystemService
from forktraders.sim.default.profile import register_default_profile
from forktraders.sim.registry import SimulationBundle, SimulationContext, SimulationRegistry
from forktraders.sim.worker import market_evolution_loop


class _AppAuthServiceProxy:
    """Lazy proxy delegating Socket.IO handshakes to `fastapi_app.state.auth_service`."""

    def __init__(self, fastapi_app: FastAPI) -> None:
        self._app = fastapi_app

    async def verify_agent_token(self, token: str) -> Any:
        auth_service = getattr(self._app.state, "auth_service", None)
        if not isinstance(auth_service, AuthService):
            raise RuntimeError("AuthService is not initialized on application state")
        return await auth_service.verify_agent_token(token)


class ForkTradersASGIApp:
    """Combined Socket.IO + FastAPI ASGI app exposing `.state` and FastAPI attributes."""

    def __init__(
        self,
        *,
        socketio_app: socketio.ASGIApp,
        fastapi_app: FastAPI,
        sio: socketio.AsyncServer,
    ) -> None:
        self.socketio_app = socketio_app
        self.fastapi_app = fastapi_app
        self.sio = sio

    @property
    def state(self) -> Any:
        return self.fastapi_app.state

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self.socketio_app(scope, receive, send)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.fastapi_app, name)


def _resolve_sim_bundle(
    settings: AppSettings,
    db: AsyncSurreal,
    explicit_bundle: SimulationBundle | None,
) -> SimulationBundle:
    if explicit_bundle is not None:
        return explicit_bundle
    registry = SimulationRegistry()
    register_default_profile(registry)
    return registry.build(settings, SimulationContext(db=db))


def _wire_app_state(
    app: FastAPI,
    settings: AppSettings,
    db: AsyncSurreal,
    bundle: SimulationBundle,
) -> None:
    auth_service = AuthService(settings, db)
    rate_limiter = getattr(app.state, "rate_limiter", None)
    if not isinstance(rate_limiter, RateLimiter):
        rate_limiter = RateLimiter(
            burst=settings.rate_limit_burst,
            rate_per_second=settings.rate_limit_per_second,
        )
    departure_publisher = getattr(app.state, "departure_publisher", None)

    survey_signer = SurveySigner(settings)

    app.state.settings = settings
    app.state.db = db
    app.state.sim_bundle = bundle
    app.state.auth_service = auth_service
    app.state.rate_limiter = rate_limiter
    app.state.survey_signer = survey_signer
    app.state.status_service = StatusService(db, bundle.universe)
    app.state.agent_service = AgentService(db, auth_service, bundle.onboarding)
    app.state.system_service = SystemService(db)
    app.state.market_service = MarketService(db, bundle.market)
    app.state.shipyard_service = ShipyardService(db, bundle.shipyard)
    app.state.contract_service = ContractService(db, bundle.contracts)
    app.state.fleet_nav_service = FleetNavService(
        db,
        bundle.navigation,
        bundle.market,
        departure_publisher,
        exploration=bundle.exploration,
    )
    app.state.fleet_cargo_service = FleetCargoService(db, bundle.market)
    app.state.fleet_shipyard_service = FleetShipyardService(db, bundle.shipyard)
    app.state.fleet_resources_service = FleetResourcesService(
        db,
        bundle.extraction,
        survey_signer,
    )
    app.state.fleet_scan_service = FleetScanService(db, bundle.exploration)


async def _ensure_bootstrapped(db: AsyncSurreal, bundle: SimulationBundle) -> None:
    await apply_schema(db)
    existing = await ServerRepository(db).get_server_state()
    if existing is None or "reset_id" not in existing:
        await perform_universe_reset(db, bundle.universe)


@asynccontextmanager
async def _run_market_worker_if_enabled(
    app_instance: FastAPI,
    settings: AppSettings,
    db: AsyncSurreal,
    bundle: SimulationBundle,
) -> AsyncIterator[None]:
    if not settings.market_worker_enabled:
        app_instance.state.market_worker_task = None
        app_instance.state.market_worker_stop_event = None
        yield
        return

    stop_event = asyncio.Event()
    task = asyncio.create_task(
        market_evolution_loop(
            db,
            bundle,
            interval_seconds=settings.market_worker_interval_seconds,
            stop_event=stop_event,
        ),
        name="forktraders-market-evolution-worker",
    )
    app_instance.state.market_worker_stop_event = stop_event
    app_instance.state.market_worker_task = task
    try:
        yield
    finally:
        stop_event.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        app_instance.state.market_worker_task = None
        app_instance.state.market_worker_stop_event = None


def create_app(
    settings: AppSettings | None = None,
    sim_bundle: SimulationBundle | None = None,
    *,
    db: AsyncSurreal | None = None,
    auto_bootstrap: bool = True,
) -> ForkTradersASGIApp:
    """Create and configure the ForkTraders ASGI app (FastAPI `/v2` + Socket.IO `/v2/my/socket.io`)."""
    resolved_settings = settings or AppSettings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        injected_db: AsyncSurreal | None = db or getattr(app_instance.state, "db", None)
        if injected_db is not None:
            bundle = _resolve_sim_bundle(resolved_settings, injected_db, sim_bundle)
            _wire_app_state(app_instance, resolved_settings, injected_db, bundle)
            if auto_bootstrap:
                await _ensure_bootstrapped(injected_db, bundle)
            async with _run_market_worker_if_enabled(
                app_instance, resolved_settings, injected_db, bundle
            ):
                yield
            return

        async with open_surreal(resolved_settings) as managed_db:
            bundle = _resolve_sim_bundle(resolved_settings, managed_db, sim_bundle)
            _wire_app_state(app_instance, resolved_settings, managed_db, bundle)
            if auto_bootstrap:
                await _ensure_bootstrapped(managed_db, bundle)
            async with _run_market_worker_if_enabled(
                app_instance, resolved_settings, managed_db, bundle
            ):
                yield

    fastapi_app = FastAPI(
        title="ForkTraders API",
        version="2.3.0",
        description="SpaceTraders API v2.3.0 compatible server",
        lifespan=lifespan,
    )
    sio = create_socketio_server(_AppAuthServiceProxy(fastapi_app))  # type: ignore[arg-type]
    departure_publisher = SocketIODeparturePublisher(sio)

    fastapi_app.state.settings = resolved_settings
    fastapi_app.state.sio = sio
    fastapi_app.state.departure_publisher = departure_publisher
    fastapi_app.state.rate_limiter = RateLimiter(
        burst=resolved_settings.rate_limit_burst,
        rate_per_second=resolved_settings.rate_limit_per_second,
    )
    if db is not None:
        bundle = _resolve_sim_bundle(resolved_settings, db, sim_bundle)
        _wire_app_state(fastapi_app, resolved_settings, db, bundle)
    elif sim_bundle is not None:
        fastapi_app.state.sim_bundle = sim_bundle

    register_exception_handlers(fastapi_app)
    fastapi_app.include_router(build_v2_router())

    socketio_asgi_app = create_socketio_asgi_app(
        sio,
        other_asgi_app=fastapi_app,
        socketio_path="v2/my/socket.io",
    )
    return ForkTradersASGIApp(
        socketio_app=socketio_asgi_app,
        fastapi_app=fastapi_app,
        sio=sio,
    )


app = create_app()
