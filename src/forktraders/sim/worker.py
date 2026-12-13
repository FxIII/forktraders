"""Optional background market and shipyard evolution worker."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import logging

from surrealdb import AsyncSurreal

from forktraders.db.client import record_id
from forktraders.db.repositories.base import all_rows
from forktraders.db.repositories.market_repo import MarketRepository
from forktraders.db.repositories.shipyard_repo import ShipyardRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.schemas.world import Waypoint
from forktraders.services.market_service import MarketService
from forktraders.services.shipyard_service import ShipyardService
from forktraders.sim.registry import SimulationBundle

logger = logging.getLogger(__name__)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class MarketEvolutionSummary:
    """Counts and timestamp produced by a single `run_market_evolution_once` sweep."""

    markets_checked: int
    markets_evolved: int
    shipyards_checked: int
    shipyards_evolved: int
    last_market_update: datetime


async def run_market_evolution_once(
    db: AsyncSurreal,
    bundle: SimulationBundle,
    *,
    evolution_interval_seconds: float = 300.0,
    shipyard_evolution_interval_seconds: float | None = None,
    now: datetime | None = None,
) -> MarketEvolutionSummary:
    """Evolve all stale markets and shipyards once and update `server_state.last_market_update`."""
    current_time = _ensure_utc(now if now is not None else datetime.now(UTC))
    resolved_shipyard_interval = (
        shipyard_evolution_interval_seconds
        if shipyard_evolution_interval_seconds is not None
        else evolution_interval_seconds
    )

    universe_repo = UniverseRepository(db)
    market_service = MarketService(
        db,
        bundle.market,
        evolution_interval_seconds=evolution_interval_seconds,
    )
    shipyard_service = ShipyardService(
        db,
        bundle.shipyard,
        evolution_interval_seconds=resolved_shipyard_interval,
    )

    res = await db.query(
        """
        SELECT * FROM market ORDER BY symbol ASC;
        SELECT * FROM shipyard ORDER BY symbol ASC;
        """
    )
    market_rows = all_rows(res, 0)
    shipyard_rows = all_rows(res, 1)

    waypoint_cache: dict[str, Waypoint | None] = {}

    async def _get_waypoint(symbol: str) -> Waypoint | None:
        if symbol not in waypoint_cache:
            waypoint_cache[symbol] = await universe_repo.get_waypoint_raw(symbol)
        return waypoint_cache[symbol]

    markets_checked = 0
    markets_evolved = 0
    for row in market_rows:
        record = MarketRepository.row_to_record(row)
        waypoint = await _get_waypoint(record.symbol)
        if waypoint is None:
            continue
        markets_checked += 1
        updated = await market_service.ensure_market_evolved(
            waypoint,
            record,
            now=current_time,
        )
        if updated.version > record.version:
            markets_evolved += 1

    shipyards_checked = 0
    shipyards_evolved = 0
    for row in shipyard_rows:
        record = ShipyardRepository._row_to_shipyard_record(row)
        waypoint = await _get_waypoint(record.shipyard.symbol)
        if waypoint is None:
            continue
        shipyards_checked += 1
        updated = await shipyard_service.ensure_shipyard_evolved(
            waypoint,
            record,
            now=current_time,
        )
        if updated.version > record.version:
            shipyards_evolved += 1

    await db.query(
        "UPDATE $server_state_id SET last_market_update = $now_iso;",
        {
            "server_state_id": record_id("server_state", "active"),
            "now_iso": current_time.isoformat(),
        },
    )

    return MarketEvolutionSummary(
        markets_checked=markets_checked,
        markets_evolved=markets_evolved,
        shipyards_checked=shipyards_checked,
        shipyards_evolved=shipyards_evolved,
        last_market_update=current_time,
    )


async def market_evolution_loop(
    db: AsyncSurreal,
    bundle: SimulationBundle,
    interval_seconds: float = 60.0,
    stop_event: asyncio.Event | None = None,
    *,
    evolution_interval_seconds: float | None = None,
) -> None:
    """Periodically run `run_market_evolution_once` until cancelled or `stop_event` is set."""
    poll_interval = max(0.001, float(interval_seconds))
    resolved_evolution_interval = (
        evolution_interval_seconds if evolution_interval_seconds is not None else poll_interval
    )

    while stop_event is None or not stop_event.is_set():
        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=poll_interval)
                break
            except TimeoutError:
                pass
        else:
            await asyncio.sleep(poll_interval)

        if stop_event is not None and stop_event.is_set():
            break

        try:
            await run_market_evolution_once(
                db,
                bundle,
                evolution_interval_seconds=resolved_evolution_interval,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Market evolution worker tick failed")
