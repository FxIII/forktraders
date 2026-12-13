"""Fleet navigation service: state machine, lazy reconciliation, transit, warp, jump, and cooldown."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from surrealdb import AsyncSurreal

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import run_occ_transaction
from forktraders.db.repositories.ship_repo import (
    JumpAntimatterPurchase,
    ShipRecord,
    ShipRepository,
)
from forktraders.db.repositories.survey_repo import SurveyRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import (
    ComponentWear,
    ExplorationSimulator,
    MarketSimulator,
    MarketTradeKind,
    NavigationSimulator,
    TradeQuote,
    TransitEndpoint,
)
from forktraders.schemas.agent import Agent
from forktraders.schemas.enums import (
    MarketTransactionType,
    ShipNavFlightMode,
    ShipNavStatus,
    TradeSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipConditionEvent,
    ShipEngine,
    ShipFrame,
    ShipFuel,
    ShipFuelConsumed,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipReactor,
)
from forktraders.schemas.transactions import ChartTransaction, MarketTransaction
from forktraders.schemas.world import Chart, MarketTradeGood, Waypoint
from forktraders.services.reconciliation import (
    active_cooldown_or_none,
    reconcile_ship_arrival,
    reconcile_ships_arrival,
)


@runtime_checkable
class DeparturePublisher(Protocol):
    """Structural protocol for publishing post-commit ship departure events."""

    async def publish_departure(
        self,
        system_symbol: str,
        payload: dict[str, Any],
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class TransitResult:
    """Result of navigate, warp, or in-transit nav patch."""

    nav: ShipNav
    fuel: ShipFuel
    events: list[ShipConditionEvent]


@dataclass(frozen=True, slots=True)
class JumpResult:
    """Result of a Jump Gate jump."""

    nav: ShipNav
    cooldown: Cooldown
    transaction: MarketTransaction
    agent: Agent


@dataclass(frozen=True, slots=True)
class ChartResult:
    """Result of charting an uncharted waypoint."""

    chart: Chart
    waypoint: Waypoint
    transaction: ChartTransaction
    agent: Agent


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clamp_unit(value: float) -> float:
    return max(0.0, min(1.0, round(value, 6)))


def _to_route_waypoint(waypoint: Waypoint) -> ShipNavRouteWaypoint:
    return ShipNavRouteWaypoint(
        symbol=waypoint.symbol,
        type=waypoint.type,
        systemSymbol=waypoint.systemSymbol,
        x=waypoint.x,
        y=waypoint.y,
    )


def _apply_wear(
    ship: Ship,
    wear: ComponentWear,
) -> tuple[ShipFrame | None, ShipReactor | None, ShipEngine | None]:
    new_frame: ShipFrame | None = None
    if wear.frame_condition_delta != 0.0 or wear.frame_integrity_delta != 0.0:
        new_frame = ship.frame.model_copy(
            update={
                "condition": _clamp_unit(ship.frame.condition + wear.frame_condition_delta),
                "integrity": _clamp_unit(ship.frame.integrity + wear.frame_integrity_delta),
            }
        )

    new_reactor: ShipReactor | None = None
    if wear.reactor_condition_delta != 0.0 or wear.reactor_integrity_delta != 0.0:
        new_reactor = ship.reactor.model_copy(
            update={
                "condition": _clamp_unit(ship.reactor.condition + wear.reactor_condition_delta),
                "integrity": _clamp_unit(ship.reactor.integrity + wear.reactor_integrity_delta),
            }
        )

    new_engine: ShipEngine | None = None
    if wear.engine_condition_delta != 0.0 or wear.engine_integrity_delta != 0.0:
        new_engine = ship.engine.model_copy(
            update={
                "condition": _clamp_unit(ship.engine.condition + wear.engine_condition_delta),
                "integrity": _clamp_unit(ship.engine.integrity + wear.engine_integrity_delta),
            }
        )

    return new_frame, new_reactor, new_engine


class FleetNavService:
    """Application service for `/v2/my/ships*` navigation, state transitions, and cooldowns."""

    def __init__(
        self,
        db: AsyncSurreal,
        navigation: NavigationSimulator,
        market: MarketSimulator | None = None,
        publisher: DeparturePublisher | None = None,
        exploration: ExplorationSimulator | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._ship_repo = ShipRepository(db)
        self._universe_repo = UniverseRepository(db)
        self._agent_repo = AgentRepository(db)
        self._survey_repo = SurveyRepository(db)
        self._navigation = navigation
        self._market = market
        self._publisher = publisher
        self._exploration = exploration
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self, now: datetime | None) -> datetime:
        return _ensure_utc(now if now is not None else self._clock())

    async def _get_reconciled_ship_record(
        self,
        agent_symbol: str,
        ship_symbol: str,
        now: datetime,
    ) -> ShipRecord:
        normalized_ship = ship_symbol.strip().upper()
        record = await self._ship_repo.get_agent_ship_record(
            agent_symbol,
            normalized_ship,
            now=now,
        )
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {normalized_ship!r} not found.",
                status_code=404,
            )
        return await reconcile_ship_arrival(self._ship_repo, record, now=now)

    async def _publish_departure(
        self,
        *,
        origin_system: str,
        ship_symbol: str,
        nav: ShipNav,
    ) -> None:
        if self._publisher is None:
            return
        payload = {
            "shipSymbol": ship_symbol,
            "systemSymbol": origin_system,
            "nav": nav.model_dump(mode="json", exclude_none=True),
        }
        await self._publisher.publish_departure(origin_system, payload)

    async def _quote_antimatter_purchase(
        self,
        origin_wp: Waypoint,
        good: MarketTradeGood,
        now: datetime,
    ) -> TradeQuote:
        if self._market is not None:
            try:
                return await self._market.quote_trade(
                    origin_wp,
                    good,
                    MarketTradeKind.PURCHASE,
                    1,
                    now,
                )
            except NotImplementedError:
                pass
        price = max(0, int(good.purchasePrice))
        return TradeQuote(price_per_unit=price, total_price=price, updated_good=good)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def list_ships(
        self,
        agent_symbol: str,
        *,
        page: int = 1,
        limit: int = 10,
        now: datetime | None = None,
    ) -> tuple[list[Ship], int]:
        current_time = self._now(now)
        records, total = await self._ship_repo.list_agent_ship_records(
            agent_symbol,
            page=page,
            limit=limit,
            now=current_time,
        )
        reconciled = await reconcile_ships_arrival(
            self._ship_repo,
            records,
            now=current_time,
        )
        return [rec.ship for rec in reconciled], total

    async def get_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> Ship:
        current_time = self._now(now)
        record = await self._get_reconciled_ship_record(
            agent_symbol,
            ship_symbol,
            current_time,
        )
        return record.ship

    async def get_ship_nav(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ShipNav:
        current_time = self._now(now)
        record = await self._get_reconciled_ship_record(
            agent_symbol,
            ship_symbol,
            current_time,
        )
        return record.ship.nav

    async def get_ship_cooldown(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> Cooldown | None:
        current_time = self._now(now)
        record = await self._get_reconciled_ship_record(
            agent_symbol,
            ship_symbol,
            current_time,
        )
        return active_cooldown_or_none(record.ship.cooldown, now=current_time)

    # ------------------------------------------------------------------
    # State Transitions: Dock & Orbit
    # ------------------------------------------------------------------

    async def dock_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ShipNav:
        current_time = self._now(now)

        async def _op() -> ShipNav:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            if ship.nav.status == ShipNavStatus.IN_TRANSIT:
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    f"Ship {ship.symbol} is currently in transit and cannot dock.",
                    status_code=400,
                )
            if ship.nav.status == ShipNavStatus.DOCKED:
                return ship.nav

            new_nav = ship.nav.model_copy(update={"status": ShipNavStatus.DOCKED})
            updated = await self._ship_repo.update_ship_nav_occ(
                ship.symbol,
                expected_version=record.version,
                new_nav=new_nav,
                expected_status=ShipNavStatus.IN_ORBIT,
                now=current_time,
            )
            return updated.ship.nav

        return await run_occ_transaction(_op)

    async def orbit_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ShipNav:
        current_time = self._now(now)

        async def _op() -> ShipNav:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            if ship.nav.status == ShipNavStatus.IN_TRANSIT:
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    f"Ship {ship.symbol} is currently in transit and cannot enter orbit.",
                    status_code=400,
                )
            if ship.nav.status == ShipNavStatus.IN_ORBIT:
                return ship.nav

            new_nav = ship.nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT})
            updated = await self._ship_repo.update_ship_nav_occ(
                ship.symbol,
                expected_version=record.version,
                new_nav=new_nav,
                expected_status=ShipNavStatus.DOCKED,
                now=current_time,
            )
            return updated.ship.nav

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Patch Flight Mode
    # ------------------------------------------------------------------

    async def patch_ship_nav(
        self,
        agent_symbol: str,
        ship_symbol: str,
        flight_mode: ShipNavFlightMode | None = None,
        *,
        now: datetime | None = None,
    ) -> TransitResult:
        current_time = self._now(now)

        async def _op() -> TransitResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            target_mode = flight_mode if flight_mode is not None else ship.nav.flightMode
            if target_mode == ship.nav.flightMode:
                return TransitResult(nav=ship.nav, fuel=ship.fuel, events=[])

            if ship.nav.status != ShipNavStatus.IN_TRANSIT:
                new_nav = ship.nav.model_copy(update={"flightMode": target_mode})
                updated = await self._ship_repo.update_flight_mode_occ(
                    ship.symbol,
                    expected_version=record.version,
                    new_nav=new_nav,
                    expected_status=ship.nav.status,
                    now=current_time,
                )
                return TransitResult(nav=updated.ship.nav, fuel=updated.ship.fuel, events=[])

            origin_sym = ship.nav.route.origin.symbol
            dest_sym = ship.nav.route.destination.symbol
            origin_wp = await self._universe_repo.get_waypoint_raw(origin_sym)
            dest_wp = await self._universe_repo.get_waypoint_raw(dest_sym)
            if origin_wp is None or dest_wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "Unable to resolve active transit route endpoints.",
                    status_code=404,
                )
            origin_sys = await self._universe_repo.get_system(origin_wp.systemSymbol)
            dest_sys = await self._universe_repo.get_system(dest_wp.systemSymbol)
            if origin_sys is None or dest_sys is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "Unable to resolve active transit system endpoints.",
                    status_code=404,
                )

            elapsed_seconds = max(
                0.0,
                (current_time - _ensure_utc(ship.nav.route.departureTime)).total_seconds(),
            )
            adjustment = await self._navigation.recalculate_transit(
                ship,
                TransitEndpoint(waypoint=origin_wp, system=origin_sys),
                TransitEndpoint(waypoint=dest_wp, system=dest_sys),
                target_mode,
                elapsed_seconds,
                current_time,
            )

            extra_fuel = max(0, int(adjustment.additional_fuel_consumed))
            if extra_fuel > 0 and ship.fuel.current < extra_fuel:
                raise AppError(
                    ErrorCode.NAVIGATE_INSUFFICIENT_FUEL,
                    f"Insufficient fuel ({ship.fuel.current}) for flight mode change (requires {extra_fuel}).",
                    status_code=400,
                    data={"required": extra_fuel, "available": ship.fuel.current},
                )

            new_arrival = current_time + timedelta(seconds=max(0, int(adjustment.remaining_seconds)))
            new_route = ship.nav.route.model_copy(update={"arrival": new_arrival})
            new_nav = ship.nav.model_copy(
                update={
                    "flightMode": target_mode,
                    "route": new_route,
                }
            )

            new_fuel: ShipFuel | None = None
            if extra_fuel > 0:
                new_fuel = ShipFuel(
                    current=ship.fuel.current - extra_fuel,
                    capacity=ship.fuel.capacity,
                    consumed=ShipFuelConsumed(amount=extra_fuel, timestamp=current_time),
                )

            new_frame, new_reactor, new_engine = _apply_wear(ship, adjustment.wear)
            updated = await self._ship_repo.update_flight_mode_occ(
                ship.symbol,
                expected_version=record.version,
                new_nav=new_nav,
                new_fuel=new_fuel,
                additional_fuel_consumed=extra_fuel,
                new_frame=new_frame,
                new_reactor=new_reactor,
                new_engine=new_engine,
                expected_status=ShipNavStatus.IN_TRANSIT,
                now=current_time,
            )
            return TransitResult(
                nav=updated.ship.nav,
                fuel=updated.ship.fuel,
                events=list(adjustment.events),
            )

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Intra-System Navigate
    # ------------------------------------------------------------------

    async def navigate_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        waypoint_symbol: str,
        *,
        now: datetime | None = None,
    ) -> TransitResult:
        current_time = self._now(now)
        dest_symbol = waypoint_symbol.strip().upper()

        async def _op() -> tuple[TransitResult, str, str]:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            if ship.nav.status == ShipNavStatus.IN_TRANSIT:
                raise AppError(
                    ErrorCode.NAVIGATE_IN_TRANSIT,
                    f"Ship {ship.symbol} is already in transit.",
                    status_code=400,
                )
            if ship.nav.status != ShipNavStatus.IN_ORBIT:
                raise AppError(
                    ErrorCode.SHIP_NOT_IN_ORBIT,
                    f"Ship {ship.symbol} must be in orbit to navigate.",
                    status_code=400,
                )
            if dest_symbol == ship.nav.waypointSymbol:
                raise AppError(
                    ErrorCode.NAVIGATE_SAME_DESTINATION,
                    f"Ship {ship.symbol} is already at waypoint {dest_symbol}.",
                    status_code=400,
                )

            dest_wp = await self._universe_repo.get_waypoint_raw(dest_symbol)
            if dest_wp is None:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Destination waypoint {dest_symbol!r} not found.",
                    status_code=404,
                )
            if dest_wp.systemSymbol != ship.nav.systemSymbol:
                raise AppError(
                    ErrorCode.NAVIGATE_OUTSIDE_SYSTEM,
                    f"Destination {dest_symbol} is outside current system {ship.nav.systemSymbol}.",
                    status_code=400,
                )

            origin_wp = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
            if origin_wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Origin waypoint {ship.nav.waypointSymbol!r} not found.",
                    status_code=404,
                )

            plan = await self._navigation.plan_navigate(
                ship,
                origin_wp,
                dest_wp,
                ship.nav.flightMode,
                current_time,
            )
            fuel_needed = max(0, int(plan.fuel_consumed))
            if fuel_needed > 0 and ship.fuel.current < fuel_needed:
                raise AppError(
                    ErrorCode.NAVIGATE_INSUFFICIENT_FUEL,
                    f"Insufficient fuel ({ship.fuel.current}) to navigate to {dest_symbol} (requires {fuel_needed}).",
                    status_code=400,
                    data={"required": fuel_needed, "available": ship.fuel.current},
                )

            arrival = current_time + timedelta(seconds=max(0, int(plan.duration_seconds)))
            new_route = ShipNavRoute(
                origin=_to_route_waypoint(origin_wp),
                destination=_to_route_waypoint(dest_wp),
                departureTime=current_time,
                arrival=arrival,
            )
            new_nav = ShipNav(
                systemSymbol=dest_wp.systemSymbol,
                waypointSymbol=dest_wp.symbol,
                route=new_route,
                status=ShipNavStatus.IN_TRANSIT,
                flightMode=ship.nav.flightMode,
            )
            new_fuel = ShipFuel(
                current=ship.fuel.current - fuel_needed,
                capacity=ship.fuel.capacity,
                consumed=ShipFuelConsumed(amount=fuel_needed, timestamp=current_time),
            )
            new_frame, new_reactor, new_engine = _apply_wear(ship, plan.wear)

            updated = await self._ship_repo.apply_transit_occ(
                ship.symbol,
                expected_version=record.version,
                new_nav=new_nav,
                new_fuel=new_fuel,
                fuel_consumed=fuel_needed,
                new_frame=new_frame,
                new_reactor=new_reactor,
                new_engine=new_engine,
                expected_status=ShipNavStatus.IN_ORBIT,
                now=current_time,
            )
            result = TransitResult(
                nav=updated.ship.nav,
                fuel=updated.ship.fuel,
                events=list(plan.events),
            )
            return result, origin_wp.systemSymbol, ship.symbol

        result, origin_system, resolved_ship_symbol = await run_occ_transaction(_op)
        await self._publish_departure(
            origin_system=origin_system,
            ship_symbol=resolved_ship_symbol,
            nav=result.nav,
        )
        return result

    # ------------------------------------------------------------------
    # Inter-System Warp
    # ------------------------------------------------------------------

    async def warp_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        waypoint_symbol: str,
        *,
        now: datetime | None = None,
    ) -> TransitResult:
        current_time = self._now(now)
        dest_symbol = waypoint_symbol.strip().upper()

        async def _op() -> tuple[TransitResult, str, str]:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            if ship.nav.status == ShipNavStatus.IN_TRANSIT:
                raise AppError(
                    ErrorCode.NAVIGATE_IN_TRANSIT,
                    f"Ship {ship.symbol} is already in transit.",
                    status_code=400,
                )
            if ship.nav.status != ShipNavStatus.IN_ORBIT:
                raise AppError(
                    ErrorCode.SHIP_NOT_IN_ORBIT,
                    f"Ship {ship.symbol} must be in orbit to warp.",
                    status_code=400,
                )
            has_warp_drive = any(
                m.symbol.value.startswith("MODULE_WARP_DRIVE_") for m in ship.modules
            )
            if not has_warp_drive:
                raise AppError(
                    ErrorCode.SHIP_MISSING_MODULE,
                    f"Ship {ship.symbol} requires a MODULE_WARP_DRIVE_* module to warp.",
                    status_code=400,
                )

            dest_wp = await self._universe_repo.get_waypoint_raw(dest_symbol)
            if dest_wp is None:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Destination waypoint {dest_symbol!r} not found.",
                    status_code=404,
                )
            if dest_wp.symbol == ship.nav.waypointSymbol:
                raise AppError(
                    ErrorCode.NAVIGATE_SAME_DESTINATION,
                    f"Ship {ship.symbol} is already at waypoint {dest_symbol}.",
                    status_code=400,
                )
            if dest_wp.systemSymbol == ship.nav.systemSymbol:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Warp destination {dest_symbol} must be in a different system from {ship.nav.systemSymbol}.",
                    status_code=400,
                )

            origin_wp = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
            if origin_wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Origin waypoint {ship.nav.waypointSymbol!r} not found.",
                    status_code=404,
                )
            origin_sys = await self._universe_repo.get_system(origin_wp.systemSymbol)
            dest_sys = await self._universe_repo.get_system(dest_wp.systemSymbol)
            if origin_sys is None or dest_sys is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "Origin or destination system not found.",
                    status_code=404,
                )

            plan = await self._navigation.plan_warp(
                ship,
                TransitEndpoint(waypoint=origin_wp, system=origin_sys),
                TransitEndpoint(waypoint=dest_wp, system=dest_sys),
                ship.nav.flightMode,
                current_time,
            )
            fuel_needed = max(0, int(plan.fuel_consumed))
            if fuel_needed > 0 and ship.fuel.current < fuel_needed:
                raise AppError(
                    ErrorCode.NAVIGATE_INSUFFICIENT_FUEL,
                    f"Insufficient fuel ({ship.fuel.current}) to warp to {dest_symbol} (requires {fuel_needed}).",
                    status_code=400,
                    data={"required": fuel_needed, "available": ship.fuel.current},
                )

            arrival = current_time + timedelta(seconds=max(0, int(plan.duration_seconds)))
            new_route = ShipNavRoute(
                origin=_to_route_waypoint(origin_wp),
                destination=_to_route_waypoint(dest_wp),
                departureTime=current_time,
                arrival=arrival,
            )
            new_nav = ShipNav(
                systemSymbol=dest_wp.systemSymbol,
                waypointSymbol=dest_wp.symbol,
                route=new_route,
                status=ShipNavStatus.IN_TRANSIT,
                flightMode=ship.nav.flightMode,
            )
            new_fuel = ShipFuel(
                current=ship.fuel.current - fuel_needed,
                capacity=ship.fuel.capacity,
                consumed=ShipFuelConsumed(amount=fuel_needed, timestamp=current_time),
            )
            new_frame, new_reactor, new_engine = _apply_wear(ship, plan.wear)

            updated = await self._ship_repo.apply_transit_occ(
                ship.symbol,
                expected_version=record.version,
                new_nav=new_nav,
                new_fuel=new_fuel,
                fuel_consumed=fuel_needed,
                new_frame=new_frame,
                new_reactor=new_reactor,
                new_engine=new_engine,
                expected_status=ShipNavStatus.IN_ORBIT,
                now=current_time,
            )
            result = TransitResult(
                nav=updated.ship.nav,
                fuel=updated.ship.fuel,
                events=list(plan.events),
            )
            return result, origin_wp.systemSymbol, ship.symbol

        result, origin_system, resolved_ship_symbol = await run_occ_transaction(_op)
        await self._publish_departure(
            origin_system=origin_system,
            ship_symbol=resolved_ship_symbol,
            nav=result.nav,
        )
        return result

    # ------------------------------------------------------------------
    # Jump Gate Jump
    # ------------------------------------------------------------------

    async def jump_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        waypoint_symbol: str,
        *,
        now: datetime | None = None,
    ) -> JumpResult:
        current_time = self._now(now)
        dest_symbol = waypoint_symbol.strip().upper()

        async def _op() -> tuple[JumpResult, str, str]:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            if ship.nav.status == ShipNavStatus.IN_TRANSIT:
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    f"Ship {ship.symbol} is in transit and cannot jump.",
                    status_code=400,
                )
            if ship.nav.status != ShipNavStatus.IN_ORBIT:
                raise AppError(
                    ErrorCode.SHIP_NOT_IN_ORBIT,
                    f"Ship {ship.symbol} must be in orbit at a jump gate to jump.",
                    status_code=400,
                )

            active_cd = active_cooldown_or_none(ship.cooldown, now=current_time)
            if active_cd is not None:
                raise AppError(
                    ErrorCode.COOLDOWN_CONFLICT,
                    f"Ship {ship.symbol} reactor is on cooldown for {active_cd.remainingSeconds} seconds.",
                    status_code=409,
                    data={"cooldown": active_cd.model_dump(mode="json", exclude_none=True)},
                )

            origin_wp = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
            if origin_wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Origin waypoint {ship.nav.waypointSymbol!r} not found.",
                    status_code=404,
                )
            if origin_wp.type != WaypointType.JUMP_GATE:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Ship {ship.symbol} must be at a JUMP_GATE waypoint to jump.",
                    status_code=400,
                )
            if origin_wp.isUnderConstruction:
                raise AppError(
                    ErrorCode.JUMP_GATE_UNDER_CONSTRUCTION,
                    f"Origin jump gate {origin_wp.symbol} is still under construction.",
                    status_code=400,
                )

            dest_wp = await self._universe_repo.get_waypoint_raw(dest_symbol)
            if dest_wp is None:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Destination jump gate {dest_symbol!r} not found.",
                    status_code=404,
                )
            if dest_wp.symbol == origin_wp.symbol:
                raise AppError(
                    ErrorCode.NAVIGATE_SAME_DESTINATION,
                    f"Ship {ship.symbol} is already at jump gate {dest_symbol}.",
                    status_code=400,
                )
            if dest_wp.type != WaypointType.JUMP_GATE:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Destination waypoint {dest_symbol} is not a JUMP_GATE.",
                    status_code=400,
                )
            if dest_wp.isUnderConstruction:
                raise AppError(
                    ErrorCode.JUMP_GATE_UNDER_CONSTRUCTION,
                    f"Destination jump gate {dest_wp.symbol} is still under construction.",
                    status_code=400,
                )

            connected = await self._ship_repo.is_jump_connected(origin_wp.symbol, dest_wp.symbol)
            if not connected:
                raise AppError(
                    ErrorCode.JUMP_GATE_NOT_CONNECTED,
                    f"Jump gate {origin_wp.symbol} is not connected to {dest_wp.symbol}.",
                    status_code=400,
                )

            origin_sys = await self._universe_repo.get_system(origin_wp.systemSymbol)
            dest_sys = await self._universe_repo.get_system(dest_wp.systemSymbol)
            if origin_sys is None or dest_sys is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "Origin or destination system not found.",
                    status_code=404,
                )

            plan = await self._navigation.plan_jump(ship, origin_sys, dest_sys, current_time)

            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            agent_version = int(agent_row.get("version", 1))
            agent_credits = int(agent_row["credits"])

            market_row = await self._ship_repo.get_market_row(origin_wp.symbol)
            antimatter_purchase: JumpAntimatterPurchase | None = None
            if market_row is not None:
                trade_goods = [
                    MarketTradeGood.model_validate(g) for g in market_row.get("trade_goods", [])
                ]
                am_idx = next(
                    (i for i, g in enumerate(trade_goods) if g.symbol == TradeSymbol.ANTIMATTER),
                    None,
                )
                if am_idx is None:
                    raise AppError(
                        ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND,
                        f"Local jump gate market {origin_wp.symbol} does not trade ANTIMATTER.",
                        status_code=400,
                    )
                am_good = trade_goods[am_idx]
                quote = await self._quote_antimatter_purchase(origin_wp, am_good, current_time)
                if agent_credits < quote.total_price:
                    raise AppError(
                        ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                        f"Insufficient credits ({agent_credits}) to purchase ANTIMATTER ({quote.total_price}).",
                        status_code=400,
                        data={"required": quote.total_price, "available": agent_credits},
                    )

                new_trade_goods = list(trade_goods)
                new_trade_goods[am_idx] = quote.updated_good
                tx = MarketTransaction(
                    waypointSymbol=origin_wp.symbol,
                    shipSymbol=ship.symbol,
                    tradeSymbol=TradeSymbol.ANTIMATTER.value,
                    type=MarketTransactionType.PURCHASE,
                    units=1,
                    pricePerUnit=quote.price_per_unit,
                    totalPrice=quote.total_price,
                    timestamp=current_time,
                )
                antimatter_purchase = JumpAntimatterPurchase(
                    market_waypoint=origin_wp.symbol,
                    market_version=int(market_row.get("version", 1)),
                    agent_version=agent_version,
                    new_trade_goods=new_trade_goods,
                    transaction=tx,
                )
            else:
                tx = MarketTransaction(
                    waypointSymbol=origin_wp.symbol,
                    shipSymbol=ship.symbol,
                    tradeSymbol=TradeSymbol.ANTIMATTER.value,
                    type=MarketTransactionType.PURCHASE,
                    units=1,
                    pricePerUnit=0,
                    totalPrice=0,
                    timestamp=current_time,
                )

            new_route = ShipNavRoute(
                origin=_to_route_waypoint(origin_wp),
                destination=_to_route_waypoint(dest_wp),
                departureTime=current_time,
                arrival=current_time,
            )
            new_nav = ShipNav(
                systemSymbol=dest_wp.systemSymbol,
                waypointSymbol=dest_wp.symbol,
                route=new_route,
                status=ShipNavStatus.IN_ORBIT,
                flightMode=ship.nav.flightMode,
            )
            cooldown_seconds = max(0, int(plan.cooldown_seconds))
            new_cooldown = Cooldown(
                shipSymbol=ship.symbol,
                totalSeconds=cooldown_seconds,
                remainingSeconds=cooldown_seconds,
                expiration=(
                    current_time + timedelta(seconds=cooldown_seconds)
                    if cooldown_seconds > 0
                    else None
                ),
            )
            new_frame, new_reactor, new_engine = _apply_wear(ship, plan.wear)

            updated = await self._ship_repo.apply_jump_occ(
                ship.symbol,
                agent_symbol=agent_symbol,
                expected_version=record.version,
                origin_waypoint=origin_wp.symbol,
                destination_waypoint=dest_wp.symbol,
                destination_system=dest_wp.systemSymbol,
                new_nav=new_nav,
                new_cooldown=new_cooldown,
                new_frame=new_frame,
                new_reactor=new_reactor,
                new_engine=new_engine,
                antimatter_purchase=antimatter_purchase,
                now=current_time,
            )
            updated_agent = await self._agent_repo.get_agent(agent_symbol)
            if updated_agent is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found after jump.",
                    status_code=404,
                )

            result = JumpResult(
                nav=updated.ship.nav,
                cooldown=updated.ship.cooldown,
                transaction=tx,
                agent=updated_agent,
            )
            return result, origin_wp.systemSymbol, ship.symbol

        result, origin_system, resolved_ship_symbol = await run_occ_transaction(_op)
        await self._publish_departure(
            origin_system=origin_system,
            ship_symbol=resolved_ship_symbol,
            nav=result.nav,
        )
        return result

    # ------------------------------------------------------------------
    # Waypoint Charting
    # ------------------------------------------------------------------

    async def chart_waypoint(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ChartResult:
        """Chart the ship's current uncharted waypoint atomically and reward the agent."""
        if self._exploration is None:
            raise RuntimeError("ExplorationSimulator is not configured on FleetNavService.")

        current_time = self._now(now)
        exploration = self._exploration

        async def _op() -> ChartResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            if ship.nav.status == ShipNavStatus.IN_TRANSIT:
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    f"Ship {ship.symbol} is currently in transit and cannot chart a waypoint.",
                    status_code=400,
                )

            wp_pair = await self._survey_repo.get_waypoint_record(ship.nav.waypointSymbol)
            if wp_pair is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Waypoint {ship.nav.waypointSymbol!r} not found.",
                    status_code=404,
                )
            waypoint, wp_version = wp_pair
            if waypoint.chart is not None:
                raise AppError(
                    ErrorCode.WAYPOINT_CHARTED,
                    f"Waypoint {waypoint.symbol!r} has already been charted.",
                    status_code=400,
                    data={"waypointSymbol": waypoint.symbol},
                )

            reward = max(
                0,
                int(await exploration.evaluate_chart_reward(ship, waypoint, current_time)),
            )
            res = await self._survey_repo.execute_chart_occ(
                agent_symbol=agent_symbol,
                ship_symbol=ship.symbol,
                waypoint_symbol=waypoint.symbol,
                reward=reward,
                expected_waypoint_version=wp_version,
                expected_ship_version=record.version,
                now=current_time,
            )
            return ChartResult(
                chart=res.chart,
                waypoint=res.waypoint,
                transaction=res.transaction,
                agent=res.agent,
            )

        return await run_occ_transaction(_op)
