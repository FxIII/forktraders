"""Repository for Markets, Supply Chain, MarketTransactions, and atomic cargo/trade OCC mutations."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import (
    BaseRepository,
    all_rows,
    count_value,
    first_row,
)
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import MarketTransactionType, ShipNavStatus, TradeSymbol
from forktraders.schemas.fleet import ShipCargo, ShipCargoItem, ShipFuel
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import Market, MarketTradeGood


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_utc_datetime(raw: datetime | str) -> datetime:
    dt = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
    return _ensure_utc(dt)


def _extract_trailing_rows(outputs: list[Any], expected_count: int) -> list[dict[str, Any]]:
    """Extract the last `expected_count` single-row `SELECT` outputs from `execute_tx`."""
    rows: list[dict[str, Any]] = []
    for item in outputs:
        if isinstance(item, list) and item and isinstance(item[0], dict):
            rows.append(item[0])
        elif isinstance(item, dict):
            rows.append(item)
    if len(rows) < expected_count:
        raise RuntimeError(
            f"Transaction completed with {len(rows)} returned row(s); expected at least {expected_count}"
        )
    return rows[-expected_count:]


def validate_cargo_integrity(cargo: ShipCargo) -> None:
    """Verify `ShipCargo` capacity bounds, non-duplicate symbols, and unit sum consistency."""
    if cargo.units > cargo.capacity:
        raise AppError(
            ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT,
            f"Ship cargo units ({cargo.units}) exceed capacity ({cargo.capacity}).",
            status_code=400,
            data={"units": cargo.units, "capacity": cargo.capacity},
        )
    seen: set[TradeSymbol] = set()
    total_units = 0
    for item in cargo.inventory:
        if item.symbol in seen:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Duplicate cargo inventory entry for {item.symbol.value}.",
                status_code=400,
            )
        seen.add(item.symbol)
        total_units += item.units
    if total_units != cargo.units:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Cargo units ({cargo.units}) do not match inventory sum ({total_units}).",
            status_code=400,
        )


def add_cargo_item(cargo: ShipCargo, good: TradeGood, units: int) -> ShipCargo:
    """Return a new `ShipCargo` with `units` of `good` added, enforcing capacity."""
    if units < 1:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Cargo addition units must be >= 1 (got {units}).",
            status_code=400,
        )
    new_total = cargo.units + units
    if new_total > cargo.capacity:
        raise AppError(
            ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT,
            f"Adding {units} unit(s) of {good.symbol.value} exceeds cargo capacity ({cargo.units}/{cargo.capacity}).",
            status_code=400,
            data={
                "tradeSymbol": good.symbol.value,
                "units": units,
                "currentUnits": cargo.units,
                "capacity": cargo.capacity,
            },
        )

    new_inventory: list[ShipCargoItem] = []
    merged = False
    for item in cargo.inventory:
        if item.symbol == good.symbol:
            new_inventory.append(item.model_copy(update={"units": item.units + units}))
            merged = True
        else:
            new_inventory.append(item)

    if not merged:
        new_inventory.append(
            ShipCargoItem(
                symbol=good.symbol,
                name=good.name,
                description=good.description,
                units=units,
            )
        )

    updated = ShipCargo(capacity=cargo.capacity, units=new_total, inventory=new_inventory)
    validate_cargo_integrity(updated)
    return updated


def remove_cargo_item(
    cargo: ShipCargo,
    trade_symbol: TradeSymbol | str,
    units: int,
) -> ShipCargo:
    """Return a new `ShipCargo` with `units` of `trade_symbol` removed, enforcing availability."""
    if units < 1:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Cargo removal units must be >= 1 (got {units}).",
            status_code=400,
        )
    sym = trade_symbol if isinstance(trade_symbol, TradeSymbol) else TradeSymbol(str(trade_symbol))
    new_inventory: list[ShipCargoItem] = []
    found_units = 0
    found = False

    for item in cargo.inventory:
        if item.symbol == sym:
            found = True
            found_units = item.units
            if item.units < units:
                raise AppError(
                    ErrorCode.SHIP_CARGO_MISSING,
                    f"Insufficient {sym.value} in cargo: required {units}, available {item.units}.",
                    status_code=400,
                    data={
                        "tradeSymbol": sym.value,
                        "required": units,
                        "available": item.units,
                    },
                )
            remaining = item.units - units
            if remaining > 0:
                new_inventory.append(item.model_copy(update={"units": remaining}))
        else:
            new_inventory.append(item)

    if not found:
        raise AppError(
            ErrorCode.SHIP_CARGO_MISSING,
            f"Ship cargo does not contain {sym.value} (required {units}, available {found_units}).",
            status_code=400,
            data={"tradeSymbol": sym.value, "required": units, "available": 0},
        )

    updated = ShipCargo(
        capacity=cargo.capacity,
        units=cargo.units - units,
        inventory=new_inventory,
    )
    validate_cargo_integrity(updated)
    return updated


@dataclass(frozen=True, slots=True)
class MarketRecord:
    """Hydrated market state paired with `last_updated_at` and OCC `version`."""

    symbol: str
    system_symbol: str
    exports: list[TradeGood]
    imports: list[TradeGood]
    exchange: list[TradeGood]
    trade_goods: list[MarketTradeGood]
    last_updated_at: datetime
    version: int

    def to_market(
        self,
        *,
        include_details: bool = True,
        transactions: Sequence[MarketTransaction] | None = None,
    ) -> Market:
        """Project into OpenAPI `Market` schema (applying fog-of-war when `include_details=False`)."""
        if not include_details:
            return Market(
                symbol=self.symbol,
                exports=list(self.exports),
                imports=list(self.imports),
                exchange=list(self.exchange),
                transactions=None,
                tradeGoods=None,
            )
        return Market(
            symbol=self.symbol,
            exports=list(self.exports),
            imports=list(self.imports),
            exchange=list(self.exchange),
            transactions=list(transactions) if transactions is not None else [],
            tradeGoods=list(self.trade_goods),
        )


@dataclass(frozen=True, slots=True)
class MarketTradeExecutionResult:
    """Atomic result of `execute_purchase_occ` or `execute_sell_occ`."""

    agent: Agent
    agent_version: int
    ship_record: ShipRecord
    market_record: MarketRecord
    transaction: MarketTransaction

    @property
    def cargo(self) -> ShipCargo:
        return self.ship_record.ship.cargo


@dataclass(frozen=True, slots=True)
class RefuelExecutionResult:
    """Atomic result of `execute_refuel_occ` (either market refuel or `fromCargo=True`)."""

    agent: Agent
    agent_version: int
    ship_record: ShipRecord
    market_record: MarketRecord | None
    transaction: MarketTransaction

    @property
    def fuel(self) -> ShipFuel:
        return self.ship_record.ship.fuel

    @property
    def cargo(self) -> ShipCargo:
        return self.ship_record.ship.cargo


@dataclass(frozen=True, slots=True)
class TransferExecutionResult:
    """Atomic result of `execute_transfer_occ` across two ships."""

    from_ship_record: ShipRecord
    to_ship_record: ShipRecord

    @property
    def cargo(self) -> ShipCargo:
        return self.from_ship_record.ship.cargo


class MarketRepository(BaseRepository):
    """Data access and single-roundtrip SurrealQL OCC transactions for markets and ship cargo."""

    # ------------------------------------------------------------------
    # Reads & Lazy Visibility
    # ------------------------------------------------------------------

    async def get_market_row(self, waypoint_symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("market", waypoint_symbol)},
        )
        return first_row(res, 0)

    async def get_market_record(self, waypoint_symbol: str) -> MarketRecord | None:
        row = await self.get_market_row(waypoint_symbol)
        return self.row_to_record(row) if row is not None else None

    async def has_agent_ship_present(
        self,
        agent_symbol: str,
        waypoint_symbol: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Check whether `agent_symbol` has a ship physically or lazily arrived at `waypoint_symbol`."""
        now_iso = _ensure_utc(now or datetime.now(UTC)).isoformat()
        res = await self.query(
            """
            SELECT id FROM ship
            WHERE agent = $agent_id
              AND (
                  (nav.waypointSymbol = $waypoint_symbol AND nav.status != 'IN_TRANSIT')
                  OR (
                      nav.status = 'IN_TRANSIT'
                      AND nav.route.destination.symbol = $waypoint_symbol
                      AND <datetime>nav.route.arrival <= <datetime>$now_iso
                  )
              )
            LIMIT 1;
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "waypoint_symbol": waypoint_symbol,
                "now_iso": now_iso,
            },
        )
        return first_row(res, 0) is not None

    async def get_market(
        self,
        waypoint_symbol: str,
        *,
        agent_symbol: str | None = None,
        include_details: bool | None = None,
        transaction_limit: int = 20,
        now: datetime | None = None,
    ) -> Market | None:
        """Fetch `Market` at `waypoint_symbol`, applying lazy ship-presence fog-of-war if `agent_symbol` is provided."""
        record = await self.get_market_record(waypoint_symbol)
        if record is None:
            return None

        if include_details is not None:
            show_details = include_details
        elif agent_symbol is not None:
            show_details = await self.has_agent_ship_present(
                agent_symbol,
                waypoint_symbol,
                now=now,
            )
        else:
            show_details = True

        if not show_details:
            return record.to_market(include_details=False)

        transactions = (
            await self.get_recent_transactions(waypoint_symbol, limit=transaction_limit)
            if transaction_limit > 0
            else []
        )
        return record.to_market(include_details=True, transactions=transactions)

    async def get_supply_chain(self) -> dict[str, list[str]]:
        """Read `export_to_import_map` from `supply_chain:active`."""
        res = await self.query(
            "SELECT export_to_import_map FROM $id LIMIT 1;",
            {"id": self.rid("supply_chain", "active")},
        )
        row = first_row(res, 0)
        if row is None:
            return {}
        raw_map = row.get("export_to_import_map")
        if not isinstance(raw_map, dict):
            return {}
        return {
            str(export_sym): [str(import_sym) for import_sym in imports]
            for export_sym, imports in raw_map.items()
            if isinstance(imports, list)
        }

    async def get_recent_transactions(
        self,
        waypoint_symbol: str,
        *,
        limit: int = 20,
        since: datetime | None = None,
    ) -> list[MarketTransaction]:
        """Fetch the most recent `MarketTransaction` records for `waypoint_symbol` (`timestamp DESC`)."""
        if limit <= 0:
            return []
        if since is not None:
            res = await self.query(
                """
                SELECT * FROM market_transaction
                WHERE waypoint_symbol = $waypoint_symbol
                  AND <datetime>timestamp >= <datetime>$since_iso
                ORDER BY timestamp DESC
                LIMIT $limit;
                """,
                {
                    "waypoint_symbol": waypoint_symbol,
                    "since_iso": _ensure_utc(since).isoformat(),
                    "limit": int(limit),
                },
            )
        else:
            res = await self.query(
                """
                SELECT * FROM market_transaction
                WHERE waypoint_symbol = $waypoint_symbol
                ORDER BY timestamp DESC
                LIMIT $limit;
                """,
                {
                    "waypoint_symbol": waypoint_symbol,
                    "limit": int(limit),
                },
            )
        return [self.row_to_transaction(r) for r in all_rows(res, 0)]

    async def list_market_transactions(
        self,
        waypoint_symbol: str,
        page: int = 1,
        limit: int = 10,
    ) -> tuple[list[MarketTransaction], int]:
        """List paginated `MarketTransaction` records for `waypoint_symbol` (`timestamp DESC`)."""
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM market_transaction
            WHERE waypoint_symbol = $waypoint_symbol
            GROUP ALL;
            SELECT * FROM market_transaction
            WHERE waypoint_symbol = $waypoint_symbol
            ORDER BY timestamp DESC
            LIMIT $limit START $offset;
            """,
            {
                "waypoint_symbol": waypoint_symbol,
                "limit": int(limit),
                "offset": int(offset),
            },
        )
        total = count_value(res, 0)
        transactions = [self.row_to_transaction(r) for r in all_rows(res, 1)]
        return transactions, total

    # ------------------------------------------------------------------
    # OCC Mutations
    # ------------------------------------------------------------------

    async def update_market_evolution_occ(
        self,
        waypoint_symbol: str,
        *,
        expected_version: int,
        new_trade_goods: Sequence[MarketTradeGood],
        expected_last_updated_at: datetime | None = None,
        now: datetime | None = None,
    ) -> MarketRecord:
        """Persist lazy `MarketSimulator.evolve_market` output guarded by `version` (and optional `last_updated_at`)."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        where_clauses = ["version = $expected_version"]
        params: dict[str, Any] = {
            "market_id": self.rid("market", waypoint_symbol),
            "expected_version": int(expected_version),
            "new_trade_goods": [g.model_dump(mode="json") for g in new_trade_goods],
            "now_iso": now_iso,
        }
        if expected_last_updated_at is not None:
            where_clauses.append("<datetime>last_updated_at = <datetime>$expected_last_updated_at")
            params["expected_last_updated_at"] = _ensure_utc(expected_last_updated_at).isoformat()

        where_sql = " AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;
        LET $updated = UPDATE $market_id SET
            trade_goods = $new_trade_goods,
            last_updated_at = $now_iso,
            version += 1
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($updated) == 0 {{
            THROW "CONFLICT:MARKET";
        }};
        SELECT * FROM $market_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(surql, params)
        (market_row,) = _extract_trailing_rows(outputs, 1)
        return self.row_to_record(market_row)

    async def execute_purchase_occ(
        self,
        *,
        agent_symbol: str,
        agent_version: int,
        ship_symbol: str,
        ship_version: int,
        waypoint_symbol: str,
        market_version: int,
        new_cargo: ShipCargo,
        new_trade_goods: Sequence[MarketTradeGood],
        transaction: MarketTransaction,
        now: datetime | None = None,
    ) -> MarketTradeExecutionResult:
        """Atomically deduct credits, add ship cargo checking capacity, update market goods, and log transaction."""
        if transaction.type != MarketTransactionType.PURCHASE:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Purchase transaction must have type PURCHASE (got {transaction.type}).",
                status_code=400,
            )
        if transaction.units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Purchase units must be >= 1.",
                status_code=400,
            )
        if transaction.waypointSymbol != waypoint_symbol or transaction.shipSymbol != ship_symbol:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Purchase transaction waypointSymbol/shipSymbol mismatch.",
                status_code=400,
            )
        validate_cargo_integrity(new_cargo)

        current_time = _ensure_utc(now or transaction.timestamp)
        now_iso = current_time.isoformat()

        surql = """
        BEGIN TRANSACTION;

        LET $ship_upd = UPDATE $ship_id SET
            cargo = $new_cargo,
            version += 1
        WHERE version = $ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND cargo.capacity = $cargo_capacity
          AND (cargo.units + $units) <= cargo.capacity
          AND (cargo.units + $units) = $new_cargo_units
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $total_price,
            version += 1
        WHERE version = $agent_version
          AND credits >= $total_price
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        LET $market_upd = UPDATE $market_id SET
            trade_goods = $new_trade_goods,
            last_updated_at = $now_iso,
            version += 1
        WHERE version = $market_version
          AND array::len(trade_goods[WHERE symbol = $trade_symbol]) > 0
        RETURN AFTER;
        IF array::len($market_upd) == 0 {
            THROW "CONFLICT:MARKET";
        };

        LET $_tx = CREATE $tx_id CONTENT $tx_doc;

        SELECT * FROM $agent_id LIMIT 1;
        SELECT * FROM $ship_id LIMIT 1;
        SELECT * FROM $market_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(
            surql,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "agent_version": int(agent_version),
                "ship_id": self.rid("ship", ship_symbol),
                "ship_version": int(ship_version),
                "waypoint_symbol": waypoint_symbol,
                "market_id": self.rid("market", waypoint_symbol),
                "market_version": int(market_version),
                "trade_symbol": str(transaction.tradeSymbol),
                "units": int(transaction.units),
                "total_price": int(transaction.totalPrice),
                "cargo_capacity": int(new_cargo.capacity),
                "new_cargo_units": int(new_cargo.units),
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_trade_goods": [g.model_dump(mode="json") for g in new_trade_goods],
                "now_iso": now_iso,
                "tx_id": self.rid("market_transaction", uuid4().hex),
                "tx_doc": self._transaction_to_doc(transaction),
            },
        )
        agent_row, ship_row, market_row = _extract_trailing_rows(outputs, 3)
        return MarketTradeExecutionResult(
            agent=AgentRepository._to_agent(agent_row),
            agent_version=int(agent_row.get("version", 1)),
            ship_record=ShipRepository.row_to_record(ship_row, now=current_time),
            market_record=self.row_to_record(market_row),
            transaction=transaction,
        )

    async def execute_sell_occ(
        self,
        *,
        agent_symbol: str,
        agent_version: int,
        ship_symbol: str,
        ship_version: int,
        waypoint_symbol: str,
        market_version: int,
        new_cargo: ShipCargo,
        new_trade_goods: Sequence[MarketTradeGood],
        transaction: MarketTransaction,
        now: datetime | None = None,
    ) -> MarketTradeExecutionResult:
        """Atomically credit agent, remove ship cargo checking inventory, update market goods, and log transaction."""
        if transaction.type != MarketTransactionType.SELL:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Sell transaction must have type SELL (got {transaction.type}).",
                status_code=400,
            )
        if transaction.units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Sell units must be >= 1.",
                status_code=400,
            )
        if transaction.waypointSymbol != waypoint_symbol or transaction.shipSymbol != ship_symbol:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Sell transaction waypointSymbol/shipSymbol mismatch.",
                status_code=400,
            )
        validate_cargo_integrity(new_cargo)

        current_time = _ensure_utc(now or transaction.timestamp)
        now_iso = current_time.isoformat()

        surql = """
        BEGIN TRANSACTION;

        LET $ship_upd = UPDATE $ship_id SET
            cargo = $new_cargo,
            version += 1
        WHERE version = $ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND cargo.capacity = $cargo_capacity
          AND cargo.units >= $units
          AND (cargo.units - $units) = $new_cargo_units
          AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= $units]) > 0
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits += $total_price,
            version += 1
        WHERE version = $agent_version
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        LET $market_upd = UPDATE $market_id SET
            trade_goods = $new_trade_goods,
            last_updated_at = $now_iso,
            version += 1
        WHERE version = $market_version
          AND array::len(trade_goods[WHERE symbol = $trade_symbol]) > 0
        RETURN AFTER;
        IF array::len($market_upd) == 0 {
            THROW "CONFLICT:MARKET";
        };

        LET $_tx = CREATE $tx_id CONTENT $tx_doc;

        SELECT * FROM $agent_id LIMIT 1;
        SELECT * FROM $ship_id LIMIT 1;
        SELECT * FROM $market_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(
            surql,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "agent_version": int(agent_version),
                "ship_id": self.rid("ship", ship_symbol),
                "ship_version": int(ship_version),
                "waypoint_symbol": waypoint_symbol,
                "market_id": self.rid("market", waypoint_symbol),
                "market_version": int(market_version),
                "trade_symbol": str(transaction.tradeSymbol),
                "units": int(transaction.units),
                "total_price": int(transaction.totalPrice),
                "cargo_capacity": int(new_cargo.capacity),
                "new_cargo_units": int(new_cargo.units),
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_trade_goods": [g.model_dump(mode="json") for g in new_trade_goods],
                "now_iso": now_iso,
                "tx_id": self.rid("market_transaction", uuid4().hex),
                "tx_doc": self._transaction_to_doc(transaction),
            },
        )
        agent_row, ship_row, market_row = _extract_trailing_rows(outputs, 3)
        return MarketTradeExecutionResult(
            agent=AgentRepository._to_agent(agent_row),
            agent_version=int(agent_row.get("version", 1)),
            ship_record=ShipRepository.row_to_record(ship_row, now=current_time),
            market_record=self.row_to_record(market_row),
            transaction=transaction,
        )

    async def execute_refuel_occ(
        self,
        *,
        agent_symbol: str,
        ship_symbol: str,
        ship_version: int,
        waypoint_symbol: str,
        new_fuel: ShipFuel,
        fuel_cargo_units: int,
        from_cargo: bool = False,
        new_cargo: ShipCargo | None = None,
        agent_version: int | None = None,
        market_version: int | None = None,
        new_trade_goods: Sequence[MarketTradeGood] | None = None,
        transaction: MarketTransaction | None = None,
        now: datetime | None = None,
    ) -> RefuelExecutionResult:
        """Atomically refuel a `DOCKED` ship either from a `MARKETPLACE` or from ship cargo (`from_cargo=True` at cost 0)."""
        if fuel_cargo_units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Refuel must consume at least 1 unit of FUEL (got {fuel_cargo_units}).",
                status_code=400,
            )
        if new_fuel.current > new_fuel.capacity:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Refueled current fuel ({new_fuel.current}) cannot exceed capacity ({new_fuel.capacity}).",
                status_code=400,
            )

        current_time = _ensure_utc(
            now or (transaction.timestamp if transaction is not None else datetime.now(UTC))
        )
        now_iso = current_time.isoformat()

        if from_cargo:
            if new_cargo is None:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "new_cargo is required when refueling with from_cargo=True.",
                    status_code=400,
                )
            validate_cargo_integrity(new_cargo)

            if transaction is None:
                tx = MarketTransaction(
                    waypointSymbol=waypoint_symbol,
                    shipSymbol=ship_symbol,
                    tradeSymbol=TradeSymbol.FUEL.value,
                    type=MarketTransactionType.PURCHASE,
                    units=int(fuel_cargo_units),
                    pricePerUnit=0,
                    totalPrice=0,
                    timestamp=current_time,
                )
            else:
                if (
                    transaction.type != MarketTransactionType.PURCHASE
                    or transaction.tradeSymbol != TradeSymbol.FUEL.value
                    or transaction.units != fuel_cargo_units
                    or transaction.pricePerUnit != 0
                    or transaction.totalPrice != 0
                    or transaction.waypointSymbol != waypoint_symbol
                    or transaction.shipSymbol != ship_symbol
                ):
                    raise AppError(
                        ErrorCode.VALIDATION_ERROR,
                        "fromCargo refuel transaction must be a 0-cost PURCHASE of FUEL matching units/ship/waypoint.",
                        status_code=400,
                    )
                tx = transaction

            surql = """
            BEGIN TRANSACTION;

            LET $agent_chk = SELECT id FROM $agent_id LIMIT 1;
            IF array::len($agent_chk) == 0 {
                THROW "CONFLICT:AGENT";
            };

            LET $ship_upd = UPDATE $ship_id SET
                fuel = $new_fuel,
                cargo = $new_cargo,
                version += 1
            WHERE version = $ship_version
              AND agent = $agent_id
              AND nav.status = 'DOCKED'
              AND nav.waypointSymbol = $waypoint_symbol
              AND fuel.capacity = $fuel_capacity
              AND fuel.current <= $new_fuel_current
              AND cargo.capacity = $cargo_capacity
              AND cargo.units >= $fuel_cargo_units
              AND (cargo.units - $fuel_cargo_units) = $new_cargo_units
              AND array::len(cargo.inventory[WHERE symbol = 'FUEL' AND units >= $fuel_cargo_units]) > 0
            RETURN AFTER;
            IF array::len($ship_upd) == 0 {
                THROW "CONFLICT:SHIP";
            };

            LET $_tx = CREATE $tx_id CONTENT $tx_doc;

            SELECT * FROM $agent_id LIMIT 1;
            SELECT * FROM $ship_id LIMIT 1;
            COMMIT TRANSACTION;
            """
            outputs = await self.execute_tx(
                surql,
                {
                    "agent_id": self.rid("agent", agent_symbol.upper()),
                    "ship_id": self.rid("ship", ship_symbol),
                    "ship_version": int(ship_version),
                    "waypoint_symbol": waypoint_symbol,
                    "fuel_capacity": int(new_fuel.capacity),
                    "new_fuel_current": int(new_fuel.current),
                    "new_fuel": new_fuel.model_dump(mode="json"),
                    "cargo_capacity": int(new_cargo.capacity),
                    "new_cargo_units": int(new_cargo.units),
                    "new_cargo": new_cargo.model_dump(mode="json"),
                    "fuel_cargo_units": int(fuel_cargo_units),
                    "tx_id": self.rid("market_transaction", uuid4().hex),
                    "tx_doc": self._transaction_to_doc(tx),
                },
            )
            agent_row, ship_row = _extract_trailing_rows(outputs, 2)
            return RefuelExecutionResult(
                agent=AgentRepository._to_agent(agent_row),
                agent_version=int(agent_row.get("version", 1)),
                ship_record=ShipRepository.row_to_record(ship_row, now=current_time),
                market_record=None,
                transaction=tx,
            )

        # Market refuel (`from_cargo=False`)
        if (
            agent_version is None
            or market_version is None
            or new_trade_goods is None
            or transaction is None
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Market refuel requires agent_version, market_version, new_trade_goods, and transaction.",
                status_code=400,
            )
        if (
            transaction.type != MarketTransactionType.PURCHASE
            or transaction.tradeSymbol != TradeSymbol.FUEL.value
            or transaction.units != fuel_cargo_units
            or transaction.waypointSymbol != waypoint_symbol
            or transaction.shipSymbol != ship_symbol
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Market refuel transaction must be a PURCHASE of FUEL matching fuel_cargo_units/ship/waypoint.",
                status_code=400,
            )

        surql = """
        BEGIN TRANSACTION;

        LET $ship_upd = UPDATE $ship_id SET
            fuel = $new_fuel,
            version += 1
        WHERE version = $ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND fuel.capacity = $fuel_capacity
          AND fuel.current <= $new_fuel_current
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $total_price,
            version += 1
        WHERE version = $agent_version
          AND credits >= $total_price
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        LET $market_upd = UPDATE $market_id SET
            trade_goods = $new_trade_goods,
            last_updated_at = $now_iso,
            version += 1
        WHERE version = $market_version
          AND array::len(trade_goods[WHERE symbol = 'FUEL']) > 0
        RETURN AFTER;
        IF array::len($market_upd) == 0 {
            THROW "CONFLICT:MARKET";
        };

        LET $_tx = CREATE $tx_id CONTENT $tx_doc;

        SELECT * FROM $agent_id LIMIT 1;
        SELECT * FROM $ship_id LIMIT 1;
        SELECT * FROM $market_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(
            surql,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "agent_version": int(agent_version),
                "ship_id": self.rid("ship", ship_symbol),
                "ship_version": int(ship_version),
                "waypoint_symbol": waypoint_symbol,
                "market_id": self.rid("market", waypoint_symbol),
                "market_version": int(market_version),
                "fuel_capacity": int(new_fuel.capacity),
                "new_fuel_current": int(new_fuel.current),
                "new_fuel": new_fuel.model_dump(mode="json"),
                "total_price": int(transaction.totalPrice),
                "new_trade_goods": [g.model_dump(mode="json") for g in new_trade_goods],
                "now_iso": now_iso,
                "tx_id": self.rid("market_transaction", uuid4().hex),
                "tx_doc": self._transaction_to_doc(transaction),
            },
        )
        agent_row, ship_row, market_row = _extract_trailing_rows(outputs, 3)
        return RefuelExecutionResult(
            agent=AgentRepository._to_agent(agent_row),
            agent_version=int(agent_row.get("version", 1)),
            ship_record=ShipRepository.row_to_record(ship_row, now=current_time),
            market_record=self.row_to_record(market_row),
            transaction=transaction,
        )

    async def execute_jettison_occ(
        self,
        *,
        agent_symbol: str,
        ship_symbol: str,
        ship_version: int,
        trade_symbol: TradeSymbol | str,
        units: int,
        new_cargo: ShipCargo,
        require_not_in_transit: bool = False,
        now: datetime | None = None,
    ) -> ShipRecord:
        """Atomically remove jettisoned units from `ship.cargo` guarded by OCC `version` and inventory check."""
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Jettison units must be >= 1 (got {units}).",
                status_code=400,
            )
        validate_cargo_integrity(new_cargo)
        sym = (
            trade_symbol.value
            if isinstance(trade_symbol, TradeSymbol)
            else TradeSymbol(str(trade_symbol)).value
        )

        status_clause = "AND nav.status != 'IN_TRANSIT'" if require_not_in_transit else ""
        surql = f"""
        BEGIN TRANSACTION;
        LET $ship_upd = UPDATE $ship_id SET
            cargo = $new_cargo,
            version += 1
        WHERE version = $ship_version
          AND agent = $agent_id
          AND cargo.capacity = $cargo_capacity
          AND cargo.units >= $units
          AND (cargo.units - $units) = $new_cargo_units
          AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= $units]) > 0
          {status_clause}
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {{
            THROW "CONFLICT:SHIP";
        }};
        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(
            surql,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "ship_id": self.rid("ship", ship_symbol),
                "ship_version": int(ship_version),
                "trade_symbol": sym,
                "units": int(units),
                "cargo_capacity": int(new_cargo.capacity),
                "new_cargo_units": int(new_cargo.units),
                "new_cargo": new_cargo.model_dump(mode="json"),
            },
        )
        (ship_row,) = _extract_trailing_rows(outputs, 1)
        return ShipRepository.row_to_record(ship_row, now=now)

    async def execute_transfer_occ(
        self,
        *,
        agent_symbol: str,
        from_ship_symbol: str,
        from_ship_version: int,
        to_ship_symbol: str,
        to_ship_version: int,
        waypoint_symbol: str,
        expected_status: ShipNavStatus,
        trade_symbol: TradeSymbol | str,
        units: int,
        new_from_cargo: ShipCargo,
        new_to_cargo: ShipCargo,
        now: datetime | None = None,
    ) -> TransferExecutionResult:
        """Atomically transfer cargo between two ships of the same agent at the same waypoint/status with dual OCC."""
        if from_ship_symbol == to_ship_symbol:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Cannot transfer cargo from a ship to itself.",
                status_code=400,
            )
        if expected_status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                "Cannot transfer cargo while ships are IN_TRANSIT.",
                status_code=400,
            )
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Transfer units must be >= 1 (got {units}).",
                status_code=400,
            )
        validate_cargo_integrity(new_from_cargo)
        validate_cargo_integrity(new_to_cargo)

        sym = (
            trade_symbol.value
            if isinstance(trade_symbol, TradeSymbol)
            else TradeSymbol(str(trade_symbol)).value
        )

        surql = """
        BEGIN TRANSACTION;

        LET $from_upd = UPDATE $from_ship_id SET
            cargo = $new_from_cargo,
            version += 1
        WHERE version = $from_ship_version
          AND agent = $agent_id
          AND nav.waypointSymbol = $waypoint_symbol
          AND nav.status = $expected_status
          AND cargo.capacity = $from_cargo_capacity
          AND cargo.units >= $units
          AND (cargo.units - $units) = $new_from_cargo_units
          AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= $units]) > 0
        RETURN AFTER;
        IF array::len($from_upd) == 0 {
            THROW "CONFLICT:SHIP_FROM";
        };

        LET $to_upd = UPDATE $to_ship_id SET
            cargo = $new_to_cargo,
            version += 1
        WHERE version = $to_ship_version
          AND agent = $agent_id
          AND nav.waypointSymbol = $waypoint_symbol
          AND nav.status = $expected_status
          AND cargo.capacity = $to_cargo_capacity
          AND (cargo.units + $units) <= cargo.capacity
          AND (cargo.units + $units) = $new_to_cargo_units
        RETURN AFTER;
        IF array::len($to_upd) == 0 {
            THROW "CONFLICT:SHIP_TO";
        };

        SELECT * FROM $from_ship_id LIMIT 1;
        SELECT * FROM $to_ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(
            surql,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "from_ship_id": self.rid("ship", from_ship_symbol),
                "from_ship_version": int(from_ship_version),
                "to_ship_id": self.rid("ship", to_ship_symbol),
                "to_ship_version": int(to_ship_version),
                "waypoint_symbol": waypoint_symbol,
                "expected_status": expected_status.value,
                "trade_symbol": sym,
                "units": int(units),
                "from_cargo_capacity": int(new_from_cargo.capacity),
                "new_from_cargo_units": int(new_from_cargo.units),
                "new_from_cargo": new_from_cargo.model_dump(mode="json"),
                "to_cargo_capacity": int(new_to_cargo.capacity),
                "new_to_cargo_units": int(new_to_cargo.units),
                "new_to_cargo": new_to_cargo.model_dump(mode="json"),
            },
        )
        from_row, to_row = _extract_trailing_rows(outputs, 2)
        return TransferExecutionResult(
            from_ship_record=ShipRepository.row_to_record(from_row, now=now),
            to_ship_record=ShipRepository.row_to_record(to_row, now=now),
        )

    # ------------------------------------------------------------------
    # Model Mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _transaction_to_doc(tx: MarketTransaction) -> dict[str, Any]:
        return {
            "waypoint_symbol": tx.waypointSymbol,
            "ship_symbol": tx.shipSymbol,
            "trade_symbol": str(tx.tradeSymbol),
            "type": tx.type.value,
            "units": int(tx.units),
            "price_per_unit": int(tx.pricePerUnit),
            "total_price": int(tx.totalPrice),
            "timestamp": _ensure_utc(tx.timestamp).isoformat(),
        }

    @staticmethod
    def row_to_transaction(row: dict[str, Any]) -> MarketTransaction:
        return MarketTransaction(
            waypointSymbol=str(row["waypoint_symbol"]),
            shipSymbol=str(row["ship_symbol"]),
            tradeSymbol=str(row["trade_symbol"]),
            type=MarketTransactionType(str(row["type"])),
            units=int(row["units"]),
            pricePerUnit=int(row["price_per_unit"]),
            totalPrice=int(row["total_price"]),
            timestamp=_parse_utc_datetime(row["timestamp"]),
        )

    @classmethod
    def row_to_record(cls, row: dict[str, Any]) -> MarketRecord:
        symbol = str(row["symbol"])
        system_symbol = str(row.get("system_symbol") or symbol.rsplit("-", 1)[0])
        return MarketRecord(
            symbol=symbol,
            system_symbol=system_symbol,
            exports=[TradeGood.model_validate(g) for g in row.get("exports", [])],
            imports=[TradeGood.model_validate(g) for g in row.get("imports", [])],
            exchange=[TradeGood.model_validate(g) for g in row.get("exchange", [])],
            trade_goods=[MarketTradeGood.model_validate(tg) for tg in row.get("trade_goods", [])],
            last_updated_at=_parse_utc_datetime(row["last_updated_at"]),
            version=int(row.get("version", 1)),
        )
