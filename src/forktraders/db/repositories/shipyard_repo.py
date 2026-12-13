"""Repository for Shipyards, ship purchases, repairs, scrapping, and module/mount modifications."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from forktraders.db.repositories.base import (
    BaseRepository,
    OCCConflictError,
    all_rows,
    extract_id,
    first_row,
    scalar_list,
)
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ComponentHealth, RepairQuote, ScrapQuote
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ShipCrewRotation,
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
    TradeSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipCargoItem,
    ShipCrew,
    ShipEngine,
    ShipFrame,
    ShipFuel,
    ShipFuelConsumed,
    ShipModule,
    ShipMount,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipReactor,
    ShipRegistration,
)
from forktraders.schemas.transactions import (
    RepairTransaction,
    ScrapTransaction,
    ShipModificationTransaction,
    ShipyardTransaction,
)
from forktraders.schemas.world import (
    Shipyard,
    ShipyardShip,
    ShipyardShipType,
    Waypoint,
)

SHIP_TYPE_DEFAULT_ROLE: dict[ShipType, ShipRole] = {
    ShipType.SHIP_PROBE: ShipRole.SATELLITE,
    ShipType.SHIP_MINING_DRONE: ShipRole.EXCAVATOR,
    ShipType.SHIP_SIPHON_DRONE: ShipRole.HARVESTER,
    ShipType.SHIP_INTERCEPTOR: ShipRole.INTERCEPTOR,
    ShipType.SHIP_LIGHT_HAULER: ShipRole.HAULER,
    ShipType.SHIP_COMMAND_FRIGATE: ShipRole.COMMAND,
    ShipType.SHIP_EXPLORER: ShipRole.EXPLORER,
    ShipType.SHIP_HEAVY_FREIGHTER: ShipRole.HAULER,
    ShipType.SHIP_LIGHT_SHUTTLE: ShipRole.TRANSPORT,
    ShipType.SHIP_ORE_HOUND: ShipRole.EXCAVATOR,
    ShipType.SHIP_REFINING_FREIGHTER: ShipRole.REFINERY,
    ShipType.SHIP_SURVEYOR: ShipRole.SURVEYOR,
    ShipType.SHIP_BULK_FREIGHTER: ShipRole.HAULER,
}


@dataclass(frozen=True, slots=True)
class ShipyardRecord:
    """Hydrated internal Shipyard state paired with evolution timestamp, OCC version, and presence flag."""

    shipyard: Shipyard
    system_symbol: str
    last_updated_at: datetime
    version: int
    has_agent_ship_present: bool = False


@dataclass(frozen=True, slots=True)
class PurchaseShipResult:
    """Atomic result of `execute_purchase_ship_occ`."""

    agent: Agent
    ship: Ship
    transaction: ShipyardTransaction
    shipyard_record: ShipyardRecord
    agent_version: int
    ship_version: int


@dataclass(frozen=True, slots=True)
class RepairShipResult:
    """Atomic result of `execute_repair_occ`."""

    agent: Agent
    ship: Ship
    transaction: RepairTransaction
    agent_version: int
    ship_version: int


@dataclass(frozen=True, slots=True)
class ScrapShipResult:
    """Atomic result of `execute_scrap_occ`."""

    agent: Agent
    transaction: ScrapTransaction
    agent_version: int


@dataclass(frozen=True, slots=True)
class ShipModuleModificationResult:
    """Atomic result of `execute_module_install_occ` or `execute_module_remove_occ`."""

    agent: Agent
    ship: Ship
    modules: list[ShipModule]
    cargo: ShipCargo
    transaction: ShipModificationTransaction
    agent_version: int
    ship_version: int


@dataclass(frozen=True, slots=True)
class ShipMountModificationResult:
    """Atomic result of `execute_mount_install_occ` or `execute_mount_remove_occ`."""

    agent: Agent
    ship: Ship
    mounts: list[ShipMount]
    cargo: ShipCargo
    transaction: ShipModificationTransaction
    agent_version: int
    ship_version: int


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_datetime(raw: datetime | str) -> datetime:
    if isinstance(raw, datetime):
        return _ensure_utc(raw)
    return _ensure_utc(datetime.fromisoformat(raw))


def _clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def _extract_tx_bundle(outputs: list[Any]) -> dict[str, Any]:
    """Extract the final returned bundle dict from `execute_tx` outputs."""
    for item in reversed(outputs):
        if isinstance(item, dict):
            return item
        if isinstance(item, list) and item and isinstance(item[0], dict):
            return item[0]
    raise RuntimeError("Transaction completed without returning result bundle")


def _row_to_agent(row: dict[str, Any]) -> Agent:
    account_id = row.get("account_id") or extract_id(row["account"])
    return Agent(
        accountId=str(account_id),
        symbol=str(row["symbol"]),
        headquarters=str(row["headquarters"]),
        credits=int(row["credits"]),
        startingFaction=str(row["starting_faction"]),
        shipCount=int(row["ship_count"]),
    )


def _ship_to_doc(ship: Ship) -> dict[str, Any]:
    dumped = ship.model_dump(mode="json")
    return {
        "symbol": ship.symbol,
        "registration": dumped["registration"],
        "nav": dumped["nav"],
        "crew": dumped["crew"],
        "frame": dumped["frame"],
        "reactor": dumped["reactor"],
        "engine": dumped["engine"],
        "modules": dumped["modules"],
        "mounts": dumped["mounts"],
        "cargo": dumped["cargo"],
        "fuel": dumped["fuel"],
        "cooldown": {
            "shipSymbol": ship.symbol,
            "totalSeconds": max(0, int(ship.cooldown.totalSeconds)),
            "expiration": (
                _ensure_utc(ship.cooldown.expiration).isoformat()
                if ship.cooldown.expiration is not None
                else None
            ),
        },
        "version": 1,
    }


def _parse_ship_seq(agent_symbol: str, ship_symbol: str) -> int:
    prefix = f"{agent_symbol.upper()}-"
    upper_ship = ship_symbol.upper()
    if upper_ship.startswith(prefix):
        suffix = upper_ship[len(prefix) :]
        if suffix.isdigit():
            return int(suffix)
    return 0


def build_ship_from_listing(
    *,
    ship_symbol: str,
    faction_symbol: str,
    listing: ShipyardShip,
    waypoint_symbol: str,
    system_symbol: str,
    waypoint_type: WaypointType,
    waypoint_x: int,
    waypoint_y: int,
    now: datetime,
    role: ShipRole | None = None,
) -> Ship:
    """Build a newly purchased `DOCKED` `Ship` at a shipyard waypoint from a `ShipyardShip` listing."""
    resolved_role = role or SHIP_TYPE_DEFAULT_ROLE.get(listing.type, ShipRole.COMMAND)
    route_wp = ShipNavRouteWaypoint(
        symbol=waypoint_symbol,
        type=waypoint_type,
        systemSymbol=system_symbol,
        x=waypoint_x,
        y=waypoint_y,
    )
    cargo_capacity = sum(
        int(mod.capacity or 0)
        for mod in listing.modules
        if "CARGO_HOLD" in mod.symbol.value
    )
    fuel_capacity = listing.frame.fuelCapacity
    crew_current = min(listing.crew.capacity, max(0, listing.crew.required))

    return Ship(
        symbol=ship_symbol,
        registration=ShipRegistration(
            name=ship_symbol,
            factionSymbol=faction_symbol,
            role=resolved_role,
        ),
        nav=ShipNav(
            systemSymbol=system_symbol,
            waypointSymbol=waypoint_symbol,
            route=ShipNavRoute(
                destination=route_wp,
                origin=route_wp,
                departureTime=now,
                arrival=now,
            ),
            status=ShipNavStatus.DOCKED,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        crew=ShipCrew(
            current=crew_current,
            required=listing.crew.required,
            capacity=listing.crew.capacity,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=listing.frame.model_copy(deep=True),
        reactor=listing.reactor.model_copy(deep=True),
        engine=listing.engine.model_copy(deep=True),
        modules=[m.model_copy(deep=True) for m in listing.modules],
        mounts=[m.model_copy(deep=True) for m in listing.mounts],
        cargo=ShipCargo(
            capacity=cargo_capacity,
            units=0,
            inventory=[],
        ),
        fuel=ShipFuel(
            current=fuel_capacity,
            capacity=fuel_capacity,
            consumed=ShipFuelConsumed(amount=0, timestamp=now),
        ),
        cooldown=Cooldown(
            shipSymbol=ship_symbol,
            totalSeconds=0,
            remainingSeconds=0,
            expiration=None,
        ),
    )


def _total_power_used(
    frame: ShipFrame,
    reactor: ShipReactor,
    engine: ShipEngine,
    modules: Sequence[ShipModule],
    mounts: Sequence[ShipMount],
) -> int:
    return (
        int(frame.requirements.power or 0)
        + int(reactor.requirements.power or 0)
        + int(engine.requirements.power or 0)
        + sum(int(m.requirements.power or 0) for m in modules)
        + sum(int(m.requirements.power or 0) for m in mounts)
    )


def _total_component_crew(
    frame: ShipFrame,
    reactor: ShipReactor,
    engine: ShipEngine,
    modules: Sequence[ShipModule],
    mounts: Sequence[ShipMount],
) -> int:
    return (
        int(frame.requirements.crew or 0)
        + int(reactor.requirements.crew or 0)
        + int(engine.requirements.crew or 0)
        + sum(int(m.requirements.crew or 0) for m in modules)
        + sum(int(m.requirements.crew or 0) for m in mounts)
    )


def _module_slots_used(modules: Sequence[ShipModule]) -> int:
    return sum(int(m.requirements.slots or 0) for m in modules)


def _mounting_points_used(mounts: Sequence[ShipMount]) -> int:
    return sum(
        int(m.requirements.slots if m.requirements.slots is not None else 1)
        for m in mounts
    )


def _module_cargo_capacity_delta(module: ShipModule) -> int:
    if "CARGO_HOLD" in module.symbol.value:
        return int(module.capacity or 0)
    return 0


def _module_crew_capacity_delta(module: ShipModule) -> int:
    if module.symbol == ShipModuleSymbol.MODULE_CREW_QUARTERS_I:
        return int(module.capacity or 0)
    return 0


def _remove_cargo_unit(
    cargo: ShipCargo,
    trade_symbol: TradeSymbol,
    *,
    capacity_delta: int = 0,
) -> ShipCargo:
    found = False
    new_inventory: list[ShipCargoItem] = []
    for item in cargo.inventory:
        if not found and item.symbol == trade_symbol:
            found = True
            if item.units > 1:
                new_inventory.append(item.model_copy(update={"units": item.units - 1}))
        else:
            new_inventory.append(item)

    if not found:
        raise AppError(
            ErrorCode.SHIP_CARGO_MISSING,
            f"Ship cargo does not contain {trade_symbol.value!r}.",
            status_code=400,
            data={"tradeSymbol": trade_symbol.value},
        )

    new_units = sum(i.units for i in new_inventory)
    new_capacity = max(0, cargo.capacity + capacity_delta)
    if new_units > new_capacity:
        raise AppError(
            ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT,
            f"Cargo units ({new_units}) exceed updated capacity ({new_capacity}).",
            status_code=400,
            data={"cargoUnits": new_units, "cargoCapacity": new_capacity},
        )
    return ShipCargo(capacity=new_capacity, units=new_units, inventory=new_inventory)


def _add_cargo_unit(
    cargo: ShipCargo,
    *,
    trade_symbol: TradeSymbol,
    name: str,
    description: str,
    capacity_delta: int = 0,
) -> ShipCargo:
    new_capacity = cargo.capacity + capacity_delta
    new_units = cargo.units + 1
    if new_capacity < 0 or new_units > new_capacity:
        raise AppError(
            ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT,
            f"Insufficient cargo capacity to store {trade_symbol.value!r} "
            f"(required {new_units}, available capacity {max(0, new_capacity)}).",
            status_code=400,
            data={
                "tradeSymbol": trade_symbol.value,
                "requiredUnits": new_units,
                "cargoCapacity": max(0, new_capacity),
            },
        )

    merged = False
    new_inventory: list[ShipCargoItem] = []
    for item in cargo.inventory:
        if not merged and item.symbol == trade_symbol:
            merged = True
            new_inventory.append(item.model_copy(update={"units": item.units + 1}))
        else:
            new_inventory.append(item)

    if not merged:
        new_inventory.append(
            ShipCargoItem(
                symbol=trade_symbol,
                name=name,
                description=description,
                units=1,
            )
        )

    return ShipCargo(
        capacity=new_capacity,
        units=sum(i.units for i in new_inventory),
        inventory=new_inventory,
    )


class ShipyardRepository(BaseRepository):
    """Data access and single-roundtrip SurrealQL OCC transactions for shipyards and ship modifications."""

    # ------------------------------------------------------------------
    # Reads & Visibility
    # ------------------------------------------------------------------

    async def get_shipyard_row(self, waypoint_symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("shipyard", waypoint_symbol)},
        )
        return first_row(res, 0)

    async def has_agent_ship_present(
        self,
        agent_symbol: str,
        waypoint_symbol: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Check whether `agent_symbol` has a ship physically or lazily arrived at `waypoint_symbol`."""
        normalized_agent = agent_symbol.strip().upper()
        if not normalized_agent:
            return False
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
                "agent_id": self.rid("agent", normalized_agent),
                "waypoint_symbol": waypoint_symbol,
                "now_iso": now_iso,
            },
        )
        return first_row(res, 0) is not None

    async def get_shipyard_record(
        self,
        waypoint_symbol: str,
        *,
        agent_symbol: str | None = None,
        include_transactions: bool = True,
        transaction_limit: int = 20,
        now: datetime | None = None,
    ) -> ShipyardRecord | None:
        """Fetch full internal `ShipyardRecord` (`last_updated_at`, `version`, and lazy `has_agent_ship_present`)."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper() if agent_symbol else ""

        params: dict[str, Any] = {
            "shipyard_id": self.rid("shipyard", waypoint_symbol),
            "waypoint_symbol": waypoint_symbol,
            "tx_limit": max(1, int(transaction_limit)),
        }
        statements = ["SELECT * FROM $shipyard_id LIMIT 1;"]
        if include_transactions:
            statements.append(
                """
                SELECT * FROM shipyard_transaction
                WHERE waypoint_symbol = $waypoint_symbol
                ORDER BY timestamp DESC
                LIMIT $tx_limit;
                """
            )
        if normalized_agent:
            params["agent_id"] = self.rid("agent", normalized_agent)
            params["now_iso"] = now_iso
            statements.append(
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
                """
            )

        res = await self.query("\n".join(statements), params)
        row = first_row(res, 0)
        if row is None:
            return None

        stmt_cursor = 1
        transactions: list[ShipyardTransaction] | None = None
        if include_transactions:
            transactions = [self._to_shipyard_transaction(r) for r in all_rows(res, stmt_cursor)]
            stmt_cursor += 1

        present = False
        if normalized_agent:
            present = first_row(res, stmt_cursor) is not None

        return self._row_to_shipyard_record(
            row,
            transactions=transactions,
            has_agent_ship_present=present,
        )

    async def get_shipyard(
        self,
        waypoint_symbol: str,
        *,
        agent_symbol: str | None = None,
        include_details: bool | None = None,
        transaction_limit: int = 20,
        now: datetime | None = None,
    ) -> Shipyard | None:
        """Fetch `Shipyard` projected according to SpaceTraders v2.3.0 fog-of-war presence rules.

        `shipTypes` and `modificationsFee` are always visible; `ships` and `transactions`
        are included only when `include_details=True` or when `agent_symbol` has at least
        one ship present at `waypoint_symbol` (including lazy `IN_TRANSIT` arrival).
        """
        need_presence = include_details is None and bool(agent_symbol and agent_symbol.strip())
        rec = await self.get_shipyard_record(
            waypoint_symbol,
            agent_symbol=agent_symbol if need_presence else None,
            include_transactions=True,
            transaction_limit=transaction_limit,
            now=now,
        )
        if rec is None:
            return None

        show_details = (
            include_details
            if include_details is not None
            else (rec.has_agent_ship_present if need_presence else False)
        )
        if show_details:
            return Shipyard(
                symbol=rec.shipyard.symbol,
                shipTypes=rec.shipyard.shipTypes,
                ships=list(rec.shipyard.ships or []),
                transactions=list(rec.shipyard.transactions or []),
                modificationsFee=rec.shipyard.modificationsFee,
            )
        return Shipyard(
            symbol=rec.shipyard.symbol,
            shipTypes=rec.shipyard.shipTypes,
            ships=None,
            transactions=None,
            modificationsFee=rec.shipyard.modificationsFee,
        )

    async def get_recent_transactions(
        self,
        waypoint_symbol: str,
        *,
        limit: int = 20,
        since: datetime | None = None,
    ) -> list[ShipyardTransaction]:
        """Return recent `ShipyardTransaction` records for `waypoint_symbol` ordered newest-first."""
        params: dict[str, Any] = {
            "waypoint_symbol": waypoint_symbol,
            "limit": max(1, int(limit)),
        }
        if since is not None:
            params["since_iso"] = _ensure_utc(since).isoformat()
            surql = """
            SELECT * FROM shipyard_transaction
            WHERE waypoint_symbol = $waypoint_symbol
              AND <datetime>timestamp >= <datetime>$since_iso
            ORDER BY timestamp DESC
            LIMIT $limit;
            """
        else:
            surql = """
            SELECT * FROM shipyard_transaction
            WHERE waypoint_symbol = $waypoint_symbol
            ORDER BY timestamp DESC
            LIMIT $limit;
            """
        res = await self.query(surql, params)
        return [self._to_shipyard_transaction(r) for r in all_rows(res, 0)]

    async def list_ship_ledger_events(
        self,
        waypoint_symbol: str | None = None,
        *,
        ship_symbol: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Query unified `ship_ledger_event` entries (`REPAIR`, `SCRAP`, `MODIFICATION`, `CHART`)."""
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": max(1, int(limit))}
        if waypoint_symbol is not None:
            clauses.append("waypoint_symbol = $waypoint_symbol")
            params["waypoint_symbol"] = waypoint_symbol
        if ship_symbol is not None:
            clauses.append("ship_symbol = $ship_symbol")
            params["ship_symbol"] = ship_symbol
        if kind is not None:
            clauses.append("kind = $kind")
            params["kind"] = kind.upper()

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        res = await self.query(
            f"""
            SELECT * FROM ship_ledger_event
            {where_sql}
            ORDER BY timestamp DESC
            LIMIT $limit;
            """,
            params,
        )
        return all_rows(res, 0)

    async def get_catalog_item(self, symbol: str) -> dict[str, Any] | None:
        """Fetch `catalog_item:<symbol>` (`kind`: `GOOD` | `MODULE` | `MOUNT`, `symbol`, `payload`)."""
        normalized = symbol.strip().upper()
        if not normalized:
            return None
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("catalog_item", normalized)},
        )
        return first_row(res, 0)

    async def get_catalog_module(self, symbol: ShipModuleSymbol | str) -> ShipModule | None:
        """Fetch and validate a `MODULE` item from `catalog_item:<symbol>`."""
        key = symbol.value if isinstance(symbol, ShipModuleSymbol) else str(symbol).strip().upper()
        row = await self.get_catalog_item(key)
        if row is None or row.get("kind") != "MODULE":
            return None
        return ShipModule.model_validate(row["payload"])

    async def get_catalog_mount(self, symbol: ShipMountSymbol | str) -> ShipMount | None:
        """Fetch and validate a `MOUNT` item from `catalog_item:<symbol>`."""
        key = symbol.value if isinstance(symbol, ShipMountSymbol) else str(symbol).strip().upper()
        row = await self.get_catalog_item(key)
        if row is None or row.get("kind") != "MOUNT":
            return None
        return ShipMount.model_validate(row["payload"])

    async def get_catalog_good(self, symbol: TradeSymbol | str) -> TradeGood | None:
        """Fetch and validate a `GOOD` item from `catalog_item:<symbol>`."""
        key = symbol.value if isinstance(symbol, TradeSymbol) else str(symbol).strip().upper()
        row = await self.get_catalog_item(key)
        if row is None or row.get("kind") != "GOOD":
            return None
        return TradeGood.model_validate(row["payload"])

    async def next_agent_ship_symbol(
        self,
        agent_symbol: str,
        *,
        agent_row: dict[str, Any] | None = None,
    ) -> str:
        """Compute the next collision-free `<AGENT>-<N>` ship symbol for `agent_symbol`."""
        normalized = agent_symbol.strip().upper()
        agent_id = self.rid("agent", normalized)
        if agent_row is None:
            res = await self.query(
                """
                SELECT ship_count, last_ship_number FROM $agent_id LIMIT 1;
                SELECT VALUE symbol FROM ship WHERE agent = $agent_id;
                """,
                {"agent_id": agent_id},
            )
            a_row = first_row(res, 0) or {}
            existing_symbols = [str(s) for s in scalar_list(res, 1) if s]
        else:
            a_row = agent_row
            res = await self.query(
                "SELECT VALUE symbol FROM ship WHERE agent = $agent_id;",
                {"agent_id": agent_id},
            )
            existing_symbols = [str(s) for s in scalar_list(res, 0) if s]

        max_existing = max(
            (_parse_ship_seq(normalized, sym) for sym in existing_symbols),
            default=0,
        )
        ship_count = int(a_row.get("ship_count", 0))
        last_num = int(a_row.get("last_ship_number") or 0)
        next_num = max(max_existing, ship_count, last_num) + 1
        return f"{normalized}-{next_num}"

    # ------------------------------------------------------------------
    # OCC Mutations
    # ------------------------------------------------------------------

    async def update_shipyard_evolution_occ(
        self,
        waypoint_symbol: str,
        *,
        expected_version: int,
        new_ships: Sequence[ShipyardShip],
        expected_last_updated_at: datetime | None = None,
        now: datetime | None = None,
    ) -> ShipyardRecord:
        """Persist lazy `evolve_shipyard` updates guarded by OCC `version` (and optional `last_updated_at`)."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        where_clauses = ["version = $expected_version"]
        params: dict[str, Any] = {
            "shipyard_id": self.rid("shipyard", waypoint_symbol),
            "expected_version": int(expected_version),
            "new_ships": [s.model_dump(mode="json") for s in new_ships],
            "now_iso": now_iso,
        }
        if expected_last_updated_at is not None:
            where_clauses.append("<datetime>last_updated_at = <datetime>$expected_last_updated_iso")
            params["expected_last_updated_iso"] = _ensure_utc(expected_last_updated_at).isoformat()

        where_sql = " AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;
        LET $updated = UPDATE $shipyard_id SET
            ships = $new_ships,
            last_updated_at = $now_iso,
            version += 1
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($updated) == 0 {{
            THROW "CONFLICT:SHIPYARD";
        }};
        {{ shipyard: $updated[0] }};
        COMMIT TRANSACTION;
        """
        outputs = await self.execute_tx(surql, params)
        bundle = _extract_tx_bundle(outputs)
        return self._row_to_shipyard_record(bundle["shipyard"])

    async def execute_purchase_ship_occ(
        self,
        *,
        waypoint_symbol: str,
        agent_symbol: str,
        expected_agent_version: int,
        expected_shipyard_version: int,
        ship_type: ShipType | str,
        purchase_price: int,
        new_shipyard_ships: Sequence[ShipyardShip],
        new_ship: Ship | None = None,
        ship_listing: ShipyardShip | None = None,
        waypoint: Waypoint | None = None,
        new_ship_symbol: str | None = None,
        faction_symbol: str | None = None,
        role: ShipRole | None = None,
        require_ship_present: bool = True,
        now: datetime | None = None,
    ) -> PurchaseShipResult:
        """Atomically purchase a ship at `waypoint_symbol` with OCC on `agent` and `shipyard`.

        Deducts `agent.credits`, increments `agent.ship_count`, creates `ship:<agent>-<n>`,
        updates `shipyard.ships` & `version`, and inserts a `shipyard_transaction` with
        `shipSymbol = shipType` per the OpenAPI v2.3.0 quirk.
        """
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()
        ship_type_str = ship_type.value if isinstance(ship_type, ShipType) else str(ship_type)
        price = int(purchase_price)
        if price < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Ship purchase price must be non-negative.",
                status_code=400,
            )

        resolved_ship = new_ship
        if resolved_ship is None:
            if ship_listing is None:
                raise ValueError(
                    "execute_purchase_ship_occ requires either `new_ship` or `ship_listing`."
                )
            resolved_symbol = new_ship_symbol or await self.next_agent_ship_symbol(normalized_agent)
            resolved_faction = faction_symbol
            wp_type: WaypointType
            wp_sys: str
            wp_x: int
            wp_y: int

            if waypoint is not None and resolved_faction is not None:
                wp_type = waypoint.type
                wp_sys = waypoint.systemSymbol
                wp_x = waypoint.x
                wp_y = waypoint.y
            else:
                meta_res = await self.query(
                    """
                    SELECT * FROM $wp_id LIMIT 1;
                    SELECT starting_faction FROM $agent_id LIMIT 1;
                    """,
                    {
                        "wp_id": self.rid("waypoint", waypoint_symbol),
                        "agent_id": self.rid("agent", normalized_agent),
                    },
                )
                wp_row = first_row(meta_res, 0)
                a_row = first_row(meta_res, 1)
                if waypoint is not None:
                    wp_type = waypoint.type
                    wp_sys = waypoint.systemSymbol
                    wp_x = waypoint.x
                    wp_y = waypoint.y
                elif wp_row is not None:
                    wp_type = WaypointType(str(wp_row["type"]))
                    wp_sys = str(wp_row["system_symbol"])
                    wp_x = int(wp_row["x"])
                    wp_y = int(wp_row["y"])
                else:
                    raise AppError(
                        ErrorCode.NOT_FOUND,
                        f"Waypoint {waypoint_symbol!r} not found.",
                        status_code=404,
                    )
                if resolved_faction is None:
                    if a_row is None:
                        raise AppError(
                            ErrorCode.AGENT_NOT_FOUND,
                            f"Agent {normalized_agent!r} not found.",
                            status_code=404,
                        )
                    resolved_faction = str(a_row["starting_faction"])

            resolved_ship = build_ship_from_listing(
                ship_symbol=resolved_symbol,
                faction_symbol=resolved_faction,
                listing=ship_listing,
                waypoint_symbol=waypoint_symbol,
                system_symbol=wp_sys,
                waypoint_type=wp_type,
                waypoint_x=wp_x,
                waypoint_y=wp_y,
                now=current_time,
                role=role,
            )

        ship_doc = _ship_to_doc(resolved_ship)
        ship_seq = _parse_ship_seq(normalized_agent, resolved_ship.symbol)

        tx_doc = {
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_type_str,  # OpenAPI v2.3.0 quirk: shipSymbol == shipType
            "ship_type": ship_type_str,
            "price": price,
            "agent_symbol": normalized_agent,
            "timestamp": now_iso,
        }

        presence_block = ""
        if require_ship_present:
            presence_block = """
        LET $present = SELECT id FROM ship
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
        IF array::len($present) == 0 {
            THROW "CONFLICT:NO_SHIP_PRESENT";
        };
            """

        surql = f"""
        BEGIN TRANSACTION;
        {presence_block}
        LET $dup = SELECT id FROM $new_ship_id LIMIT 1;
        IF array::len($dup) > 0 {{
            THROW "CONFLICT:SHIP_SYMBOL_EXISTS";
        }};

        LET $sy_upd = UPDATE $shipyard_id SET
            ships = $new_shipyard_ships,
            last_updated_at = $now_iso,
            version += 1
        WHERE version = $expected_shipyard_version
          AND array::len(ship_types[WHERE type = $ship_type]) > 0
        RETURN AFTER;
        IF array::len($sy_upd) == 0 {{
            THROW "CONFLICT:SHIPYARD";
        }};

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $purchase_price,
            ship_count += 1,
            last_ship_number = IF last_ship_number != NONE AND last_ship_number > $ship_seq THEN last_ship_number ELSE $ship_seq END,
            version += 1
        WHERE version = $expected_agent_version
          AND credits >= $purchase_price
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {{
            THROW "CONFLICT:AGENT";
        }};

        LET $created_ship = CREATE $new_ship_id CONTENT {{
            symbol: $ship_doc.symbol,
            agent: $agent_id,
            registration: $ship_doc.registration,
            nav: $ship_doc.nav,
            crew: $ship_doc.crew,
            frame: $ship_doc.frame,
            reactor: $ship_doc.reactor,
            engine: $ship_doc.engine,
            modules: $ship_doc.modules,
            mounts: $ship_doc.mounts,
            cargo: $ship_doc.cargo,
            fuel: $ship_doc.fuel,
            cooldown: $ship_doc.cooldown,
            version: 1
        }} RETURN AFTER;

        CREATE $tx_id CONTENT $tx_doc;

        LET $visited = SELECT id FROM visited_system
                       WHERE in = $agent_id AND out = $system_id
                       LIMIT 1;
        IF array::len($visited) == 0 {{
            RELATE $agent_id->visited_system->$system_id SET first_visited_at = $now_iso;
        }};

        {{
            agent: $agent_upd[0],
            ship: $created_ship[0],
            shipyard: $sy_upd[0]
        }};
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "new_ship_id": self.rid("ship", resolved_ship.symbol),
                "system_id": self.rid("system", resolved_ship.nav.systemSymbol),
                "tx_id": self.rid("shipyard_transaction", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "ship_type": ship_type_str,
                "purchase_price": price,
                "ship_seq": ship_seq,
                "expected_agent_version": int(expected_agent_version),
                "expected_shipyard_version": int(expected_shipyard_version),
                "new_shipyard_ships": [s.model_dump(mode="json") for s in new_shipyard_ships],
                "ship_doc": ship_doc,
                "tx_doc": tx_doc,
                "now_iso": now_iso,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        agent_row = bundle["agent"]
        ship_row = bundle["ship"]
        sy_row = bundle["shipyard"]

        tx_model = ShipyardTransaction(
            waypointSymbol=waypoint_symbol,
            shipSymbol=ship_type_str,
            shipType=ship_type_str,
            price=price,
            agentSymbol=normalized_agent,
            timestamp=current_time,
        )
        return PurchaseShipResult(
            agent=_row_to_agent(agent_row),
            ship=ShipRepository.row_to_ship(ship_row, now=current_time),
            transaction=tx_model,
            shipyard_record=self._row_to_shipyard_record(sy_row),
            agent_version=int(agent_row["version"]),
            ship_version=int(ship_row["version"]),
        )

    async def execute_repair_occ(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        expected_ship_version: int,
        expected_agent_version: int,
        quote: RepairQuote | None = None,
        total_price: int | None = None,
        frame_health: ComponentHealth | None = None,
        reactor_health: ComponentHealth | None = None,
        engine_health: ComponentHealth | None = None,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        now: datetime | None = None,
    ) -> RepairShipResult:
        """Atomically deduct `agent.credits`, update `ship` frame/reactor/engine health, and insert `ship_ledger_event` (`REPAIR`)."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()

        if quote is not None:
            resolved_price = int(quote.total_price)
            f_health = quote.frame
            r_health = quote.reactor
            e_health = quote.engine
        else:
            if total_price is None:
                raise ValueError("execute_repair_occ requires `quote` or `total_price`.")
            resolved_price = int(total_price)
            f_health = frame_health or (
                ComponentHealth(new_frame.condition, new_frame.integrity)
                if new_frame is not None
                else None
            )
            r_health = reactor_health or (
                ComponentHealth(new_reactor.condition, new_reactor.integrity)
                if new_reactor is not None
                else None
            )
            e_health = engine_health or (
                ComponentHealth(new_engine.condition, new_engine.integrity)
                if new_engine is not None
                else None
            )
            if f_health is None or r_health is None or e_health is None:
                raise ValueError(
                    "execute_repair_occ requires `quote`, component `*_health`, or `new_*` components."
                )

        if resolved_price < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Repair price must be non-negative.",
                status_code=400,
            )

        ledger_doc = {
            "kind": "REPAIR",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": None,
            "total_price": resolved_price,
            "timestamp": now_iso,
        }

        surql = """
        BEGIN TRANSACTION;

        LET $sy = SELECT id FROM $shipyard_id LIMIT 1;
        IF array::len($sy) == 0 {
            THROW "CONFLICT:SHIPYARD_NOT_FOUND";
        };

        LET $ship_upd = UPDATE $ship_id SET
            frame.condition = $frame_condition,
            frame.integrity = $frame_integrity,
            reactor.condition = $reactor_condition,
            reactor.integrity = $reactor_integrity,
            engine.condition = $engine_condition,
            engine.integrity = $engine_integrity,
            version += 1
        WHERE version = $expected_ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $total_price,
            version += 1
        WHERE version = $expected_agent_version
          AND credits >= $total_price
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        CREATE $ledger_id CONTENT $ledger_doc;

        {
            agent: $agent_upd[0],
            ship: $ship_upd[0]
        };
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "expected_ship_version": int(expected_ship_version),
                "expected_agent_version": int(expected_agent_version),
                "total_price": resolved_price,
                "frame_condition": _clamp_unit(f_health.condition),
                "frame_integrity": _clamp_unit(f_health.integrity),
                "reactor_condition": _clamp_unit(r_health.condition),
                "reactor_integrity": _clamp_unit(r_health.integrity),
                "engine_condition": _clamp_unit(e_health.condition),
                "engine_integrity": _clamp_unit(e_health.integrity),
                "ledger_doc": ledger_doc,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        agent_row = bundle["agent"]
        ship_row = bundle["ship"]

        return RepairShipResult(
            agent=_row_to_agent(agent_row),
            ship=ShipRepository.row_to_ship(ship_row, now=current_time),
            transaction=RepairTransaction(
                waypointSymbol=waypoint_symbol,
                shipSymbol=ship_symbol,
                totalPrice=resolved_price,
                timestamp=current_time,
            ),
            agent_version=int(agent_row["version"]),
            ship_version=int(ship_row["version"]),
        )

    async def execute_scrap_occ(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        expected_ship_version: int,
        expected_agent_version: int,
        quote: ScrapQuote | None = None,
        total_price: int | None = None,
        now: datetime | None = None,
    ) -> ScrapShipResult:
        """Atomically add `agent.credits`, decrement `agent.ship_count`, delete `ship`, and insert `ship_ledger_event` (`SCRAP`)."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()

        if quote is not None:
            resolved_price = int(quote.total_price)
        elif total_price is not None:
            resolved_price = int(total_price)
        else:
            raise ValueError("execute_scrap_occ requires `quote` or `total_price`.")

        if resolved_price < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Scrap payout must be non-negative.",
                status_code=400,
            )

        ledger_doc = {
            "kind": "SCRAP",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": None,
            "total_price": resolved_price,
            "timestamp": now_iso,
        }

        surql = """
        BEGIN TRANSACTION;

        LET $sy = SELECT id FROM $shipyard_id LIMIT 1;
        IF array::len($sy) == 0 {
            THROW "CONFLICT:SHIPYARD_NOT_FOUND";
        };

        LET $deleted = DELETE $ship_id
        WHERE version = $expected_ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
        RETURN BEFORE;
        IF array::len($deleted) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits += $total_price,
            ship_count -= 1,
            version += 1
        WHERE version = $expected_agent_version
          AND ship_count >= 1
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        CREATE $ledger_id CONTENT $ledger_doc;

        {
            agent: $agent_upd[0]
        };
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "expected_ship_version": int(expected_ship_version),
                "expected_agent_version": int(expected_agent_version),
                "total_price": resolved_price,
                "ledger_doc": ledger_doc,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        agent_row = bundle["agent"]

        return ScrapShipResult(
            agent=_row_to_agent(agent_row),
            transaction=ScrapTransaction(
                waypointSymbol=waypoint_symbol,
                shipSymbol=ship_symbol,
                totalPrice=resolved_price,
                timestamp=current_time,
            ),
            agent_version=int(agent_row["version"]),
        )

    # ------------------------------------------------------------------
    # Module & Mount Modifications (Install / Remove)
    # ------------------------------------------------------------------

    async def _load_modification_context(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        item_symbol: str,
        expected_kind: str,
        expected_ship_version: int | None,
        expected_agent_version: int | None,
        has_override_item: bool,
        now: datetime,
    ) -> tuple[Ship, int, dict[str, Any], int, dict[str, Any], dict[str, Any] | None]:
        normalized_agent = agent_symbol.strip().upper()
        res = await self.query(
            """
            SELECT * FROM $ship_id WHERE agent = $agent_id LIMIT 1;
            SELECT * FROM $agent_id LIMIT 1;
            SELECT * FROM $shipyard_id LIMIT 1;
            SELECT * FROM $catalog_id LIMIT 1;
            """,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "catalog_id": self.rid("catalog_item", item_symbol),
            },
        )
        ship_row = first_row(res, 0)
        agent_row = first_row(res, 1)
        shipyard_row = first_row(res, 2)
        catalog_row = first_row(res, 3)

        if agent_row is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {normalized_agent!r} not found.",
                status_code=404,
            )
        if ship_row is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {ship_symbol!r} not found for agent {normalized_agent!r}.",
                status_code=404,
            )
        if shipyard_row is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Shipyard at waypoint {waypoint_symbol!r} not found.",
                status_code=404,
            )

        actual_ship_ver = int(ship_row.get("version", 1))
        actual_agent_ver = int(agent_row.get("version", 1))
        if expected_ship_version is not None and actual_ship_ver != int(expected_ship_version):
            raise OCCConflictError("SHIP")
        if expected_agent_version is not None and actual_agent_ver != int(expected_agent_version):
            raise OCCConflictError("AGENT")

        if not has_override_item and (
            catalog_row is None or catalog_row.get("kind") != expected_kind
        ):
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Catalog {expected_kind.lower()} {item_symbol!r} not found.",
                status_code=404,
                data={"symbol": item_symbol, "expectedKind": expected_kind},
            )
        if (
            has_override_item
            and catalog_row is not None
            and catalog_row.get("kind") != expected_kind
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Catalog item {item_symbol!r} is kind {catalog_row.get('kind')!r}, expected {expected_kind!r}.",
                status_code=400,
            )

        ship = ShipRepository.row_to_ship(ship_row, now=now)
        if ship.nav.status != ShipNavStatus.DOCKED or ship.nav.waypointSymbol != waypoint_symbol:
            raise AppError(
                ErrorCode.SHIP_NOT_DOCKED,
                f"Ship {ship_symbol!r} must be DOCKED at shipyard {waypoint_symbol!r}.",
                status_code=400,
                data={
                    "shipSymbol": ship_symbol,
                    "status": ship.nav.status.value,
                    "waypointSymbol": ship.nav.waypointSymbol,
                    "requiredWaypoint": waypoint_symbol,
                },
            )

        return (
            ship,
            actual_ship_ver,
            agent_row,
            actual_agent_ver,
            shipyard_row,
            catalog_row,
        )

    @staticmethod
    def _validate_and_compute_crew(
        ship: Ship,
        *,
        new_modules: Sequence[ShipModule],
        new_mounts: Sequence[ShipMount],
        crew_delta: int,
        crew_capacity_delta: int,
        item_symbol: str,
    ) -> ShipCrew:
        base_comp_crew = _total_component_crew(
            ship.frame, ship.reactor, ship.engine, ship.modules, ship.mounts
        )
        new_comp_crew = _total_component_crew(
            ship.frame, ship.reactor, ship.engine, new_modules, new_mounts
        )
        new_capacity = ship.crew.capacity + crew_capacity_delta
        if new_capacity < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Cannot modify {item_symbol!r}: resulting crew capacity would be negative.",
                status_code=400,
            )

        new_required = max(0, ship.crew.required + crew_delta)
        # Enforce crew capacity against updated required crew (and component crew sum when normal)
        effective_required = (
            max(new_required, new_comp_crew)
            if ship.crew.capacity >= base_comp_crew
            else new_required
        )
        if effective_required > new_capacity:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Insufficient crew capacity for {item_symbol!r} "
                f"(required {effective_required}, capacity {new_capacity}).",
                status_code=400,
                data={
                    "symbol": item_symbol,
                    "requiredCrew": effective_required,
                    "crewCapacity": new_capacity,
                },
            )

        new_current = min(ship.crew.current, new_capacity)
        return ship.crew.model_copy(
            update={
                "current": new_current,
                "required": new_required,
                "capacity": new_capacity,
            }
        )

    async def execute_module_install_occ(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        module_symbol: ShipModuleSymbol | str,
        expected_ship_version: int | None = None,
        expected_agent_version: int | None = None,
        module: ShipModule | None = None,
        total_price: int | None = None,
        now: datetime | None = None,
    ) -> ShipModuleModificationResult:
        """Atomically install a `ShipModule` from `ship.cargo` onto `ship.modules` and deduct `modificationsFee`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()
        mod_sym_str = (
            module_symbol.value
            if isinstance(module_symbol, ShipModuleSymbol)
            else str(module_symbol).strip().upper()
        )
        try:
            trade_sym = TradeSymbol(mod_sym_str)
            ShipModuleSymbol(mod_sym_str)
        except ValueError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid ship module symbol {mod_sym_str!r}.",
                status_code=400,
            ) from exc

        (
            ship,
            ship_ver,
            agent_row,
            agent_ver,
            shipyard_row,
            catalog_row,
        ) = await self._load_modification_context(
            ship_symbol=ship_symbol,
            agent_symbol=normalized_agent,
            waypoint_symbol=waypoint_symbol,
            item_symbol=mod_sym_str,
            expected_kind="MODULE",
            expected_ship_version=expected_ship_version,
            expected_agent_version=expected_agent_version,
            has_override_item=module is not None,
            now=current_time,
        )

        mod = (
            module.model_copy(deep=True)
            if module is not None
            else ShipModule.model_validate(catalog_row["payload"])  # type: ignore[index]
        )

        mod_slots = int(mod.requirements.slots if mod.requirements.slots is not None else 1)
        base_fee = int(shipyard_row.get("modifications_fee", 0))
        fee = int(total_price) if total_price is not None else base_fee * max(0, mod_slots)
        if fee < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Modification fee must be non-negative.",
                status_code=400,
            )
        if int(agent_row["credits"]) < fee:
            raise AppError(
                ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                f"Insufficient credits to install {mod_sym_str!r} "
                f"(need {fee}, available {int(agent_row['credits'])}).",
                status_code=400,
                data={"requiredCredits": fee, "availableCredits": int(agent_row["credits"])},
            )

        # 1. Cargo removal (+ optional cargo capacity increase for MODULE_CARGO_HOLD_*)
        new_cargo = _remove_cargo_unit(
            ship.cargo,
            trade_sym,
            capacity_delta=_module_cargo_capacity_delta(mod),
        )

        # 2. Slots check
        new_modules = [*ship.modules, mod]
        used_slots = _module_slots_used(new_modules)
        if used_slots > ship.frame.moduleSlots:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Insufficient module slots to install {mod_sym_str!r} "
                f"(required {used_slots}, frame has {ship.frame.moduleSlots}).",
                status_code=400,
                data={
                    "moduleSymbol": mod_sym_str,
                    "requiredSlots": used_slots,
                    "availableSlots": ship.frame.moduleSlots,
                },
            )

        # 3. Power check
        used_power = _total_power_used(
            ship.frame, ship.reactor, ship.engine, new_modules, ship.mounts
        )
        if used_power > ship.reactor.powerOutput:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Insufficient reactor power to install {mod_sym_str!r} "
                f"(required {used_power}, reactor outputs {ship.reactor.powerOutput}).",
                status_code=400,
                data={
                    "moduleSymbol": mod_sym_str,
                    "requiredPower": used_power,
                    "powerOutput": ship.reactor.powerOutput,
                },
            )

        # 4. Crew check
        new_crew = self._validate_and_compute_crew(
            ship,
            new_modules=new_modules,
            new_mounts=ship.mounts,
            crew_delta=int(mod.requirements.crew or 0),
            crew_capacity_delta=_module_crew_capacity_delta(mod),
            item_symbol=mod_sym_str,
        )

        ledger_doc = {
            "kind": "MODIFICATION",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": mod_sym_str,
            "total_price": fee,
            "timestamp": now_iso,
        }

        surql = """
        BEGIN TRANSACTION;

        LET $sy = SELECT id FROM $shipyard_id LIMIT 1;
        IF array::len($sy) == 0 {
            THROW "CONFLICT:SHIPYARD_NOT_FOUND";
        };

        LET $ship_upd = UPDATE $ship_id SET
            modules = $new_modules,
            cargo = $new_cargo,
            crew = $new_crew,
            version += 1
        WHERE version = $expected_ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= 1]) > 0
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $fee,
            version += 1
        WHERE version = $expected_agent_version
          AND credits >= $fee
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        CREATE $ledger_id CONTENT $ledger_doc;

        {
            agent: $agent_upd[0],
            ship: $ship_upd[0]
        };
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "trade_symbol": mod_sym_str,
                "expected_ship_version": ship_ver,
                "expected_agent_version": agent_ver,
                "new_modules": [m.model_dump(mode="json") for m in new_modules],
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_crew": new_crew.model_dump(mode="json"),
                "fee": fee,
                "ledger_doc": ledger_doc,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        updated_agent_row = bundle["agent"]
        updated_ship_row = bundle["ship"]
        updated_ship = ShipRepository.row_to_ship(updated_ship_row, now=current_time)

        return ShipModuleModificationResult(
            agent=_row_to_agent(updated_agent_row),
            ship=updated_ship,
            modules=updated_ship.modules,
            cargo=updated_ship.cargo,
            transaction=ShipModificationTransaction(
                waypointSymbol=waypoint_symbol,
                shipSymbol=ship_symbol,
                tradeSymbol=mod_sym_str,
                totalPrice=fee,
                timestamp=current_time,
            ),
            agent_version=int(updated_agent_row["version"]),
            ship_version=int(updated_ship_row["version"]),
        )

    async def execute_module_remove_occ(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        module_symbol: ShipModuleSymbol | str,
        expected_ship_version: int | None = None,
        expected_agent_version: int | None = None,
        total_price: int | None = None,
        now: datetime | None = None,
    ) -> ShipModuleModificationResult:
        """Atomically remove an installed `ShipModule` into `ship.cargo` and deduct `modificationsFee`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()
        mod_sym_str = (
            module_symbol.value
            if isinstance(module_symbol, ShipModuleSymbol)
            else str(module_symbol).strip().upper()
        )
        try:
            trade_sym = TradeSymbol(mod_sym_str)
            target_mod_sym = ShipModuleSymbol(mod_sym_str)
        except ValueError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid ship module symbol {mod_sym_str!r}.",
                status_code=400,
            ) from exc

        (
            ship,
            ship_ver,
            agent_row,
            agent_ver,
            shipyard_row,
            catalog_row,
        ) = await self._load_modification_context(
            ship_symbol=ship_symbol,
            agent_symbol=normalized_agent,
            waypoint_symbol=waypoint_symbol,
            item_symbol=mod_sym_str,
            expected_kind="MODULE",
            expected_ship_version=expected_ship_version,
            expected_agent_version=expected_agent_version,
            has_override_item=True,
            now=current_time,
        )

        removed_mod: ShipModule | None = None
        new_modules: list[ShipModule] = []
        for inst in ship.modules:
            if removed_mod is None and inst.symbol == target_mod_sym:
                removed_mod = inst
            else:
                new_modules.append(inst)

        if removed_mod is None:
            raise AppError(
                ErrorCode.SHIP_MISSING_MODULE,
                f"Module {mod_sym_str!r} is not installed on ship {ship_symbol!r}.",
                status_code=400,
                data={"shipSymbol": ship_symbol, "moduleSymbol": mod_sym_str},
            )

        mod_slots = int(
            removed_mod.requirements.slots if removed_mod.requirements.slots is not None else 1
        )
        base_fee = int(shipyard_row.get("modifications_fee", 0))
        fee = int(total_price) if total_price is not None else base_fee * max(0, mod_slots)
        if fee < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Modification fee must be non-negative.",
                status_code=400,
            )
        if int(agent_row["credits"]) < fee:
            raise AppError(
                ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                f"Insufficient credits to remove {mod_sym_str!r} "
                f"(need {fee}, available {int(agent_row['credits'])}).",
                status_code=400,
                data={"requiredCredits": fee, "availableCredits": int(agent_row["credits"])},
            )

        # Resolve canonical name/description from catalog_item if present, falling back to installed module
        item_name = removed_mod.name
        item_desc = removed_mod.description
        if catalog_row is not None and isinstance(catalog_row.get("payload"), dict):
            item_name = str(catalog_row["payload"].get("name") or item_name)
            item_desc = str(catalog_row["payload"].get("description") or item_desc)

        # 1. Cargo addition (including shrinking cargo.capacity if removing MODULE_CARGO_HOLD_*)
        new_cargo = _add_cargo_unit(
            ship.cargo,
            trade_symbol=trade_sym,
            name=item_name,
            description=item_desc,
            capacity_delta=-_module_cargo_capacity_delta(removed_mod),
        )

        # 2. Crew check (including shrinking crew.capacity if removing MODULE_CREW_QUARTERS_I)
        new_crew = self._validate_and_compute_crew(
            ship,
            new_modules=new_modules,
            new_mounts=ship.mounts,
            crew_delta=-int(removed_mod.requirements.crew or 0),
            crew_capacity_delta=-_module_crew_capacity_delta(removed_mod),
            item_symbol=mod_sym_str,
        )

        ledger_doc = {
            "kind": "MODIFICATION",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": mod_sym_str,
            "total_price": fee,
            "timestamp": now_iso,
        }

        surql = """
        BEGIN TRANSACTION;

        LET $sy = SELECT id FROM $shipyard_id LIMIT 1;
        IF array::len($sy) == 0 {
            THROW "CONFLICT:SHIPYARD_NOT_FOUND";
        };

        LET $ship_upd = UPDATE $ship_id SET
            modules = $new_modules,
            cargo = $new_cargo,
            crew = $new_crew,
            version += 1
        WHERE version = $expected_ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND array::len(modules[WHERE symbol = $module_symbol]) > 0
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $fee,
            version += 1
        WHERE version = $expected_agent_version
          AND credits >= $fee
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        CREATE $ledger_id CONTENT $ledger_doc;

        {
            agent: $agent_upd[0],
            ship: $ship_upd[0]
        };
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "module_symbol": mod_sym_str,
                "expected_ship_version": ship_ver,
                "expected_agent_version": agent_ver,
                "new_modules": [m.model_dump(mode="json") for m in new_modules],
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_crew": new_crew.model_dump(mode="json"),
                "fee": fee,
                "ledger_doc": ledger_doc,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        updated_agent_row = bundle["agent"]
        updated_ship_row = bundle["ship"]
        updated_ship = ShipRepository.row_to_ship(updated_ship_row, now=current_time)

        return ShipModuleModificationResult(
            agent=_row_to_agent(updated_agent_row),
            ship=updated_ship,
            modules=updated_ship.modules,
            cargo=updated_ship.cargo,
            transaction=ShipModificationTransaction(
                waypointSymbol=waypoint_symbol,
                shipSymbol=ship_symbol,
                tradeSymbol=mod_sym_str,
                totalPrice=fee,
                timestamp=current_time,
            ),
            agent_version=int(updated_agent_row["version"]),
            ship_version=int(updated_ship_row["version"]),
        )

    async def execute_mount_install_occ(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        mount_symbol: ShipMountSymbol | str,
        expected_ship_version: int | None = None,
        expected_agent_version: int | None = None,
        mount: ShipMount | None = None,
        total_price: int | None = None,
        now: datetime | None = None,
    ) -> ShipMountModificationResult:
        """Atomically install a `ShipMount` from `ship.cargo` onto `ship.mounts` and deduct flat `modificationsFee`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()
        mnt_sym_str = (
            mount_symbol.value
            if isinstance(mount_symbol, ShipMountSymbol)
            else str(mount_symbol).strip().upper()
        )
        try:
            trade_sym = TradeSymbol(mnt_sym_str)
            ShipMountSymbol(mnt_sym_str)
        except ValueError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid ship mount symbol {mnt_sym_str!r}.",
                status_code=400,
            ) from exc

        (
            ship,
            ship_ver,
            agent_row,
            agent_ver,
            shipyard_row,
            catalog_row,
        ) = await self._load_modification_context(
            ship_symbol=ship_symbol,
            agent_symbol=normalized_agent,
            waypoint_symbol=waypoint_symbol,
            item_symbol=mnt_sym_str,
            expected_kind="MOUNT",
            expected_ship_version=expected_ship_version,
            expected_agent_version=expected_agent_version,
            has_override_item=mount is not None,
            now=current_time,
        )

        mnt = (
            mount.model_copy(deep=True)
            if mount is not None
            else ShipMount.model_validate(catalog_row["payload"])  # type: ignore[index]
        )

        base_fee = int(shipyard_row.get("modifications_fee", 0))
        fee = int(total_price) if total_price is not None else base_fee
        if fee < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Modification fee must be non-negative.",
                status_code=400,
            )
        if int(agent_row["credits"]) < fee:
            raise AppError(
                ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                f"Insufficient credits to install {mnt_sym_str!r} "
                f"(need {fee}, available {int(agent_row['credits'])}).",
                status_code=400,
                data={"requiredCredits": fee, "availableCredits": int(agent_row["credits"])},
            )

        # 1. Cargo removal
        new_cargo = _remove_cargo_unit(ship.cargo, trade_sym)

        # 2. Mounting points check
        new_mounts = [*ship.mounts, mnt]
        used_points = _mounting_points_used(new_mounts)
        if used_points > ship.frame.mountingPoints:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Insufficient mounting points to install {mnt_sym_str!r} "
                f"(required {used_points}, frame has {ship.frame.mountingPoints}).",
                status_code=400,
                data={
                    "mountSymbol": mnt_sym_str,
                    "requiredMountingPoints": used_points,
                    "availableMountingPoints": ship.frame.mountingPoints,
                },
            )

        # 3. Power check
        used_power = _total_power_used(
            ship.frame, ship.reactor, ship.engine, ship.modules, new_mounts
        )
        if used_power > ship.reactor.powerOutput:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Insufficient reactor power to install {mnt_sym_str!r} "
                f"(required {used_power}, reactor outputs {ship.reactor.powerOutput}).",
                status_code=400,
                data={
                    "mountSymbol": mnt_sym_str,
                    "requiredPower": used_power,
                    "powerOutput": ship.reactor.powerOutput,
                },
            )

        # 4. Crew check
        new_crew = self._validate_and_compute_crew(
            ship,
            new_modules=ship.modules,
            new_mounts=new_mounts,
            crew_delta=int(mnt.requirements.crew or 0),
            crew_capacity_delta=0,
            item_symbol=mnt_sym_str,
        )

        ledger_doc = {
            "kind": "MODIFICATION",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": mnt_sym_str,
            "total_price": fee,
            "timestamp": now_iso,
        }

        surql = """
        BEGIN TRANSACTION;

        LET $sy = SELECT id FROM $shipyard_id LIMIT 1;
        IF array::len($sy) == 0 {
            THROW "CONFLICT:SHIPYARD_NOT_FOUND";
        };

        LET $ship_upd = UPDATE $ship_id SET
            mounts = $new_mounts,
            cargo = $new_cargo,
            crew = $new_crew,
            version += 1
        WHERE version = $expected_ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= 1]) > 0
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $fee,
            version += 1
        WHERE version = $expected_agent_version
          AND credits >= $fee
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        CREATE $ledger_id CONTENT $ledger_doc;

        {
            agent: $agent_upd[0],
            ship: $ship_upd[0]
        };
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "trade_symbol": mnt_sym_str,
                "expected_ship_version": ship_ver,
                "expected_agent_version": agent_ver,
                "new_mounts": [m.model_dump(mode="json") for m in new_mounts],
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_crew": new_crew.model_dump(mode="json"),
                "fee": fee,
                "ledger_doc": ledger_doc,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        updated_agent_row = bundle["agent"]
        updated_ship_row = bundle["ship"]
        updated_ship = ShipRepository.row_to_ship(updated_ship_row, now=current_time)

        return ShipMountModificationResult(
            agent=_row_to_agent(updated_agent_row),
            ship=updated_ship,
            mounts=updated_ship.mounts,
            cargo=updated_ship.cargo,
            transaction=ShipModificationTransaction(
                waypointSymbol=waypoint_symbol,
                shipSymbol=ship_symbol,
                tradeSymbol=mnt_sym_str,
                totalPrice=fee,
                timestamp=current_time,
            ),
            agent_version=int(updated_agent_row["version"]),
            ship_version=int(updated_ship_row["version"]),
        )

    async def execute_mount_remove_occ(
        self,
        *,
        ship_symbol: str,
        agent_symbol: str,
        waypoint_symbol: str,
        mount_symbol: ShipMountSymbol | str,
        expected_ship_version: int | None = None,
        expected_agent_version: int | None = None,
        total_price: int | None = None,
        now: datetime | None = None,
    ) -> ShipMountModificationResult:
        """Atomically remove an installed `ShipMount` into `ship.cargo` and deduct flat `modificationsFee`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        normalized_agent = agent_symbol.strip().upper()
        mnt_sym_str = (
            mount_symbol.value
            if isinstance(mount_symbol, ShipMountSymbol)
            else str(mount_symbol).strip().upper()
        )
        try:
            trade_sym = TradeSymbol(mnt_sym_str)
            target_mnt_sym = ShipMountSymbol(mnt_sym_str)
        except ValueError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid ship mount symbol {mnt_sym_str!r}.",
                status_code=400,
            ) from exc

        (
            ship,
            ship_ver,
            agent_row,
            agent_ver,
            shipyard_row,
            catalog_row,
        ) = await self._load_modification_context(
            ship_symbol=ship_symbol,
            agent_symbol=normalized_agent,
            waypoint_symbol=waypoint_symbol,
            item_symbol=mnt_sym_str,
            expected_kind="MOUNT",
            expected_ship_version=expected_ship_version,
            expected_agent_version=expected_agent_version,
            has_override_item=True,
            now=current_time,
        )

        removed_mnt: ShipMount | None = None
        new_mounts: list[ShipMount] = []
        for inst in ship.mounts:
            if removed_mnt is None and inst.symbol == target_mnt_sym:
                removed_mnt = inst
            else:
                new_mounts.append(inst)

        if removed_mnt is None:
            raise AppError(
                ErrorCode.SHIP_MISSING_MOUNT,
                f"Mount {mnt_sym_str!r} is not installed on ship {ship_symbol!r}.",
                status_code=400,
                data={"shipSymbol": ship_symbol, "mountSymbol": mnt_sym_str},
            )

        base_fee = int(shipyard_row.get("modifications_fee", 0))
        fee = int(total_price) if total_price is not None else base_fee
        if fee < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Modification fee must be non-negative.",
                status_code=400,
            )
        if int(agent_row["credits"]) < fee:
            raise AppError(
                ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                f"Insufficient credits to remove {mnt_sym_str!r} "
                f"(need {fee}, available {int(agent_row['credits'])}).",
                status_code=400,
                data={"requiredCredits": fee, "availableCredits": int(agent_row["credits"])},
            )

        item_name = removed_mnt.name
        item_desc = removed_mnt.description
        if catalog_row is not None and isinstance(catalog_row.get("payload"), dict):
            item_name = str(catalog_row["payload"].get("name") or item_name)
            item_desc = str(catalog_row["payload"].get("description") or item_desc)

        # 1. Cargo addition
        new_cargo = _add_cargo_unit(
            ship.cargo,
            trade_symbol=trade_sym,
            name=item_name,
            description=item_desc,
        )

        # 2. Crew adjustment
        new_crew = self._validate_and_compute_crew(
            ship,
            new_modules=ship.modules,
            new_mounts=new_mounts,
            crew_delta=-int(removed_mnt.requirements.crew or 0),
            crew_capacity_delta=0,
            item_symbol=mnt_sym_str,
        )

        ledger_doc = {
            "kind": "MODIFICATION",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": mnt_sym_str,
            "total_price": fee,
            "timestamp": now_iso,
        }

        surql = """
        BEGIN TRANSACTION;

        LET $sy = SELECT id FROM $shipyard_id LIMIT 1;
        IF array::len($sy) == 0 {
            THROW "CONFLICT:SHIPYARD_NOT_FOUND";
        };

        LET $ship_upd = UPDATE $ship_id SET
            mounts = $new_mounts,
            cargo = $new_cargo,
            crew = $new_crew,
            version += 1
        WHERE version = $expected_ship_version
          AND agent = $agent_id
          AND nav.status = 'DOCKED'
          AND nav.waypointSymbol = $waypoint_symbol
          AND array::len(mounts[WHERE symbol = $mount_symbol]) > 0
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {
            THROW "CONFLICT:SHIP";
        };

        LET $agent_upd = UPDATE $agent_id SET
            credits -= $fee,
            version += 1
        WHERE version = $expected_agent_version
          AND credits >= $fee
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {
            THROW "CONFLICT:AGENT";
        };

        CREATE $ledger_id CONTENT $ledger_doc;

        {
            agent: $agent_upd[0],
            ship: $ship_upd[0]
        };
        COMMIT TRANSACTION;
        """

        outputs = await self.execute_tx(
            surql,
            {
                "ship_id": self.rid("ship", ship_symbol),
                "agent_id": self.rid("agent", normalized_agent),
                "shipyard_id": self.rid("shipyard", waypoint_symbol),
                "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
                "waypoint_symbol": waypoint_symbol,
                "mount_symbol": mnt_sym_str,
                "expected_ship_version": ship_ver,
                "expected_agent_version": agent_ver,
                "new_mounts": [m.model_dump(mode="json") for m in new_mounts],
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_crew": new_crew.model_dump(mode="json"),
                "fee": fee,
                "ledger_doc": ledger_doc,
            },
        )
        bundle = _extract_tx_bundle(outputs)
        updated_agent_row = bundle["agent"]
        updated_ship_row = bundle["ship"]
        updated_ship = ShipRepository.row_to_ship(updated_ship_row, now=current_time)

        return ShipMountModificationResult(
            agent=_row_to_agent(updated_agent_row),
            ship=updated_ship,
            mounts=updated_ship.mounts,
            cargo=updated_ship.cargo,
            transaction=ShipModificationTransaction(
                waypointSymbol=waypoint_symbol,
                shipSymbol=ship_symbol,
                tradeSymbol=mnt_sym_str,
                totalPrice=fee,
                timestamp=current_time,
            ),
            agent_version=int(updated_agent_row["version"]),
            ship_version=int(updated_ship_row["version"]),
        )

    # ------------------------------------------------------------------
    # Model Mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _to_shipyard_transaction(row: dict[str, Any]) -> ShipyardTransaction:
        ship_type_str = str(row["ship_type"])
        return ShipyardTransaction(
            waypointSymbol=str(row["waypoint_symbol"]),
            shipSymbol=str(row.get("ship_symbol") or ship_type_str),
            shipType=ship_type_str,
            price=int(row["price"]),
            agentSymbol=str(row["agent_symbol"]),
            timestamp=row["timestamp"],
        )

    @classmethod
    def _row_to_shipyard_record(
        cls,
        row: dict[str, Any],
        *,
        transactions: list[ShipyardTransaction] | None = None,
        has_agent_ship_present: bool = False,
    ) -> ShipyardRecord:
        symbol = str(row["symbol"])
        system_symbol = str(row.get("system_symbol") or symbol.rsplit("-", 1)[0])
        raw_types = row.get("ship_types", [])
        ship_types = [
            ShipyardShipType.model_validate(st if isinstance(st, dict) else {"type": st})
            for st in raw_types
        ]
        ships = [ShipyardShip.model_validate(s) for s in row.get("ships", [])]
        shipyard = Shipyard(
            symbol=symbol,
            shipTypes=ship_types,
            ships=ships,
            transactions=transactions,
            modificationsFee=int(row.get("modifications_fee", 0)),
        )
        return ShipyardRecord(
            shipyard=shipyard,
            system_symbol=system_symbol,
            last_updated_at=_parse_datetime(row["last_updated_at"]),
            version=int(row.get("version", 1)),
            has_agent_ship_present=has_agent_ship_present,
        )
