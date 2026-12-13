"""Market visibility (fog-of-war + lazy arrival), lazy evolution, and supply-chain service."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from surrealdb import AsyncSurreal

from forktraders.db.repositories.base import OCCConflictError
from forktraders.db.repositories.market_repo import MarketRecord, MarketRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import MarketSimulator
from forktraders.schemas.enums import WaypointTraitSymbol
from forktraders.schemas.world import Market, Waypoint


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class MarketService:
    """Application service for `/v2/market/supply-chain` and `/v2/systems/.../market`."""

    def __init__(
        self,
        db: AsyncSurreal,
        market: MarketSimulator,
        *,
        evolution_interval_seconds: float = 300.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._market_repo = MarketRepository(db)
        self._universe_repo = UniverseRepository(db)
        self._market = market
        self._evolution_interval_seconds = max(0.0, float(evolution_interval_seconds))
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self, now: datetime | None) -> datetime:
        return _ensure_utc(now if now is not None else self._clock())

    async def get_supply_chain(self) -> dict[str, list[str]]:
        """Return the global `exportToImportMap` supply-chain graph."""
        return await self._market_repo.get_supply_chain()

    async def ensure_market_evolved(
        self,
        waypoint: Waypoint,
        market_record: MarketRecord | None = None,
        *,
        now: datetime | None = None,
        max_retries: int = 3,
    ) -> MarketRecord:
        """Lazily evolve a stale market via `MarketSimulator.evolve_market` with OCC retry.

        Passes both `recent_transactions` since `last_updated_at` and local `construction`
        (if any) to `MarketSimulator.evolve_market`. If a concurrent request already evolved
        or mutated the market, re-reads and converges cleanly.
        """
        current_time = self._now(now)
        current = market_record
        if current is None:
            current = await self._market_repo.get_market_record(waypoint.symbol)
            if current is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Market at waypoint {waypoint.symbol!r} not found.",
                    status_code=404,
                )

        if self._evolution_interval_seconds <= 0.0:
            return current

        for _ in range(max_retries + 1):
            elapsed = (current_time - _ensure_utc(current.last_updated_at)).total_seconds()
            if elapsed < self._evolution_interval_seconds:
                return current

            construction = await self._universe_repo.get_construction(waypoint.symbol)
            recent_transactions = await self._market_repo.get_recent_transactions(
                waypoint.symbol,
                since=current.last_updated_at,
                limit=100,
            )
            evolved_goods = await self._market.evolve_market(
                waypoint,
                current.trade_goods,
                recent_transactions,
                construction,
                current.last_updated_at,
                current_time,
            )
            try:
                return await self._market_repo.update_market_evolution_occ(
                    waypoint.symbol,
                    expected_version=current.version,
                    new_trade_goods=evolved_goods,
                    expected_last_updated_at=current.last_updated_at,
                    now=current_time,
                )
            except OCCConflictError:
                fresh = await self._market_repo.get_market_record(waypoint.symbol)
                if fresh is None:
                    raise AppError(
                        ErrorCode.NOT_FOUND,
                        f"Market at waypoint {waypoint.symbol!r} not found.",
                        status_code=404,
                    )
                current = fresh

        return current

    async def get_market(
        self,
        system_symbol: str,
        waypoint_symbol: str,
        *,
        agent_symbol: str | None = None,
        now: datetime | None = None,
    ) -> Market:
        """Fetch a waypoint's `Market`, applying lazy evolution and ship-presence fog-of-war."""
        current_time = self._now(now)
        sys_sym = system_symbol.strip().upper()
        wp_sym = waypoint_symbol.strip().upper()

        wp = await self._universe_repo.get_waypoint_raw(wp_sym)
        if wp is None or wp.systemSymbol != sys_sym:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {wp_sym!r} not found in system {sys_sym!r}.",
                status_code=404,
            )

        if not any(t.symbol == WaypointTraitSymbol.MARKETPLACE for t in wp.traits):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Waypoint {wp_sym!r} does not have a MARKETPLACE.",
                status_code=400,
            )

        record = await self._market_repo.get_market_record(wp_sym)
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Market at waypoint {wp_sym!r} not found.",
                status_code=404,
            )

        record = await self.ensure_market_evolved(wp, record, now=current_time)

        normalized_agent = agent_symbol.strip().upper() if agent_symbol else ""
        show_details = (
            await self._market_repo.has_agent_ship_present(
                normalized_agent,
                wp_sym,
                now=current_time,
            )
            if normalized_agent
            else False
        )
        if not show_details:
            return record.to_market(include_details=False)

        transactions = await self._market_repo.get_recent_transactions(wp_sym, limit=20)
        return record.to_market(include_details=True, transactions=transactions)
