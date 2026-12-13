"""System, waypoint, fog-of-war (`UNCHARTED`), visited_system, jump gate, and construction service."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from surrealdb import AsyncSurreal

from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.enums import TradeSymbol, WaypointTraitSymbol, WaypointType
from forktraders.schemas.fleet import ShipCargo
from forktraders.schemas.world import (
    Construction,
    JumpGate,
    System,
    Waypoint,
    WaypointTrait,
)
from forktraders.services.reconciliation import reconcile_ship_arrival


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)

UNCHARTED_TRAIT = WaypointTrait(
    symbol=WaypointTraitSymbol.UNCHARTED,
    name="Uncharted",
    description="An unexplored region with unknown features and hazards.",
)


def apply_waypoint_fog_of_war(waypoint: Waypoint) -> Waypoint:
    """Replace real traits with `[UNCHARTED]` when `waypoint.chart is None`."""
    if waypoint.chart is not None:
        return waypoint
    return waypoint.model_copy(update={"traits": [UNCHARTED_TRAIT]})


class SystemService:
    """Application service enforcing SpaceTraders system & waypoint fog-of-war rules."""

    def __init__(
        self,
        db: AsyncSurreal,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._clock = clock or (lambda: datetime.now(UTC))
        self._universe_repo = UniverseRepository(db)
        self._ship_repo = ShipRepository(db)

    async def list_systems(self, page: int, limit: int) -> tuple[list[System], int]:
        return await self._universe_repo.list_systems(page=page, limit=limit)

    async def get_system(
        self,
        system_symbol: str,
        *,
        agent_symbol: str | None = None,
        now: datetime | None = None,
    ) -> System:
        row = await self._universe_repo.get_system_row(system_symbol)
        if row is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"System {system_symbol!r} not found.",
                status_code=404,
            )

        has_charted = bool(row.get("has_charted_waypoint", False))
        if not has_charted:
            can_access = False
            if agent_symbol is not None:
                can_access = await self._universe_repo.has_agent_visited_or_arrived_in_system(
                    agent_symbol=agent_symbol,
                    system_symbol=system_symbol,
                    now=now,
                )
            if not can_access:
                raise AppError(
                    ErrorCode.WAYPOINT_NO_ACCESS,
                    f"System {system_symbol!r} has not been charted or visited.",
                    status_code=400,
                )

        return self._universe_repo._to_system(row)

    async def list_waypoints(
        self,
        system_symbol: str,
        *,
        page: int,
        limit: int,
        waypoint_type: WaypointType | None = None,
        traits: Sequence[WaypointTraitSymbol] | None = None,
    ) -> tuple[list[Waypoint], int]:
        sys_row = await self._universe_repo.get_system_row(system_symbol)
        if sys_row is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"System {system_symbol!r} not found.",
                status_code=404,
            )

        raw_waypoints = await self._universe_repo.list_system_waypoints_raw(
            system_symbol=system_symbol,
            waypoint_type=waypoint_type.value if waypoint_type is not None else None,
        )

        # Apply fog-of-war BEFORE filtering by traits so uncharted waypoints
        # match `?traits=UNCHARTED` and never leak hidden real traits.
        projected = [apply_waypoint_fog_of_war(wp) for wp in raw_waypoints]

        if traits:
            required = set(traits)
            projected = [
                wp
                for wp in projected
                if required.issubset({t.symbol for t in wp.traits})
            ]

        total = len(projected)
        start = (page - 1) * limit
        end = start + limit
        return projected[start:end], total

    async def get_waypoint(self, system_symbol: str, waypoint_symbol: str) -> Waypoint:
        wp = await self._universe_repo.get_waypoint_raw(waypoint_symbol)
        if wp is None or wp.systemSymbol != system_symbol:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {waypoint_symbol!r} not found in system {system_symbol!r}.",
                status_code=404,
            )
        return apply_waypoint_fog_of_war(wp)

    async def get_jump_gate(self, system_symbol: str, waypoint_symbol: str) -> JumpGate:
        wp = await self._universe_repo.get_waypoint_raw(waypoint_symbol)
        if wp is None or wp.systemSymbol != system_symbol:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {waypoint_symbol!r} not found in system {system_symbol!r}.",
                status_code=404,
            )
        if wp.type != WaypointType.JUMP_GATE:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Waypoint {waypoint_symbol!r} is not a JUMP_GATE.",
                status_code=400,
            )
        return await self._universe_repo.get_jump_gate(waypoint_symbol)

    async def get_construction(self, system_symbol: str, waypoint_symbol: str) -> Construction:
        wp = await self._universe_repo.get_waypoint_raw(waypoint_symbol)
        if wp is None or wp.systemSymbol != system_symbol:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {waypoint_symbol!r} not found in system {system_symbol!r}.",
                status_code=404,
            )
        if not wp.isUnderConstruction:
            construction = await self._universe_repo.get_construction(waypoint_symbol)
            if construction is None:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Waypoint {waypoint_symbol!r} is not under construction.",
                    status_code=400,
                )
            return construction

        construction = await self._universe_repo.get_construction(waypoint_symbol)
        if construction is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Construction record not found for waypoint {waypoint_symbol!r}.",
                status_code=404,
            )
        return construction

    async def supply_construction(
        self,
        agent_symbol: str,
        system_symbol: str,
        waypoint_symbol: str,
        ship_symbol: str,
        trade_symbol: TradeSymbol | str,
        units: int,
        *,
        now: datetime | None = None,
    ) -> tuple[Construction, ShipCargo]:
        """Supply cargo from `ship_symbol` to a construction site, reconciling arrival first."""
        current_time = _ensure_utc(now if now is not None else self._clock())

        wp = await self._universe_repo.get_waypoint_raw(waypoint_symbol)
        if wp is None or wp.systemSymbol != system_symbol:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {waypoint_symbol!r} not found in system {system_symbol!r}.",
                status_code=404,
            )

        ship_rec = await self._ship_repo.get_agent_ship_record(
            agent_symbol,
            ship_symbol,
            now=current_time,
        )
        if ship_rec is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {ship_symbol!r} not found for agent {agent_symbol!r}.",
                status_code=404,
            )
        await reconcile_ship_arrival(self._ship_repo, ship_rec, now=current_time)

        return await self._universe_repo.execute_construction_supply_occ(
            waypoint_symbol=waypoint_symbol,
            ship_symbol=ship_symbol,
            trade_symbol=trade_symbol,
            units=units,
            agent_symbol=agent_symbol,
        )
