"""Shipyard visibility (fog-of-war + lazy arrival) and lazy evolution service."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from surrealdb import AsyncSurreal

from forktraders.db.repositories.base import OCCConflictError
from forktraders.db.repositories.shipyard_repo import ShipyardRecord, ShipyardRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ShipyardSimulator
from forktraders.schemas.enums import WaypointTraitSymbol
from forktraders.schemas.world import Shipyard, Waypoint


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ShipyardService:
    """Application service for `/v2/systems/{systemSymbol}/waypoints/{waypointSymbol}/shipyard`."""

    def __init__(
        self,
        db: AsyncSurreal,
        shipyard: ShipyardSimulator,
        *,
        evolution_interval_seconds: float = 600.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._shipyard_repo = ShipyardRepository(db)
        self._universe_repo = UniverseRepository(db)
        self._shipyard = shipyard
        self._evolution_interval_seconds = max(0.0, float(evolution_interval_seconds))
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self, now: datetime | None) -> datetime:
        return _ensure_utc(now if now is not None else self._clock())

    async def ensure_shipyard_evolved(
        self,
        waypoint: Waypoint,
        shipyard_record: ShipyardRecord | None = None,
        *,
        now: datetime | None = None,
        max_retries: int = 3,
    ) -> ShipyardRecord:
        """Lazily evolve a stale shipyard via `ShipyardSimulator.evolve_shipyard` with OCC retry."""
        current_time = self._now(now)
        current = shipyard_record
        if current is None:
            current = await self._shipyard_repo.get_shipyard_record(
                waypoint.symbol,
                include_transactions=False,
                now=current_time,
            )
            if current is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Shipyard at waypoint {waypoint.symbol!r} not found.",
                    status_code=404,
                )

        if self._evolution_interval_seconds <= 0.0:
            return current

        for _ in range(max_retries + 1):
            elapsed = (current_time - _ensure_utc(current.last_updated_at)).total_seconds()
            if elapsed < self._evolution_interval_seconds:
                return current

            recent_transactions = await self._shipyard_repo.get_recent_transactions(
                waypoint.symbol,
                since=current.last_updated_at,
                limit=100,
            )
            evolved_ships = await self._shipyard.evolve_shipyard(
                waypoint,
                list(current.shipyard.ships or []),
                recent_transactions,
                current.last_updated_at,
                current_time,
            )
            try:
                return await self._shipyard_repo.update_shipyard_evolution_occ(
                    waypoint.symbol,
                    expected_version=current.version,
                    new_ships=evolved_ships,
                    expected_last_updated_at=current.last_updated_at,
                    now=current_time,
                )
            except OCCConflictError:
                fresh = await self._shipyard_repo.get_shipyard_record(
                    waypoint.symbol,
                    include_transactions=False,
                    now=current_time,
                )
                if fresh is None:
                    raise AppError(
                        ErrorCode.NOT_FOUND,
                        f"Shipyard at waypoint {waypoint.symbol!r} not found.",
                        status_code=404,
                    )
                current = fresh

        return current

    async def get_shipyard(
        self,
        system_symbol: str,
        waypoint_symbol: str,
        *,
        agent_symbol: str | None = None,
        now: datetime | None = None,
    ) -> Shipyard:
        """Fetch a waypoint's `Shipyard`, applying lazy evolution and ship-presence fog-of-war."""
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

        if not any(t.symbol == WaypointTraitSymbol.SHIPYARD for t in wp.traits):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Waypoint {wp_sym!r} does not have a SHIPYARD.",
                status_code=400,
            )

        record = await self._shipyard_repo.get_shipyard_record(
            wp_sym,
            include_transactions=False,
            now=current_time,
        )
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Shipyard at waypoint {wp_sym!r} not found.",
                status_code=404,
            )

        record = await self.ensure_shipyard_evolved(wp, record, now=current_time)

        normalized_agent = agent_symbol.strip().upper() if agent_symbol else ""
        show_details = (
            await self._shipyard_repo.has_agent_ship_present(
                normalized_agent,
                wp_sym,
                now=current_time,
            )
            if normalized_agent
            else False
        )
        if not show_details:
            return Shipyard(
                symbol=record.shipyard.symbol,
                shipTypes=record.shipyard.shipTypes,
                ships=None,
                transactions=None,
                modificationsFee=record.shipyard.modificationsFee,
            )

        transactions = await self._shipyard_repo.get_recent_transactions(wp_sym, limit=20)
        return Shipyard(
            symbol=record.shipyard.symbol,
            shipTypes=record.shipyard.shipTypes,
            ships=list(record.shipyard.ships or []),
            transactions=transactions,
            modificationsFee=record.shipyard.modificationsFee,
        )
