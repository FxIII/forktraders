"""Repository for Ships, OCC navigation/jump mutations, and lazy arrival persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import math
from typing import Any
from uuid import uuid4

from forktraders.db.repositories.base import (
    BaseRepository,
    all_rows,
    count_value,
    extract_id,
    first_row,
)
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.enums import ShipNavStatus, TradeSymbol
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipEngine,
    ShipFrame,
    ShipFuel,
    ShipNav,
    ShipReactor,
)
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import MarketTradeGood


@dataclass(frozen=True, slots=True)
class ShipRecord:
    """Hydrated Ship domain model paired with its owning agent symbol and OCC version."""

    ship: Ship
    agent_symbol: str
    version: int


@dataclass(frozen=True, slots=True)
class JumpAntimatterPurchase:
    """Atomic 1-unit ANTIMATTER purchase payload executed alongside a ship jump."""

    market_waypoint: str
    market_version: int
    agent_version: int
    new_trade_goods: list[MarketTradeGood]
    transaction: MarketTransaction


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _compute_cooldown_dict(
    ship_symbol: str,
    raw_cooldown: dict[str, Any] | None,
    now: datetime,
) -> dict[str, Any]:
    cd = raw_cooldown or {}
    total_seconds = max(0, int(cd.get("totalSeconds", 0)))
    raw_exp = cd.get("expiration")
    if raw_exp is None:
        return {
            "shipSymbol": str(cd.get("shipSymbol") or ship_symbol),
            "totalSeconds": total_seconds,
            "remainingSeconds": 0,
            "expiration": None,
        }

    exp_dt = datetime.fromisoformat(raw_exp) if isinstance(raw_exp, str) else raw_exp
    exp_utc = _ensure_utc(exp_dt)
    remaining = max(0, math.ceil((exp_utc - now).total_seconds()))
    return {
        "shipSymbol": str(cd.get("shipSymbol") or ship_symbol),
        "totalSeconds": total_seconds,
        "remainingSeconds": remaining,
        "expiration": exp_utc.isoformat(),
    }


def _extract_tx_row(outputs: list[Any]) -> dict[str, Any]:
    """Extract the final returned record dict from `execute_tx` outputs."""
    for item in reversed(outputs):
        if isinstance(item, list) and item and isinstance(item[0], dict):
            return item[0]
        if isinstance(item, dict):
            return item
    raise RuntimeError("Transaction completed without returning updated ship row")


class ShipRepository(BaseRepository):
    """Data access and single-roundtrip OCC transactions for ships."""

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get_ship_row(self, ship_symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("ship", ship_symbol)},
        )
        return first_row(res, 0)

    async def get_ship(
        self,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> Ship | None:
        row = await self.get_ship_row(ship_symbol)
        return self.row_to_ship(row, now=now) if row is not None else None

    async def get_ship_record(
        self,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ShipRecord | None:
        row = await self.get_ship_row(ship_symbol)
        return self.row_to_record(row, now=now) if row is not None else None

    async def get_agent_ship_row(
        self,
        agent_symbol: str,
        ship_symbol: str,
    ) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id WHERE agent = $agent_id LIMIT 1;",
            {
                "id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", agent_symbol.upper()),
            },
        )
        return first_row(res, 0)

    async def get_agent_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> Ship | None:
        row = await self.get_agent_ship_row(agent_symbol, ship_symbol)
        return self.row_to_ship(row, now=now) if row is not None else None

    async def get_agent_ship_record(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ShipRecord | None:
        row = await self.get_agent_ship_row(agent_symbol, ship_symbol)
        return self.row_to_record(row, now=now) if row is not None else None

    async def list_agent_ship_records(
        self,
        agent_symbol: str,
        page: int = 1,
        limit: int = 10,
        *,
        now: datetime | None = None,
    ) -> tuple[list[ShipRecord], int]:
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM ship WHERE agent = $agent_id GROUP ALL;
            SELECT * FROM ship
            WHERE agent = $agent_id
            ORDER BY symbol ASC
            LIMIT $limit START $offset;
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "limit": limit,
                "offset": offset,
            },
        )
        total = count_value(res, 0)
        records = [self.row_to_record(r, now=now) for r in all_rows(res, 1)]
        return records, total

    async def list_agent_ships(
        self,
        agent_symbol: str,
        page: int = 1,
        limit: int = 10,
        *,
        now: datetime | None = None,
    ) -> tuple[list[Ship], int]:
        records, total = await self.list_agent_ship_records(
            agent_symbol, page=page, limit=limit, now=now
        )
        return [rec.ship for rec in records], total

    # ------------------------------------------------------------------
    # Graph & Market Helpers
    # ------------------------------------------------------------------

    async def is_jump_connected(
        self,
        origin_waypoint: str,
        destination_waypoint: str,
    ) -> bool:
        """Check whether a `jump_connected` edge links `origin_waypoint` -> `destination_waypoint`."""
        res = await self.query(
            """
            SELECT id FROM jump_connected
            WHERE in = $origin_gate_id AND out = $dest_gate_id
            LIMIT 1;
            """,
            {
                "origin_gate_id": self.rid("waypoint", origin_waypoint),
                "dest_gate_id": self.rid("waypoint", destination_waypoint),
            },
        )
        return first_row(res, 0) is not None

    async def get_market_row(self, waypoint_symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("market", waypoint_symbol)},
        )
        return first_row(res, 0)

    # ------------------------------------------------------------------
    # OCC Mutations
    # ------------------------------------------------------------------

    async def update_ship_nav_occ(
        self,
        ship_symbol: str,
        *,
        expected_version: int,
        new_nav: ShipNav,
        expected_status: ShipNavStatus | None = None,
        now: datetime | None = None,
    ) -> ShipRecord:
        """Atomically update `ship.nav` with OCC version and optional status guard."""
        where_clauses = ["version = $expected_version"]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "nav": new_nav.model_dump(mode="json"),
            "expected_version": expected_version,
        }
        if expected_status is not None:
            where_clauses.append("nav.status = $expected_status")
            params["expected_status"] = expected_status.value

        where_sql = " AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;
        LET $updated = UPDATE $ship_id SET
            nav = $nav,
            version += 1
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($updated) == 0 {{
            THROW "CONFLICT:SHIP";
        }};
        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(surql, params)
        return self.row_to_record(_extract_tx_row(outputs), now=now)

    async def apply_transit_occ(
        self,
        ship_symbol: str,
        *,
        expected_version: int,
        new_nav: ShipNav,
        new_fuel: ShipFuel,
        fuel_consumed: int = 0,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        expected_status: ShipNavStatus = ShipNavStatus.IN_ORBIT,
        now: datetime | None = None,
    ) -> ShipRecord:
        """Atomically transition a ship into transit (`navigate` / `warp`) with OCC and fuel guard."""
        set_clauses = [
            "nav = $nav",
            "fuel = $fuel",
            "version += 1",
        ]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "nav": new_nav.model_dump(mode="json"),
            "fuel": new_fuel.model_dump(mode="json"),
            "expected_version": expected_version,
            "expected_status": expected_status.value,
            "fuel_consumed": max(0, int(fuel_consumed)),
        }
        if new_frame is not None:
            set_clauses.append("frame = $frame")
            params["frame"] = new_frame.model_dump(mode="json")
        if new_reactor is not None:
            set_clauses.append("reactor = $reactor")
            params["reactor"] = new_reactor.model_dump(mode="json")
        if new_engine is not None:
            set_clauses.append("engine = $engine")
            params["engine"] = new_engine.model_dump(mode="json")

        set_sql = ",\n            ".join(set_clauses)
        surql = f"""
        BEGIN TRANSACTION;
        LET $updated = UPDATE $ship_id SET
            {set_sql}
        WHERE version = $expected_version
          AND nav.status = $expected_status
          AND fuel.current >= $fuel_consumed
        RETURN AFTER;
        IF array::len($updated) == 0 {{
            THROW "CONFLICT:SHIP";
        }};
        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(surql, params)
        return self.row_to_record(_extract_tx_row(outputs), now=now)

    async def update_flight_mode_occ(
        self,
        ship_symbol: str,
        *,
        expected_version: int,
        new_nav: ShipNav,
        new_fuel: ShipFuel | None = None,
        additional_fuel_consumed: int = 0,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        expected_status: ShipNavStatus | None = None,
        now: datetime | None = None,
    ) -> ShipRecord:
        """Atomically update `flightMode` (and optional mid-transit recalculation) with OCC."""
        set_clauses = [
            "nav = $nav",
            "version += 1",
        ]
        where_clauses = ["version = $expected_version"]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "nav": new_nav.model_dump(mode="json"),
            "expected_version": expected_version,
        }
        if expected_status is not None:
            where_clauses.append("nav.status = $expected_status")
            params["expected_status"] = expected_status.value
        if new_fuel is not None:
            set_clauses.append("fuel = $fuel")
            params["fuel"] = new_fuel.model_dump(mode="json")
        if additional_fuel_consumed > 0:
            where_clauses.append("fuel.current >= $additional_fuel_consumed")
            params["additional_fuel_consumed"] = int(additional_fuel_consumed)
        if new_frame is not None:
            set_clauses.append("frame = $frame")
            params["frame"] = new_frame.model_dump(mode="json")
        if new_reactor is not None:
            set_clauses.append("reactor = $reactor")
            params["reactor"] = new_reactor.model_dump(mode="json")
        if new_engine is not None:
            set_clauses.append("engine = $engine")
            params["engine"] = new_engine.model_dump(mode="json")

        set_sql = ",\n            ".join(set_clauses)
        where_sql = " AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;
        LET $updated = UPDATE $ship_id SET
            {set_sql}
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($updated) == 0 {{
            THROW "CONFLICT:SHIP";
        }};
        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(surql, params)
        return self.row_to_record(_extract_tx_row(outputs), now=now)

    async def apply_jump_occ(
        self,
        ship_symbol: str,
        *,
        agent_symbol: str,
        expected_version: int,
        origin_waypoint: str,
        destination_waypoint: str,
        destination_system: str,
        new_nav: ShipNav,
        new_cooldown: Cooldown,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        antimatter_purchase: JumpAntimatterPurchase | None = None,
        require_antimatter: bool = False,
        now: datetime | None = None,
    ) -> ShipRecord:
        """Atomically execute a Jump Gate jump with OCC, graph edge check, optional ANTIMATTER market purchase, and `visited_system` edge."""
        if require_antimatter and antimatter_purchase is None:
            raise AppError(
                ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND,
                "Local jump gate market must trade ANTIMATTER to execute a jump.",
                status_code=400,
            )

        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        set_clauses = [
            "nav = $nav",
            "cooldown = $cooldown",
            "version += 1",
        ]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "agent_id": self.rid("agent", agent_symbol.upper()),
            "origin_gate_id": self.rid("waypoint", origin_waypoint),
            "dest_gate_id": self.rid("waypoint", destination_waypoint),
            "dest_system_id": self.rid("system", destination_system),
            "origin_waypoint": origin_waypoint,
            "expected_version": expected_version,
            "nav": new_nav.model_dump(mode="json"),
            "cooldown": {
                "shipSymbol": ship_symbol,
                "totalSeconds": max(0, int(new_cooldown.totalSeconds)),
                "expiration": (
                    _ensure_utc(new_cooldown.expiration).isoformat()
                    if new_cooldown.expiration is not None
                    else None
                ),
            },
            "now_iso": now_iso,
        }
        if new_frame is not None:
            set_clauses.append("frame = $frame")
            params["frame"] = new_frame.model_dump(mode="json")
        if new_reactor is not None:
            set_clauses.append("reactor = $reactor")
            params["reactor"] = new_reactor.model_dump(mode="json")
        if new_engine is not None:
            set_clauses.append("engine = $engine")
            params["engine"] = new_engine.model_dump(mode="json")

        market_block = ""
        if antimatter_purchase is not None:
            tx = antimatter_purchase.transaction
            if tx.tradeSymbol != TradeSymbol.ANTIMATTER.value or tx.units != 1:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Jump gate purchase must consume exactly 1 unit of ANTIMATTER.",
                    status_code=400,
                )
            params.update(
                {
                    "agent_version": antimatter_purchase.agent_version,
                    "total_price": int(tx.totalPrice),
                    "market_id": self.rid("market", antimatter_purchase.market_waypoint),
                    "market_version": antimatter_purchase.market_version,
                    "new_trade_goods": [
                        g.model_dump(mode="json") for g in antimatter_purchase.new_trade_goods
                    ],
                    "tx_id": self.rid("market_transaction", uuid4().hex),
                    "tx_doc": {
                        "waypoint_symbol": tx.waypointSymbol,
                        "ship_symbol": tx.shipSymbol,
                        "trade_symbol": tx.tradeSymbol,
                        "type": tx.type.value,
                        "units": int(tx.units),
                        "price_per_unit": int(tx.pricePerUnit),
                        "total_price": int(tx.totalPrice),
                        "timestamp": _ensure_utc(tx.timestamp).isoformat(),
                    },
                }
            )
            market_block = """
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
          AND array::len(trade_goods[WHERE symbol = 'ANTIMATTER']) > 0
        RETURN AFTER;
        IF array::len($market_upd) == 0 {
            THROW "CONFLICT:MARKET";
        };

        CREATE $tx_id CONTENT $tx_doc;
            """

        set_sql = ",\n            ".join(set_clauses)
        surql = f"""
        BEGIN TRANSACTION;

        LET $conn = SELECT id FROM jump_connected
                    WHERE in = $origin_gate_id AND out = $dest_gate_id
                    LIMIT 1;
        IF array::len($conn) == 0 {{
            THROW "CONFLICT:JUMP_GATE_NOT_CONNECTED";
        }};

        LET $ship_upd = UPDATE $ship_id SET
            {set_sql}
        WHERE version = $expected_version
          AND nav.status = 'IN_ORBIT'
          AND nav.waypointSymbol = $origin_waypoint
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {{
            THROW "CONFLICT:SHIP";
        }};
        {market_block}
        LET $visited = SELECT id FROM visited_system
                       WHERE in = $agent_id AND out = $dest_system_id
                       LIMIT 1;
        IF array::len($visited) == 0 {{
            RELATE $agent_id->visited_system->$dest_system_id SET first_visited_at = $now_iso;
        }};

        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(surql, params)
        return self.row_to_record(_extract_tx_row(outputs), now=current_time)

    async def reconcile_arrival_occ(
        self,
        ship_symbol: str,
        *,
        agent_symbol: str,
        expected_version: int,
        destination_waypoint: str,
        destination_system: str,
        now: datetime | None = None,
    ) -> ShipRecord:
        """Atomically transition an arrived ship from `IN_TRANSIT` -> `IN_ORBIT` and record `visited_system`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        surql = """
        BEGIN TRANSACTION;

        LET $updated = UPDATE $ship_id SET
            nav.status = 'IN_ORBIT',
            nav.waypointSymbol = $dest_waypoint,
            nav.systemSymbol = $dest_system,
            version += 1
        WHERE version = $expected_version
          AND nav.status = 'IN_TRANSIT'
          AND <datetime>nav.route.arrival <= <datetime>$now_iso
        RETURN AFTER;
        IF array::len($updated) == 0 {
            THROW "CONFLICT:SHIP_RECONCILE";
        };

        LET $visited = SELECT id FROM visited_system
                       WHERE in = $agent_id AND out = $dest_system_id
                       LIMIT 1;
        IF array::len($visited) == 0 {
            RELATE $agent_id->visited_system->$dest_system_id SET first_visited_at = $now_iso;
        };

        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "dest_waypoint": destination_waypoint,
                "dest_system": destination_system,
                "dest_system_id": self.rid("system", destination_system),
                "expected_version": expected_version,
                "now_iso": now_iso,
            },
        )
        return self.row_to_record(_extract_tx_row(outputs), now=current_time)

    # ------------------------------------------------------------------
    # Model Mappers
    # ------------------------------------------------------------------

    @classmethod
    def row_to_ship(
        cls,
        row: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> Ship:
        current_time = _ensure_utc(now or datetime.now(UTC))
        symbol = str(row["symbol"])
        cooldown = _compute_cooldown_dict(symbol, row.get("cooldown"), current_time)
        return Ship.model_validate(
            {
                "symbol": symbol,
                "registration": row["registration"],
                "nav": row["nav"],
                "crew": row["crew"],
                "frame": row["frame"],
                "reactor": row["reactor"],
                "engine": row["engine"],
                "modules": row.get("modules", []),
                "mounts": row.get("mounts", []),
                "cargo": row["cargo"],
                "fuel": row["fuel"],
                "cooldown": cooldown,
            }
        )

    @classmethod
    def row_to_record(
        cls,
        row: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> ShipRecord:
        ship = cls.row_to_ship(row, now=now)
        agent_symbol = extract_id(row["agent"])
        version = int(row.get("version", 1))
        return ShipRecord(ship=ship, agent_symbol=agent_symbol, version=version)
