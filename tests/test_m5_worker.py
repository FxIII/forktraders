"""Tests for the optional background market/shipyard evolution worker (M5)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.repositories.base import all_rows
from forktraders.db.repositories.market_repo import MarketRepository
from forktraders.db.repositories.server_repo import ServerRepository
from forktraders.db.repositories.shipyard_repo import ShipyardRepository
from forktraders.main import create_app
from forktraders.services.status_service import StatusService, perform_universe_reset
from forktraders.sim.default.profile import register_default_profile
from forktraders.sim.registry import SimulationBundle, SimulationContext, SimulationRegistry
from forktraders.sim.worker import market_evolution_loop, run_market_evolution_once


def _build_default_bundle(db: AsyncSurreal, settings: AppSettings) -> SimulationBundle:
    registry = SimulationRegistry()
    register_default_profile(registry)
    return registry.build(settings, SimulationContext(db=db))


def test_config_market_worker_defaults_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = AppSettings()
    assert defaults.market_worker_enabled is False
    assert defaults.market_worker_interval_seconds == 60.0

    monkeypatch.setenv("ST_MARKET_WORKER_ENABLED", "true")
    monkeypatch.setenv("ST_MARKET_WORKER_INTERVAL_SECONDS", "15.5")
    overridden = AppSettings()
    assert overridden.market_worker_enabled is True
    assert overridden.market_worker_interval_seconds == 15.5


async def test_run_market_evolution_once_updates_markets_shipyards_and_status(
    surreal_db: AsyncSurreal,
    test_settings: AppSettings,
) -> None:
    bundle = _build_default_bundle(surreal_db, test_settings)
    t0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    await perform_universe_reset(surreal_db, bundle.universe, reset_id="worker-test", now=t0)

    res = await surreal_db.query(
        """
        SELECT symbol, version, last_updated_at FROM market ORDER BY symbol ASC;
        SELECT symbol, version, last_updated_at FROM shipyard ORDER BY symbol ASC;
        """
    )
    initial_markets = all_rows(res, 0)
    initial_shipyards = all_rows(res, 1)
    assert len(initial_markets) > 0
    assert len(initial_shipyards) > 0

    # Before the evolution interval elapses, nothing should evolve
    t_early = t0 + timedelta(seconds=10)
    early_summary = await run_market_evolution_once(
        surreal_db,
        bundle,
        evolution_interval_seconds=60.0,
        now=t_early,
    )
    assert early_summary.markets_checked == len(initial_markets)
    assert early_summary.markets_evolved == 0
    assert early_summary.shipyards_checked == len(initial_shipyards)
    assert early_summary.shipyards_evolved == 0
    assert early_summary.last_market_update == t_early

    # After the evolution interval elapses, all markets & shipyards evolve
    t_stale = t0 + timedelta(seconds=120)
    evolved_summary = await run_market_evolution_once(
        surreal_db,
        bundle,
        evolution_interval_seconds=60.0,
        now=t_stale,
    )
    assert evolved_summary.markets_checked == len(initial_markets)
    assert evolved_summary.markets_evolved == len(initial_markets)
    assert evolved_summary.shipyards_checked == len(initial_shipyards)
    assert evolved_summary.shipyards_evolved == len(initial_shipyards)
    assert evolved_summary.last_market_update == t_stale

    market_repo = MarketRepository(surreal_db)
    for row in initial_markets:
        updated_market = await market_repo.get_market_record(str(row["symbol"]))
        assert updated_market is not None
        assert updated_market.version == int(row["version"]) + 1
        assert updated_market.last_updated_at == t_stale

    shipyard_repo = ShipyardRepository(surreal_db)
    for row in initial_shipyards:
        updated_shipyard = await shipyard_repo.get_shipyard_record(
            str(row["symbol"]),
            include_transactions=False,
        )
        assert updated_shipyard is not None
        assert updated_shipyard.version == int(row["version"]) + 1
        assert updated_shipyard.last_updated_at == t_stale

    # server_state.last_market_update and GET /v2/ health.lastMarketUpdate reflect t_stale
    state = await ServerRepository(surreal_db).get_server_state()
    assert state is not None
    assert state["last_market_update"] == t_stale.isoformat()

    status = await StatusService(surreal_db, bundle.universe).get_status()
    assert status["health"]["lastMarketUpdate"] == t_stale.isoformat()

    # Re-running at the same timestamp is idempotent
    repeat_summary = await run_market_evolution_once(
        surreal_db,
        bundle,
        evolution_interval_seconds=60.0,
        now=t_stale,
    )
    assert repeat_summary.markets_evolved == 0
    assert repeat_summary.shipyards_evolved == 0


async def test_market_evolution_loop_runs_and_stops_via_stop_event(
    surreal_db: AsyncSurreal,
    test_settings: AppSettings,
) -> None:
    bundle = _build_default_bundle(surreal_db, test_settings)
    t_old = datetime.now(UTC) - timedelta(hours=1)
    await perform_universe_reset(surreal_db, bundle.universe, reset_id="loop-test", now=t_old)

    stop_event = asyncio.Event()
    task = asyncio.create_task(
        market_evolution_loop(
            surreal_db,
            bundle,
            interval_seconds=0.02,
            stop_event=stop_event,
        )
    )

    try:
        # Wait until at least one sweep updates last_market_update past t_old
        server_repo = ServerRepository(surreal_db)
        updated = False
        for _ in range(50):
            await asyncio.sleep(0.02)
            state = await server_repo.get_server_state()
            if state is not None and state["last_market_update"] != t_old.isoformat():
                updated = True
                break
        assert updated, "Expected market_evolution_loop to update last_market_update"
    finally:
        stop_event.set()
        await asyncio.wait_for(task, timeout=2.0)

    assert task.done()
    assert not task.cancelled()


async def test_lifespan_worker_disabled_by_default() -> None:
    settings = AppSettings(
        surreal_url="mem://",
        surreal_ns="test",
        surreal_db="worker_disabled",
    )
    app = create_app(settings=settings)
    async with app.fastapi_app.router.lifespan_context(app.fastapi_app):
        assert app.state.market_worker_task is None
        assert app.state.market_worker_stop_event is None


async def test_lifespan_starts_and_cleanly_stops_market_worker_managed_db() -> None:
    settings = AppSettings(
        surreal_url="mem://",
        surreal_ns="test",
        surreal_db="worker_enabled",
        market_worker_enabled=True,
        market_worker_interval_seconds=0.02,
    )
    app = create_app(settings=settings)

    worker_task: asyncio.Task[None] | None = None
    async with app.fastapi_app.router.lifespan_context(app.fastapi_app):
        worker_task = app.state.market_worker_task
        assert isinstance(worker_task, asyncio.Task)
        assert not worker_task.done()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp1 = await client.get("/v2/")
            assert resp1.status_code == 200
            initial_update = resp1.json()["health"]["lastMarketUpdate"]

            # Wait briefly for a worker tick to advance lastMarketUpdate
            latest_update = initial_update
            for _ in range(50):
                await asyncio.sleep(0.02)
                resp2 = await client.get("/v2/")
                assert resp2.status_code == 200
                latest_update = resp2.json()["health"]["lastMarketUpdate"]
                if latest_update != initial_update:
                    break
            assert latest_update != initial_update

    assert worker_task is not None
    assert worker_task.done()
    assert app.state.market_worker_task is None
    assert app.state.market_worker_stop_event is None


async def test_lifespan_starts_and_cleanly_stops_market_worker_injected_db(
    surreal_db: AsyncSurreal,
) -> None:
    settings = AppSettings(
        surreal_url="mem://",
        surreal_ns="test",
        surreal_db="worker_injected",
        market_worker_enabled=True,
        market_worker_interval_seconds=60.0,
    )
    app = create_app(settings=settings, db=surreal_db)

    worker_task: asyncio.Task[None] | None = None
    async with app.fastapi_app.router.lifespan_context(app.fastapi_app):
        worker_task = app.state.market_worker_task
        assert isinstance(worker_task, asyncio.Task)
        assert not worker_task.done()

    assert worker_task is not None
    assert worker_task.done()
    assert app.state.market_worker_task is None
