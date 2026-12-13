"""Repository for Systems, Waypoints, Factions, JumpGates, and Constructions."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import random
from typing import Any

from forktraders.db.repositories.base import (
    BaseRepository,
    OCCConflictError,
    all_rows,
    count_value,
    first_row,
    run_occ_transaction,
    scalar_list,
)
from forktraders.db.repositories.market_repo import remove_cargo_item, validate_cargo_integrity
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.enums import ShipNavStatus, TradeSymbol, WaypointTraitSymbol
from forktraders.schemas.fleet import ShipCargo
from forktraders.schemas.world import (
    Construction,
    ConstructionMaterial,
    Faction,
    JumpGate,
    System,
    Waypoint,
)


def _extract_tx_bundle(outputs: list[Any]) -> dict[str, Any]:
    """Extract the final returned bundle dict from `execute_tx` outputs."""
    for item in reversed(outputs):
        if isinstance(item, dict):
            return item
        if isinstance(item, list) and item and isinstance(item[0], dict):
            return item[0]
    raise RuntimeError("Transaction completed without returning result bundle")


def _is_mvcc_write_conflict(reason: str) -> bool:
    lower = reason.lower()
    return "write conflict" in lower or "this transaction can be retried" in lower


class UniverseRepository(BaseRepository):
    """Read and query access to universe entities and visibility graphs."""

    # ------------------------------------------------------------------
    # Factions
    # ------------------------------------------------------------------

    async def get_faction(self, faction_symbol: str) -> Faction | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("faction", faction_symbol.upper())},
        )
        row = first_row(res, 0)
        return self._to_faction(row) if row is not None else None

    async def list_factions(self, page: int, limit: int) -> tuple[list[Faction], int]:
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM faction GROUP ALL;
            SELECT * FROM faction ORDER BY symbol ASC LIMIT $limit START $offset;
            """,
            {"limit": limit, "offset": offset},
        )
        total = count_value(res, 0)
        factions = [self._to_faction(r) for r in all_rows(res, 1)]
        return factions, total

    async def list_faction_waypoints(self, faction_symbol: str) -> list[Waypoint]:
        res = await self.query(
            """
            SELECT * FROM waypoint
            WHERE faction.symbol = $faction_symbol
            ORDER BY symbol ASC;
            """,
            {"faction_symbol": faction_symbol.upper()},
        )
        return [self._to_waypoint(r) for r in all_rows(res, 0)]

    # ------------------------------------------------------------------
    # Systems
    # ------------------------------------------------------------------

    async def get_system_row(self, system_symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("system", system_symbol)},
        )
        return first_row(res, 0)

    async def get_system(self, system_symbol: str) -> System | None:
        row = await self.get_system_row(system_symbol)
        return self._to_system(row) if row is not None else None

    async def list_systems(self, page: int, limit: int) -> tuple[list[System], int]:
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM system GROUP ALL;
            SELECT * FROM system ORDER BY symbol ASC LIMIT $limit START $offset;
            """,
            {"limit": limit, "offset": offset},
        )
        total = count_value(res, 0)
        systems = [self._to_system(r) for r in all_rows(res, 1)]
        return systems, total

    async def has_agent_visited_or_arrived_in_system(
        self,
        agent_symbol: str,
        system_symbol: str,
        now: datetime | None = None,
    ) -> bool:
        """Check `agent->visited_system->system` or physical/lazy ship arrival in `system_symbol`."""
        now_iso = (now or datetime.now(UTC)).isoformat()
        agent_id = self.rid("agent", agent_symbol.upper())
        system_id = self.rid("system", system_symbol)
        res = await self.query(
            """
            SELECT id FROM visited_system WHERE in = $agent_id AND out = $system_id LIMIT 1;
            SELECT id FROM ship
            WHERE agent = $agent_id
              AND (
                  (nav.systemSymbol = $system_symbol AND nav.status != 'IN_TRANSIT')
                  OR (
                      nav.status = 'IN_TRANSIT'
                      AND nav.route.destination.systemSymbol = $system_symbol
                      AND <datetime>nav.route.arrival <= <datetime>$now_iso
                  )
              )
            LIMIT 1;
            """,
            {
                "agent_id": agent_id,
                "system_id": system_id,
                "system_symbol": system_symbol,
                "now_iso": now_iso,
            },
        )
        return first_row(res, 0) is not None or first_row(res, 1) is not None

    async def record_visited_system(
        self,
        agent_symbol: str,
        system_symbol: str,
        now: datetime | None = None,
    ) -> None:
        """Idempotently record `agent->visited_system->system` if not already linked."""
        now_iso = (now or datetime.now(UTC)).isoformat()
        await self.execute_tx(
            """
            LET $existing = SELECT id FROM visited_system WHERE in = $agent_id AND out = $system_id LIMIT 1;
            IF array::len($existing) == 0 {
                RELATE $agent_id->visited_system->$system_id SET first_visited_at = $now_iso;
            };
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "system_id": self.rid("system", system_symbol),
                "now_iso": now_iso,
            },
        )

    # ------------------------------------------------------------------
    # Waypoints, Jump Gates, Constructions
    # ------------------------------------------------------------------

    async def get_waypoint_raw(self, waypoint_symbol: str) -> Waypoint | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("waypoint", waypoint_symbol)},
        )
        row = first_row(res, 0)
        return self._to_waypoint(row) if row is not None else None

    async def list_system_waypoints_raw(
        self,
        system_symbol: str,
        waypoint_type: str | None = None,
    ) -> list[Waypoint]:
        if waypoint_type is not None:
            res = await self.query(
                """
                SELECT * FROM waypoint
                WHERE system_symbol = $system_symbol AND type = $waypoint_type
                ORDER BY symbol ASC;
                """,
                {"system_symbol": system_symbol, "waypoint_type": waypoint_type},
            )
        else:
            res = await self.query(
                """
                SELECT * FROM waypoint
                WHERE system_symbol = $system_symbol
                ORDER BY symbol ASC;
                """,
                {"system_symbol": system_symbol},
            )
        return [self._to_waypoint(r) for r in all_rows(res, 0)]

    async def get_jump_gate(self, waypoint_symbol: str) -> JumpGate:
        res = await self.query(
            "SELECT VALUE out.symbol FROM jump_connected WHERE in = $gate_id;",
            {"gate_id": self.rid("waypoint", waypoint_symbol)},
        )
        connections = sorted({str(sym) for sym in scalar_list(res, 0) if sym})
        return JumpGate(symbol=waypoint_symbol, connections=connections)

    async def get_construction(self, waypoint_symbol: str) -> Construction | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("construction", waypoint_symbol)},
        )
        row = first_row(res, 0)
        return self._to_construction(row) if row is not None else None

    async def _execute_tx_with_mvcc_retry(
        self,
        surql: str,
        params: dict[str, Any],
        *,
        max_mvcc_retries: int = 12,
        base_delay: float = 0.0015,
    ) -> list[Any]:
        """Execute a single-roundtrip transaction, retrying only transient datastore MVCC write conflicts."""
        for attempt in range(max_mvcc_retries + 1):
            try:
                return await self.execute_tx(surql, params)
            except OCCConflictError as exc:
                if not _is_mvcc_write_conflict(exc.reason) or attempt >= max_mvcc_retries:
                    raise
                jitter = random.uniform(0.5, 1.5)
                await asyncio.sleep(base_delay * min(8, 2**attempt) * jitter)
        raise RuntimeError("Unreachable MVCC retry loop termination")

    async def execute_construction_supply_occ(
        self,
        waypoint_symbol: str,
        ship_symbol: str,
        trade_symbol: TradeSymbol | str,
        units: int,
        *,
        agent_symbol: str | None = None,
        expected_ship_version: int | None = None,
        expected_construction_version: int | None = None,
        expected_waypoint_version: int | None = None,
    ) -> tuple[Construction, ShipCargo]:
        """Atomically supply `units` of `trade_symbol` from `ship.cargo` to `construction:<waypoint_symbol>`.

        Caps supplied units to remaining needed (`required - fulfilled`), and when all materials
        reach `fulfilled >= required`, atomically sets `construction.isComplete = True`,
        `waypoint.isUnderConstruction = False`, and removes `UNDER_CONSTRUCTION` from `waypoint.traits`.
        """
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Construction supply units must be >= 1 (got {units}).",
                status_code=400,
            )

        if isinstance(trade_symbol, TradeSymbol):
            trade_sym = trade_symbol
        else:
            raw_sym = str(trade_symbol).strip().upper()
            try:
                trade_sym = TradeSymbol(raw_sym)
            except ValueError as exc:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Invalid trade symbol {trade_symbol!r}.",
                    status_code=400,
                ) from exc

        clean_wp = waypoint_symbol.strip()
        clean_ship = ship_symbol.strip()
        if not clean_wp or not clean_ship:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Waypoint symbol and ship symbol must not be empty.",
                status_code=404,
            )

        ship_rid = self.rid("ship", clean_ship)
        construction_rid = self.rid("construction", clean_wp)
        waypoint_rid = self.rid("waypoint", clean_wp)
        norm_agent = agent_symbol.strip().upper() if agent_symbol is not None else None
        agent_rid = self.rid("agent", norm_agent) if norm_agent is not None else None

        async def _attempt() -> tuple[Construction, ShipCargo]:
            ship_select = (
                "SELECT * FROM $ship_id WHERE agent = $agent_id LIMIT 1;"
                if agent_rid is not None
                else "SELECT * FROM $ship_id LIMIT 1;"
            )
            q_params: dict[str, Any] = {
                "ship_id": ship_rid,
                "construction_id": construction_rid,
                "waypoint_id": waypoint_rid,
            }
            if agent_rid is not None:
                q_params["agent_id"] = agent_rid

            res = await self.query(
                f"""
                {ship_select}
                SELECT * FROM $construction_id LIMIT 1;
                SELECT * FROM $waypoint_id LIMIT 1;
                """,
                q_params,
            )
            ship_row = first_row(res, 0)
            construction_row = first_row(res, 1)
            waypoint_row = first_row(res, 2)

            if ship_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Ship {clean_ship!r} not found.",
                    status_code=404,
                )
            if waypoint_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Waypoint {clean_wp!r} not found.",
                    status_code=404,
                )
            if construction_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Construction site at {clean_wp!r} not found.",
                    status_code=404,
                )

            ship_ver = int(ship_row.get("version", 1))
            construction_ver = int(construction_row.get("version", 1))
            waypoint_ver = int(waypoint_row.get("version", 1))

            nav = ship_row.get("nav") or {}
            nav_status = str(nav.get("status", ""))
            nav_wp = str(nav.get("waypointSymbol", ""))
            if nav_status == ShipNavStatus.IN_TRANSIT.value:
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    f"Ship {clean_ship!r} cannot supply a construction site while in transit.",
                    status_code=400,
                )
            if nav_wp != clean_wp:
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Ship {clean_ship!r} is at {nav_wp!r}, expected construction waypoint {clean_wp!r}.",
                    status_code=400,
                    data={"shipWaypoint": nav_wp, "constructionWaypoint": clean_wp},
                )

            waypoint = self._to_waypoint(waypoint_row)
            construction = self._to_construction(construction_row)
            if not waypoint.isUnderConstruction or construction.isComplete:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Waypoint {clean_wp!r} is not under construction.",
                    status_code=400,
                )

            materials = list(construction.materials)
            mat_idx = next(
                (idx for idx, mat in enumerate(materials) if mat.tradeSymbol == trade_sym),
                None,
            )
            if mat_idx is None:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Construction site at {clean_wp!r} does not require {trade_sym.value}.",
                    status_code=400,
                    data={"tradeSymbol": trade_sym.value},
                )

            target_mat = materials[mat_idx]
            remaining = target_mat.required - target_mat.fulfilled
            if remaining <= 0:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Construction material {trade_sym.value} at {clean_wp!r} is already completely fulfilled.",
                    status_code=400,
                    data={
                        "tradeSymbol": trade_sym.value,
                        "required": target_mat.required,
                        "fulfilled": target_mat.fulfilled,
                    },
                )

            current_cargo = ShipCargo.model_validate(ship_row["cargo"])
            # Ensure the ship holds at least the requested `units` in cargo
            _ = remove_cargo_item(current_cargo, trade_sym, int(units))

            effective_units = min(int(units), remaining)
            new_cargo = remove_cargo_item(current_cargo, trade_sym, effective_units)
            validate_cargo_integrity(new_cargo)

            new_fulfilled = min(target_mat.required, target_mat.fulfilled + effective_units)
            updated_materials: list[ConstructionMaterial] = list(materials)
            updated_materials[mat_idx] = target_mat.model_copy(
                update={"fulfilled": new_fulfilled}
            )

            all_complete = all(m.fulfilled >= m.required for m in updated_materials)
            new_is_complete = bool(all_complete)
            new_is_under_construction = not new_is_complete
            if new_is_complete:
                updated_traits = [
                    t.model_dump(mode="json")
                    for t in waypoint.traits
                    if t.symbol != WaypointTraitSymbol.UNDER_CONSTRUCTION
                ]
            else:
                updated_traits = [t.model_dump(mode="json") for t in waypoint.traits]

            if expected_ship_version is not None and ship_ver != expected_ship_version:
                raise OCCConflictError("SHIP")
            if (
                expected_construction_version is not None
                and construction_ver != expected_construction_version
            ):
                raise OCCConflictError("CONSTRUCTION")
            if expected_waypoint_version is not None and waypoint_ver != expected_waypoint_version:
                raise OCCConflictError("WAYPOINT")

            agent_where = "AND agent = $agent_id" if agent_rid is not None else ""
            tx_params: dict[str, Any] = {
                "ship_id": ship_rid,
                "ship_ver": ship_ver,
                "construction_id": construction_rid,
                "construction_ver": construction_ver,
                "waypoint_id": waypoint_rid,
                "waypoint_ver": waypoint_ver,
                "waypoint_symbol": clean_wp,
                "trade_symbol": trade_sym.value,
                "effective_units": int(effective_units),
                "cargo_capacity": int(new_cargo.capacity),
                "new_cargo_units": int(new_cargo.units),
                "new_cargo": new_cargo.model_dump(mode="json"),
                "new_materials": [m.model_dump(mode="json") for m in updated_materials],
                "new_is_complete": new_is_complete,
                "new_is_under_construction": new_is_under_construction,
                "new_traits": updated_traits,
            }
            if agent_rid is not None:
                tx_params["agent_id"] = agent_rid

            surql = f"""
            BEGIN TRANSACTION;

            LET $ship_upd = UPDATE $ship_id SET
                cargo = $new_cargo,
                version += 1
            WHERE version = $ship_ver
              AND nav.status != 'IN_TRANSIT'
              AND nav.waypointSymbol = $waypoint_symbol
              AND cargo.capacity = $cargo_capacity
              AND cargo.units >= $effective_units
              AND (cargo.units - $effective_units) = $new_cargo_units
              AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= $effective_units]) > 0
              {agent_where}
            RETURN AFTER;
            IF array::len($ship_upd) == 0 {{
                THROW "CONFLICT:SHIP";
            }};

            LET $cons_upd = UPDATE $construction_id SET
                materials = $new_materials,
                is_complete = $new_is_complete,
                version += 1
            WHERE version = $construction_ver
              AND is_complete = false
            RETURN AFTER;
            IF array::len($cons_upd) == 0 {{
                THROW "CONFLICT:CONSTRUCTION";
            }};

            LET $wp_upd = UPDATE $waypoint_id SET
                is_under_construction = $new_is_under_construction,
                traits = $new_traits,
                version += 1
            WHERE version = $waypoint_ver
              AND is_under_construction = true
            RETURN AFTER;
            IF array::len($wp_upd) == 0 {{
                THROW "CONFLICT:WAYPOINT";
            }};

            {{
                construction: $cons_upd[0],
                ship: $ship_upd[0],
                waypoint: $wp_upd[0]
            }};
            COMMIT TRANSACTION;
            """
            outputs = await self._execute_tx_with_mvcc_retry(surql, tx_params)
            bundle = _extract_tx_bundle(outputs)
            return (
                self._to_construction(bundle["construction"]),
                ShipCargo.model_validate(bundle["ship"]["cargo"]),
            )

        if (
            expected_ship_version is not None
            or expected_construction_version is not None
            or expected_waypoint_version is not None
        ):
            return await _attempt()
        return await run_occ_transaction(_attempt, max_retries=10, base_delay=0.002)

    # ------------------------------------------------------------------
    # Model Mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _to_faction(row: dict[str, Any]) -> Faction:
        return Faction(
            symbol=row["symbol"],
            name=row["name"],
            description=row["description"],
            headquarters=row.get("headquarters"),
            traits=row.get("traits", []),
            isRecruiting=bool(row.get("is_recruiting", False)),
        )

    @staticmethod
    def _to_system(row: dict[str, Any]) -> System:
        return System(
            symbol=row["symbol"],
            sectorSymbol=row["sector_symbol"],
            constellation=row.get("constellation"),
            name=row.get("name"),
            type=row["type"],
            x=int(row["x"]),
            y=int(row["y"]),
            waypoints=row.get("waypoints", []),
            factions=row.get("factions", []),
        )

    @staticmethod
    def _to_construction(row: dict[str, Any]) -> Construction:
        return Construction(
            symbol=str(row["symbol"]),
            materials=row.get("materials", []),
            isComplete=bool(row.get("is_complete", False)),
        )

    @staticmethod
    def _to_waypoint(row: dict[str, Any]) -> Waypoint:
        return Waypoint(
            symbol=row["symbol"],
            type=row["type"],
            systemSymbol=row["system_symbol"],
            x=int(row["x"]),
            y=int(row["y"]),
            orbitals=row.get("orbitals", []),
            orbits=row.get("orbits"),
            faction=row.get("faction"),
            traits=row.get("traits", []),
            modifiers=row.get("modifiers", []),
            chart=row.get("chart"),
            isUnderConstruction=bool(row.get("is_under_construction", False)),
        )
