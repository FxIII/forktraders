"""Fleet cargo & market trading service: cargo, purchase, sell, refuel, jettison, transfer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import math

from surrealdb import AsyncSurreal

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import run_occ_transaction
from forktraders.db.repositories.market_repo import (
    MarketRecord,
    MarketRepository,
    add_cargo_item,
    remove_cargo_item,
)
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import MarketSimulator, MarketTradeKind
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    MarketTradeType,
    MarketTransactionType,
    ShipNavStatus,
    TradeSymbol,
    WaypointTraitSymbol,
)
from forktraders.schemas.fleet import ShipCargo, ShipFuel
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import MarketTradeGood, Waypoint
from forktraders.services.market_service import MarketService
from forktraders.services.reconciliation import reconcile_ship_arrival

FUEL_UNITS_PER_CARGO = 100


@dataclass(frozen=True, slots=True)
class CargoTradeResult:
    """Result of `purchase_cargo` or `sell_cargo`."""

    agent: Agent
    cargo: ShipCargo
    transaction: MarketTransaction


@dataclass(frozen=True, slots=True)
class RefuelResult:
    """Result of `refuel_ship` (both marketplace refuel and `from_cargo=True`)."""

    agent: Agent
    fuel: ShipFuel
    cargo: ShipCargo | None
    transaction: MarketTransaction


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_trade_symbol(symbol: TradeSymbol | str) -> TradeSymbol:
    if isinstance(symbol, TradeSymbol):
        return symbol
    raw = str(symbol).strip().upper()
    try:
        return TradeSymbol(raw)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid trade symbol {symbol!r}.",
            status_code=400,
            data={"symbol": str(symbol)},
        ) from exc


def _resolve_trade_good_metadata(record: MarketRecord, trade_symbol: TradeSymbol) -> TradeGood:
    for group in (record.exports, record.imports, record.exchange):
        for good in group:
            if good.symbol == trade_symbol:
                return good
    return TradeGood(
        symbol=trade_symbol,
        name=trade_symbol.value.replace("_", " ").title(),
        description=f"Trade good {trade_symbol.value}.",
    )


class FleetCargoService:
    """Application service for ship cargo, market purchase/sell, refuel, jettison, and transfer."""

    def __init__(
        self,
        db: AsyncSurreal,
        market: MarketSimulator,
        *,
        evolution_interval_seconds: float = 300.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._ship_repo = ShipRepository(db)
        self._agent_repo = AgentRepository(db)
        self._universe_repo = UniverseRepository(db)
        self._market_repo = MarketRepository(db)
        self._market = market
        self._clock = clock or (lambda: datetime.now(UTC))
        self._market_service = MarketService(
            db,
            market,
            evolution_interval_seconds=evolution_interval_seconds,
            clock=self._clock,
        )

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

    @staticmethod
    def _require_docked(record: ShipRecord, action: str) -> None:
        status = record.ship.nav.status
        if status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                f"Ship {record.ship.symbol} is in transit and cannot {action}.",
                status_code=400,
            )
        if status != ShipNavStatus.DOCKED:
            raise AppError(
                ErrorCode.SHIP_NOT_DOCKED,
                f"Ship {record.ship.symbol} must be docked to {action}.",
                status_code=400,
            )

    async def _load_marketplace(
        self,
        waypoint_symbol: str,
        now: datetime,
    ) -> tuple[Waypoint, MarketRecord]:
        wp = await self._universe_repo.get_waypoint_raw(waypoint_symbol)
        if wp is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {waypoint_symbol!r} not found.",
                status_code=404,
            )
        if not any(t.symbol == WaypointTraitSymbol.MARKETPLACE for t in wp.traits):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Waypoint {waypoint_symbol!r} does not have a MARKETPLACE.",
                status_code=400,
            )
        record = await self._market_repo.get_market_record(waypoint_symbol)
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Market at waypoint {waypoint_symbol!r} not found.",
                status_code=404,
            )
        evolved = await self._market_service.ensure_market_evolved(wp, record, now=now)
        return wp, evolved

    @staticmethod
    def _find_market_good(
        record: MarketRecord,
        trade_symbol: TradeSymbol,
    ) -> MarketTradeGood:
        for good in record.trade_goods:
            if good.symbol == trade_symbol:
                return good
        raise AppError(
            ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND,
            f"Trade good {trade_symbol.value} is not traded at market {record.symbol}.",
            status_code=400,
            data={"tradeSymbol": trade_symbol.value, "waypointSymbol": record.symbol},
        )

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get_cargo(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ShipCargo:
        """Retrieve a ship's current cargo after lazy arrival reconciliation."""
        current_time = self._now(now)
        record = await self._get_reconciled_ship_record(agent_symbol, ship_symbol, current_time)
        return record.ship.cargo

    # ------------------------------------------------------------------
    # Market Trades: Purchase & Sell
    # ------------------------------------------------------------------

    async def purchase_cargo(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: TradeSymbol | str,
        units: int,
        *,
        now: datetime | None = None,
    ) -> CargoTradeResult:
        """Purchase `units` of `symbol` from the docked waypoint's marketplace."""
        current_time = self._now(now)
        trade_sym = _parse_trade_symbol(symbol)
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Purchase units must be >= 1 (got {units}).",
                status_code=400,
            )

        async def _op() -> CargoTradeResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            self._require_docked(record, "purchase cargo")
            ship = record.ship

            wp, market_record = await self._load_marketplace(
                ship.nav.waypointSymbol,
                current_time,
            )
            good = self._find_market_good(market_record, trade_sym)
            if good.type not in (MarketTradeType.EXPORT, MarketTradeType.EXCHANGE):
                raise AppError(
                    ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND,
                    f"Trade good {trade_sym.value} is not available for purchase at {wp.symbol}.",
                    status_code=400,
                    data={"tradeSymbol": trade_sym.value, "waypointSymbol": wp.symbol},
                )
            if units > good.tradeVolume:
                raise AppError(
                    ErrorCode.MARKET_TRADE_VOLUME_EXCEEDED,
                    f"Cannot purchase {units} unit(s) of {trade_sym.value}; "
                    f"market trade volume limit is {good.tradeVolume}.",
                    status_code=400,
                    data={
                        "tradeSymbol": trade_sym.value,
                        "units": units,
                        "tradeVolume": good.tradeVolume,
                    },
                )

            good_meta = _resolve_trade_good_metadata(market_record, trade_sym)
            new_cargo = add_cargo_item(ship.cargo, good_meta, units)

            quote = await self._market.quote_trade(
                wp,
                good,
                MarketTradeKind.PURCHASE,
                units,
                current_time,
            )

            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            available_credits = int(agent_row.get("credits", 0))
            if available_credits < quote.total_price:
                raise AppError(
                    ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                    f"Insufficient credits to purchase {units} {trade_sym.value} "
                    f"(requires {quote.total_price}, available {available_credits}).",
                    status_code=400,
                    data={
                        "required": quote.total_price,
                        "available": available_credits,
                    },
                )

            new_trade_goods = [
                quote.updated_good if g.symbol == trade_sym else g
                for g in market_record.trade_goods
            ]
            tx = MarketTransaction(
                waypointSymbol=wp.symbol,
                shipSymbol=ship.symbol,
                tradeSymbol=trade_sym.value,
                type=MarketTransactionType.PURCHASE,
                units=units,
                pricePerUnit=quote.price_per_unit,
                totalPrice=quote.total_price,
                timestamp=current_time,
            )

            res = await self._market_repo.execute_purchase_occ(
                agent_symbol=agent_symbol,
                agent_version=int(agent_row.get("version", 1)),
                ship_symbol=ship.symbol,
                ship_version=record.version,
                waypoint_symbol=wp.symbol,
                market_version=market_record.version,
                new_cargo=new_cargo,
                new_trade_goods=new_trade_goods,
                transaction=tx,
                now=current_time,
            )
            return CargoTradeResult(
                agent=res.agent,
                cargo=res.cargo,
                transaction=res.transaction,
            )

        return await run_occ_transaction(_op)

    async def sell_cargo(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: TradeSymbol | str,
        units: int,
        *,
        now: datetime | None = None,
    ) -> CargoTradeResult:
        """Sell `units` of `symbol` from ship cargo at the docked waypoint's marketplace."""
        current_time = self._now(now)
        trade_sym = _parse_trade_symbol(symbol)
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Sell units must be >= 1 (got {units}).",
                status_code=400,
            )

        async def _op() -> CargoTradeResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            self._require_docked(record, "sell cargo")
            ship = record.ship

            wp, market_record = await self._load_marketplace(
                ship.nav.waypointSymbol,
                current_time,
            )
            good = self._find_market_good(market_record, trade_sym)
            if good.type not in (MarketTradeType.IMPORT, MarketTradeType.EXCHANGE):
                raise AppError(
                    ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND,
                    f"Trade good {trade_sym.value} cannot be sold at {wp.symbol}.",
                    status_code=400,
                    data={"tradeSymbol": trade_sym.value, "waypointSymbol": wp.symbol},
                )
            if units > good.tradeVolume:
                raise AppError(
                    ErrorCode.MARKET_TRADE_VOLUME_EXCEEDED,
                    f"Cannot sell {units} unit(s) of {trade_sym.value}; "
                    f"market trade volume limit is {good.tradeVolume}.",
                    status_code=400,
                    data={
                        "tradeSymbol": trade_sym.value,
                        "units": units,
                        "tradeVolume": good.tradeVolume,
                    },
                )

            new_cargo = remove_cargo_item(ship.cargo, trade_sym, units)

            quote = await self._market.quote_trade(
                wp,
                good,
                MarketTradeKind.SELL,
                units,
                current_time,
            )

            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )

            new_trade_goods = [
                quote.updated_good if g.symbol == trade_sym else g
                for g in market_record.trade_goods
            ]
            tx = MarketTransaction(
                waypointSymbol=wp.symbol,
                shipSymbol=ship.symbol,
                tradeSymbol=trade_sym.value,
                type=MarketTransactionType.SELL,
                units=units,
                pricePerUnit=quote.price_per_unit,
                totalPrice=quote.total_price,
                timestamp=current_time,
            )

            res = await self._market_repo.execute_sell_occ(
                agent_symbol=agent_symbol,
                agent_version=int(agent_row.get("version", 1)),
                ship_symbol=ship.symbol,
                ship_version=record.version,
                waypoint_symbol=wp.symbol,
                market_version=market_record.version,
                new_cargo=new_cargo,
                new_trade_goods=new_trade_goods,
                transaction=tx,
                now=current_time,
            )
            return CargoTradeResult(
                agent=res.agent,
                cargo=res.cargo,
                transaction=res.transaction,
            )

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Refuel (Marketplace or fromCargo=True)
    # ------------------------------------------------------------------

    async def refuel_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        units: int | None = None,
        from_cargo: bool = False,
        now: datetime | None = None,
    ) -> RefuelResult:
        """Refuel a docked ship from the local marketplace or from ship cargo (`from_cargo=True`).

        `from_cargo=True` does not require a `MARKETPLACE` trait and records a 0-cost
        `PURCHASE` `MarketTransaction` for `FUEL`.
        """
        current_time = self._now(now)
        if units is not None and units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Refuel units must be >= 1 (got {units}).",
                status_code=400,
            )

        async def _op() -> RefuelResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            self._require_docked(record, "refuel")
            ship = record.ship

            missing_fuel = ship.fuel.capacity - ship.fuel.current
            if ship.fuel.capacity <= 0 or missing_fuel <= 0:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Ship {ship.symbol} fuel tank is already full or has zero capacity.",
                    status_code=400,
                    data={
                        "current": ship.fuel.current,
                        "capacity": ship.fuel.capacity,
                    },
                )

            desired_fuel = min(units, missing_fuel) if units is not None else missing_fuel
            fuel_cargo_units = max(1, math.ceil(desired_fuel / FUEL_UNITS_PER_CARGO))

            if from_cargo:
                available_fuel_cargo = sum(
                    item.units
                    for item in ship.cargo.inventory
                    if item.symbol == TradeSymbol.FUEL
                )
                if available_fuel_cargo <= 0:
                    raise AppError(
                        ErrorCode.SHIP_CARGO_MISSING,
                        f"Ship {ship.symbol} has no FUEL in cargo to refuel from.",
                        status_code=400,
                        data={"tradeSymbol": TradeSymbol.FUEL.value, "required": fuel_cargo_units, "available": 0},
                    )
                if units is None:
                    fuel_cargo_units = min(fuel_cargo_units, available_fuel_cargo)
                elif available_fuel_cargo < fuel_cargo_units:
                    raise AppError(
                        ErrorCode.SHIP_CARGO_MISSING,
                        f"Insufficient FUEL in cargo: required {fuel_cargo_units}, available {available_fuel_cargo}.",
                        status_code=400,
                        data={
                            "tradeSymbol": TradeSymbol.FUEL.value,
                            "required": fuel_cargo_units,
                            "available": available_fuel_cargo,
                        },
                    )

                new_cargo = remove_cargo_item(ship.cargo, TradeSymbol.FUEL, fuel_cargo_units)
                added_fuel = min(missing_fuel, fuel_cargo_units * FUEL_UNITS_PER_CARGO)
                new_fuel = ShipFuel(
                    current=min(ship.fuel.capacity, ship.fuel.current + added_fuel),
                    capacity=ship.fuel.capacity,
                    consumed=ship.fuel.consumed,
                )
                tx = MarketTransaction(
                    waypointSymbol=ship.nav.waypointSymbol,
                    shipSymbol=ship.symbol,
                    tradeSymbol=TradeSymbol.FUEL.value,
                    type=MarketTransactionType.PURCHASE,
                    units=fuel_cargo_units,
                    pricePerUnit=0,
                    totalPrice=0,
                    timestamp=current_time,
                )
                res = await self._market_repo.execute_refuel_occ(
                    agent_symbol=agent_symbol,
                    ship_symbol=ship.symbol,
                    ship_version=record.version,
                    waypoint_symbol=ship.nav.waypointSymbol,
                    new_fuel=new_fuel,
                    fuel_cargo_units=fuel_cargo_units,
                    from_cargo=True,
                    new_cargo=new_cargo,
                    transaction=tx,
                    now=current_time,
                )
                return RefuelResult(
                    agent=res.agent,
                    fuel=res.fuel,
                    cargo=res.cargo,
                    transaction=res.transaction,
                )

            # Marketplace refuel (`from_cargo=False`)
            wp, market_record = await self._load_marketplace(
                ship.nav.waypointSymbol,
                current_time,
            )
            fuel_good = self._find_market_good(market_record, TradeSymbol.FUEL)
            if fuel_good.type not in (MarketTradeType.EXPORT, MarketTradeType.EXCHANGE):
                raise AppError(
                    ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND,
                    f"FUEL is not available for purchase at {wp.symbol}.",
                    status_code=400,
                    data={"tradeSymbol": TradeSymbol.FUEL.value, "waypointSymbol": wp.symbol},
                )

            quote = await self._market.quote_trade(
                wp,
                fuel_good,
                MarketTradeKind.PURCHASE,
                fuel_cargo_units,
                current_time,
            )

            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            available_credits = int(agent_row.get("credits", 0))
            if available_credits < quote.total_price:
                raise AppError(
                    ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                    f"Insufficient credits to refuel {fuel_cargo_units} unit(s) of FUEL "
                    f"(requires {quote.total_price}, available {available_credits}).",
                    status_code=400,
                    data={
                        "required": quote.total_price,
                        "available": available_credits,
                    },
                )

            added_fuel = min(missing_fuel, fuel_cargo_units * FUEL_UNITS_PER_CARGO)
            new_fuel = ShipFuel(
                current=min(ship.fuel.capacity, ship.fuel.current + added_fuel),
                capacity=ship.fuel.capacity,
                consumed=ship.fuel.consumed,
            )
            new_trade_goods = [
                quote.updated_good if g.symbol == TradeSymbol.FUEL else g
                for g in market_record.trade_goods
            ]
            tx = MarketTransaction(
                waypointSymbol=wp.symbol,
                shipSymbol=ship.symbol,
                tradeSymbol=TradeSymbol.FUEL.value,
                type=MarketTransactionType.PURCHASE,
                units=fuel_cargo_units,
                pricePerUnit=quote.price_per_unit,
                totalPrice=quote.total_price,
                timestamp=current_time,
            )
            res = await self._market_repo.execute_refuel_occ(
                agent_symbol=agent_symbol,
                ship_symbol=ship.symbol,
                ship_version=record.version,
                waypoint_symbol=wp.symbol,
                new_fuel=new_fuel,
                fuel_cargo_units=fuel_cargo_units,
                from_cargo=False,
                agent_version=int(agent_row.get("version", 1)),
                market_version=market_record.version,
                new_trade_goods=new_trade_goods,
                transaction=tx,
                now=current_time,
            )
            return RefuelResult(
                agent=res.agent,
                fuel=res.fuel,
                cargo=None,
                transaction=res.transaction,
            )

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Jettison & Transfer
    # ------------------------------------------------------------------

    async def jettison_cargo(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: TradeSymbol | str,
        units: int,
        *,
        now: datetime | None = None,
    ) -> ShipCargo:
        """Jettison `units` of `symbol` from a ship's cargo."""
        current_time = self._now(now)
        trade_sym = _parse_trade_symbol(symbol)
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Jettison units must be >= 1 (got {units}).",
                status_code=400,
            )

        async def _op() -> ShipCargo:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            new_cargo = remove_cargo_item(record.ship.cargo, trade_sym, units)
            updated = await self._market_repo.execute_jettison_occ(
                agent_symbol=agent_symbol,
                ship_symbol=record.ship.symbol,
                ship_version=record.version,
                trade_symbol=trade_sym,
                units=units,
                new_cargo=new_cargo,
                require_not_in_transit=False,
                now=current_time,
            )
            return updated.ship.cargo

        return await run_occ_transaction(_op)

    async def transfer_cargo(
        self,
        agent_symbol: str,
        from_ship_symbol: str,
        to_ship_symbol: str,
        symbol: TradeSymbol | str,
        units: int,
        *,
        now: datetime | None = None,
    ) -> ShipCargo:
        """Atomically transfer `units` of `symbol` between two ships of the same agent."""
        current_time = self._now(now)
        trade_sym = _parse_trade_symbol(symbol)
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Transfer units must be >= 1 (got {units}).",
                status_code=400,
            )
        from_sym = from_ship_symbol.strip().upper()
        to_sym = to_ship_symbol.strip().upper()
        if from_sym == to_sym:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Cannot transfer cargo from a ship to itself.",
                status_code=400,
            )

        async def _op() -> ShipCargo:
            from_rec = await self._get_reconciled_ship_record(
                agent_symbol,
                from_sym,
                current_time,
            )
            to_rec = await self._get_reconciled_ship_record(
                agent_symbol,
                to_sym,
                current_time,
            )
            from_ship = from_rec.ship
            to_ship = to_rec.ship

            if (
                from_ship.nav.status == ShipNavStatus.IN_TRANSIT
                or to_ship.nav.status == ShipNavStatus.IN_TRANSIT
            ):
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    "Cannot transfer cargo while either ship is IN_TRANSIT.",
                    status_code=400,
                )
            if from_ship.nav.waypointSymbol != to_ship.nav.waypointSymbol:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Ships {from_ship.symbol} and {to_ship.symbol} must be at the same waypoint to transfer cargo.",
                    status_code=400,
                    data={
                        "fromWaypoint": from_ship.nav.waypointSymbol,
                        "toWaypoint": to_ship.nav.waypointSymbol,
                    },
                )
            if from_ship.nav.status != to_ship.nav.status:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Ships {from_ship.symbol} ({from_ship.nav.status.value}) and "
                    f"{to_ship.symbol} ({to_ship.nav.status.value}) must have the same nav status to transfer cargo.",
                    status_code=400,
                    data={
                        "fromStatus": from_ship.nav.status.value,
                        "toStatus": to_ship.nav.status.value,
                    },
                )

            source_item = next(
                (item for item in from_ship.cargo.inventory if item.symbol == trade_sym),
                None,
            )
            new_from_cargo = remove_cargo_item(from_ship.cargo, trade_sym, units)
            good_meta = TradeGood(
                symbol=trade_sym,
                name=(
                    source_item.name
                    if source_item is not None
                    else trade_sym.value.replace("_", " ").title()
                ),
                description=(
                    source_item.description
                    if source_item is not None
                    else f"Trade good {trade_sym.value}."
                ),
            )
            new_to_cargo = add_cargo_item(to_ship.cargo, good_meta, units)

            res = await self._market_repo.execute_transfer_occ(
                agent_symbol=agent_symbol,
                from_ship_symbol=from_ship.symbol,
                from_ship_version=from_rec.version,
                to_ship_symbol=to_ship.symbol,
                to_ship_version=to_rec.version,
                waypoint_symbol=from_ship.nav.waypointSymbol,
                expected_status=from_ship.nav.status,
                trade_symbol=trade_sym,
                units=units,
                new_from_cargo=new_from_cargo,
                new_to_cargo=new_to_cargo,
                now=current_time,
            )
            return res.cargo

        return await run_occ_transaction(_op)
