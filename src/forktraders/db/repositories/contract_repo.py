"""Repository for Contracts, Faction Reputation edges, and atomic contract lifecycle OCC transactions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import random
from typing import Any

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import (
    BaseRepository,
    OCCConflictError,
    all_rows,
    count_value,
    extract_id,
    first_row,
    run_occ_transaction,
)
from forktraders.db.repositories.market_repo import remove_cargo_item, validate_cargo_integrity
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import Agent, Contract, ContractDeliverGood
from forktraders.schemas.enums import ContractType, FactionSymbol, ShipNavStatus, TradeSymbol
from forktraders.schemas.fleet import ShipCargo


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_utc_datetime(raw: datetime | str) -> datetime:
    dt = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
    return _ensure_utc(dt)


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


@dataclass(frozen=True, slots=True)
class ContractRecord:
    """Hydrated `Contract` paired with its owning agent symbol, revocation flag, and OCC `version`."""

    contract: Contract
    agent_symbol: str
    revoked: bool
    version: int


class ContractRepository(BaseRepository):
    """Data access and single-roundtrip SurrealQL OCC transactions for contracts and faction reputation."""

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

    # ------------------------------------------------------------------
    # Reads: Contracts & Faction Reputation
    # ------------------------------------------------------------------

    async def get_agent_contract_row(
        self,
        agent_symbol: str,
        contract_id: str,
    ) -> dict[str, Any] | None:
        """Fetch raw `contract:<contract_id>` row owned by `agent_symbol` using parameterized `RecordID`."""
        clean_id = contract_id.strip()
        if not clean_id:
            return None
        res = await self.query(
            "SELECT * FROM $id WHERE agent = $agent_id LIMIT 1;",
            {
                "id": self.rid("contract", clean_id),
                "agent_id": self.rid("agent", agent_symbol.strip().upper()),
            },
        )
        return first_row(res, 0)

    async def get_agent_contract_record(
        self,
        agent_symbol: str,
        contract_id: str,
    ) -> ContractRecord | None:
        """Fetch and hydrate `ContractRecord` for `contract:<contract_id>` owned by `agent_symbol`."""
        row = await self.get_agent_contract_row(agent_symbol, contract_id)
        return self.row_to_record(row) if row is not None else None

    async def get_agent_contract(
        self,
        agent_symbol: str,
        contract_id: str,
    ) -> Contract | None:
        """Fetch and hydrate OpenAPI `Contract` for `contract:<contract_id>` owned by `agent_symbol`."""
        row = await self.get_agent_contract_row(agent_symbol, contract_id)
        return self.row_to_contract(row) if row is not None else None

    async def list_agent_contract_records(
        self,
        agent_symbol: str,
        page: int = 1,
        limit: int = 10,
    ) -> tuple[list[ContractRecord], int]:
        """List paginated `ContractRecord` entries belonging to `agent_symbol`."""
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM contract WHERE agent = $agent_id GROUP ALL;
            SELECT * FROM contract
            WHERE agent = $agent_id
            ORDER BY created_at ASC, contract_id ASC, id ASC
            LIMIT $limit START $offset;
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.strip().upper()),
                "limit": int(limit),
                "offset": int(offset),
            },
        )
        total = count_value(res, 0)
        records = [self.row_to_record(r) for r in all_rows(res, 1)]
        return records, total

    async def list_agent_contracts(
        self,
        agent_symbol: str,
        page: int = 1,
        limit: int = 10,
    ) -> tuple[list[Contract], int]:
        """List paginated OpenAPI `Contract` entries belonging to `agent_symbol`."""
        records, total = await self.list_agent_contract_records(
            agent_symbol,
            page=page,
            limit=limit,
        )
        return [rec.contract for rec in records], total

    async def get_faction_reputation(
        self,
        agent_symbol: str,
        faction_symbol: FactionSymbol | str,
    ) -> int:
        """Read `agent->faction_reputation->faction` edge reputation, defaulting to `0`."""
        raw_faction = (
            faction_symbol.value
            if isinstance(faction_symbol, FactionSymbol)
            else str(faction_symbol).strip().upper()
        )
        if not raw_faction:
            return 0
        res = await self.query(
            """
            SELECT reputation FROM faction_reputation
            WHERE in = $agent_id AND out = $faction_id
            LIMIT 1;
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.strip().upper()),
                "faction_id": self.rid("faction", raw_faction),
            },
        )
        row = first_row(res, 0)
        if row is None:
            return 0
        return int(row.get("reputation", 0))

    # ------------------------------------------------------------------
    # OCC Mutations: Negotiate, Accept, Deliver, Fulfill, Reclaim Expired
    # ------------------------------------------------------------------

    async def create_negotiated_contract_occ(
        self,
        agent_symbol: str,
        contract: Contract,
        *,
        ship_symbol: str | None = None,
        expected_agent_version: int | None = None,
        now: datetime | None = None,
    ) -> Contract:
        """Atomically enforce max 1 active/unfulfilled/non-expired contract per agent and persist `contract:<id>`."""
        norm_agent = agent_symbol.strip().upper()
        agent_id = self.rid("agent", norm_agent)
        contract_rid = self.rid("contract", contract.id)
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        c_dump = contract.model_dump(mode="json")
        contract_doc: dict[str, Any] = {
            "contract_id": contract.id,
            "faction_symbol": contract.factionSymbol,
            "type": contract.type.value,
            "terms": c_dump["terms"],
            "accepted": bool(contract.accepted),
            "fulfilled": bool(contract.fulfilled),
            "expiration": c_dump["expiration"],
            "deadline_to_accept": c_dump["deadlineToAccept"],
            "revoked": False,
            "expired": False,
            "created_at": now_iso,
            "version": 1,
        }

        async def _attempt() -> Contract:
            queries = [
                "SELECT * FROM $agent_id LIMIT 1;",
                """
                SELECT * FROM contract
                WHERE agent = $agent_id
                  AND fulfilled = false
                  AND (revoked IS NONE OR revoked = false);
                """,
                "SELECT id FROM $contract_id LIMIT 1;",
            ]
            q_params: dict[str, Any] = {
                "agent_id": agent_id,
                "contract_id": contract_rid,
            }
            if ship_symbol is not None:
                queries.append("SELECT * FROM $ship_id WHERE agent = $agent_id LIMIT 1;")
                q_params["ship_id"] = self.rid("ship", ship_symbol)

            res = await self.query("\n".join(queries), q_params)
            agent_row = first_row(res, 0)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {norm_agent!r} not found.",
                    status_code=404,
                )

            agent_ver = int(agent_row.get("version", 1))
            if expected_agent_version is not None and agent_ver != expected_agent_version:
                raise OCCConflictError("AGENT")

            for existing_row in all_rows(res, 1):
                if self._is_row_active_contract(existing_row, current_time):
                    existing_cid = str(
                        existing_row.get("contract_id") or extract_id(existing_row["id"])
                    )
                    raise AppError(
                        ErrorCode.CONTRACT_LIMIT_REACHED,
                        f"Agent {norm_agent!r} already has an active or offered contract ({existing_cid!r}).",
                        status_code=400,
                        data={"contractId": existing_cid},
                    )

            if first_row(res, 2) is not None:
                raise AppError(
                    ErrorCode.CONCURRENCY_CONFLICT,
                    f"Contract {contract.id!r} already exists.",
                    status_code=409,
                    data={"contractId": contract.id},
                )

            ship_block = ""
            tx_params: dict[str, Any] = {
                "agent_id": agent_id,
                "agent_ver": agent_ver,
                "contract_id": contract_rid,
                "doc": contract_doc,
                "now_iso": now_iso,
            }
            if ship_symbol is not None:
                ship_row = first_row(res, 3)
                if ship_row is None:
                    raise AppError(
                        ErrorCode.NOT_FOUND,
                        f"Ship {ship_symbol!r} not found for agent {norm_agent!r}.",
                        status_code=404,
                    )
                if ship_row.get("nav", {}).get("status") == ShipNavStatus.IN_TRANSIT.value:
                    raise AppError(
                        ErrorCode.SHIP_IN_TRANSIT,
                        f"Ship {ship_symbol!r} cannot negotiate a contract while in transit.",
                        status_code=400,
                    )
                tx_params["ship_id"] = self.rid("ship", ship_symbol)
                ship_block = """
                LET $ship_chk = SELECT id FROM $ship_id
                                WHERE agent = $agent_id AND nav.status != 'IN_TRANSIT'
                                LIMIT 1;
                IF array::len($ship_chk) == 0 {
                    THROW "CONFLICT:SHIP";
                };
                """

            surql = f"""
            BEGIN TRANSACTION;

            LET $agent_upd = UPDATE $agent_id SET
                version += 1
            WHERE version = $agent_ver
            RETURN AFTER;
            IF array::len($agent_upd) == 0 {{
                THROW "CONFLICT:AGENT";
            }};
            {ship_block}
            LET $active = SELECT id FROM contract
                          WHERE agent = $agent_id
                            AND fulfilled = false
                            AND (revoked IS NONE OR revoked = false)
                            AND (
                                (accepted = true AND <datetime>terms.deadline > <datetime>$now_iso)
                                OR (
                                    accepted = false
                                    AND (
                                        (deadline_to_accept IS NOT NONE AND <datetime>deadline_to_accept > <datetime>$now_iso)
                                        OR (deadline_to_accept IS NONE AND <datetime>expiration > <datetime>$now_iso)
                                    )
                                )
                            )
                          LIMIT 1;
            IF array::len($active) > 0 {{
                THROW "CONFLICT:CONTRACT_LIMIT_REACHED";
            }};

            LET $dup = SELECT id FROM $contract_id LIMIT 1;
            IF array::len($dup) > 0 {{
                THROW "CONFLICT:CONTRACT_EXISTS";
            }};

            LET $created = CREATE $contract_id CONTENT {{
                agent: $agent_id,
                contract_id: $doc.contract_id,
                faction_symbol: $doc.faction_symbol,
                type: $doc.type,
                terms: $doc.terms,
                accepted: $doc.accepted,
                fulfilled: $doc.fulfilled,
                expiration: $doc.expiration,
                deadline_to_accept: $doc.deadline_to_accept,
                revoked: $doc.revoked,
                expired: $doc.expired,
                created_at: $doc.created_at,
                version: $doc.version
            }} RETURN AFTER;

            {{
                contract: $created[0]
            }};
            COMMIT TRANSACTION;
            """
            try:
                outputs = await self._execute_tx_with_mvcc_retry(surql, tx_params)
            except OCCConflictError as exc:
                if exc.reason == "CONTRACT_LIMIT_REACHED":
                    raise AppError(
                        ErrorCode.CONTRACT_LIMIT_REACHED,
                        f"Agent {norm_agent!r} already has an active or offered contract.",
                        status_code=400,
                    ) from exc
                raise
            bundle = _extract_tx_bundle(outputs)
            return self.row_to_contract(bundle["contract"])

        if expected_agent_version is not None:
            return await _attempt()
        return await run_occ_transaction(_attempt, max_retries=10, base_delay=0.002)

    async def execute_accept_occ(
        self,
        agent_symbol: str,
        contract_id: str,
        *,
        expected_contract_version: int | None = None,
        expected_agent_version: int | None = None,
        now: datetime | None = None,
    ) -> tuple[Contract, Agent]:
        """Atomically accept an unaccepted, non-expired contract and credit `payment.onAccepted` to `agent.credits`."""
        norm_agent = agent_symbol.strip().upper()
        clean_cid = contract_id.strip()
        if not clean_cid:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Contract ID must not be empty.",
                status_code=404,
            )
        agent_id = self.rid("agent", norm_agent)
        contract_rid = self.rid("contract", clean_cid)
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        async def _attempt() -> tuple[Contract, Agent]:
            res = await self.query(
                """
                SELECT * FROM $contract_id WHERE agent = $agent_id LIMIT 1;
                SELECT * FROM $agent_id LIMIT 1;
                """,
                {
                    "contract_id": contract_rid,
                    "agent_id": agent_id,
                },
            )
            contract_row = first_row(res, 0)
            agent_row = first_row(res, 1)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {norm_agent!r} not found.",
                    status_code=404,
                )
            if contract_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Contract {clean_cid!r} not found.",
                    status_code=404,
                )

            contract_rec = self.row_to_record(contract_row)
            contract = contract_rec.contract
            agent_ver = int(agent_row.get("version", 1))

            if contract.fulfilled:
                raise AppError(
                    ErrorCode.CONTRACT_ALREADY_FULFILLED,
                    f"Contract {clean_cid!r} has already been fulfilled.",
                    status_code=400,
                )
            if contract.accepted:
                raise AppError(
                    ErrorCode.CONTRACT_ALREADY_ACCEPTED,
                    f"Contract {clean_cid!r} has already been accepted.",
                    status_code=400,
                )
            accept_deadline = _ensure_utc(contract.deadlineToAccept or contract.expiration)
            if contract_rec.revoked or accept_deadline <= current_time:
                raise AppError(
                    ErrorCode.CONTRACT_EXPIRED,
                    f"Contract {clean_cid!r} deadline to accept ({accept_deadline.isoformat()}) has passed.",
                    status_code=400,
                )

            if (
                expected_contract_version is not None
                and contract_rec.version != expected_contract_version
            ):
                raise OCCConflictError("CONTRACT")
            if expected_agent_version is not None and agent_ver != expected_agent_version:
                raise OCCConflictError("AGENT")

            surql = """
            BEGIN TRANSACTION;

            LET $c_upd = UPDATE $contract_id SET
                accepted = true,
                version += 1
            WHERE agent = $agent_id
              AND version = $contract_ver
              AND accepted = false
              AND fulfilled = false
              AND (revoked IS NONE OR revoked = false)
              AND (
                  (deadline_to_accept IS NOT NONE AND <datetime>deadline_to_accept > <datetime>$now_iso)
                  OR (deadline_to_accept IS NONE AND <datetime>expiration > <datetime>$now_iso)
              )
            RETURN AFTER;
            IF array::len($c_upd) == 0 {
                THROW "CONFLICT:CONTRACT";
            };

            LET $a_upd = UPDATE $agent_id SET
                credits += $on_accepted,
                version += 1
            WHERE version = $agent_ver
            RETURN AFTER;
            IF array::len($a_upd) == 0 {
                THROW "CONFLICT:AGENT";
            };

            {
                contract: $c_upd[0],
                agent: $a_upd[0]
            };
            COMMIT TRANSACTION;
            """
            outputs = await self._execute_tx_with_mvcc_retry(
                surql,
                {
                    "contract_id": contract_rid,
                    "agent_id": agent_id,
                    "contract_ver": contract_rec.version,
                    "agent_ver": agent_ver,
                    "on_accepted": int(contract.terms.payment.onAccepted),
                    "now_iso": now_iso,
                },
            )
            bundle = _extract_tx_bundle(outputs)
            return (
                self.row_to_contract(bundle["contract"]),
                AgentRepository._to_agent(bundle["agent"]),
            )

        if expected_contract_version is not None or expected_agent_version is not None:
            return await _attempt()
        return await run_occ_transaction(_attempt, max_retries=10, base_delay=0.002)

    async def execute_deliver_occ(
        self,
        agent_symbol: str,
        contract_id: str,
        ship_symbol: str,
        trade_symbol: TradeSymbol | str,
        units: int,
        *,
        expected_contract_version: int | None = None,
        expected_ship_version: int | None = None,
        now: datetime | None = None,
    ) -> tuple[Contract, ShipCargo]:
        """Atomically deliver `units` from `ship.cargo` into `contract.terms.deliver[i]`, capping at `unitsRequired`."""
        if units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Contract delivery units must be >= 1 (got {units}).",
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

        norm_agent = agent_symbol.strip().upper()
        clean_cid = contract_id.strip()
        if not clean_cid:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Contract ID must not be empty.",
                status_code=404,
            )

        agent_id = self.rid("agent", norm_agent)
        contract_rid = self.rid("contract", clean_cid)
        ship_rid = self.rid("ship", ship_symbol)
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        async def _attempt() -> tuple[Contract, ShipCargo]:
            res = await self.query(
                """
                SELECT * FROM $contract_id WHERE agent = $agent_id LIMIT 1;
                SELECT * FROM $ship_id WHERE agent = $agent_id LIMIT 1;
                """,
                {
                    "contract_id": contract_rid,
                    "ship_id": ship_rid,
                    "agent_id": agent_id,
                },
            )
            contract_row = first_row(res, 0)
            ship_row = first_row(res, 1)

            if contract_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Contract {clean_cid!r} not found.",
                    status_code=404,
                )
            if ship_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Ship {ship_symbol!r} not found for agent {norm_agent!r}.",
                    status_code=404,
                )

            contract_rec = self.row_to_record(contract_row)
            contract = contract_rec.contract
            ship_ver = int(ship_row.get("version", 1))

            if contract_rec.revoked:
                raise AppError(
                    ErrorCode.CONTRACT_EXPIRED,
                    f"Contract {clean_cid!r} has expired and been revoked.",
                    status_code=400,
                )
            if not contract.accepted:
                raise AppError(
                    ErrorCode.CONTRACT_NOT_ACCEPTED,
                    f"Contract {clean_cid!r} must be accepted before delivering cargo.",
                    status_code=400,
                )
            if contract.fulfilled:
                raise AppError(
                    ErrorCode.CONTRACT_ALREADY_FULFILLED,
                    f"Contract {clean_cid!r} has already been fulfilled.",
                    status_code=400,
                )
            deadline = _ensure_utc(contract.terms.deadline)
            if deadline <= current_time:
                raise AppError(
                    ErrorCode.CONTRACT_EXPIRED,
                    f"Contract {clean_cid!r} fulfillment deadline ({deadline.isoformat()}) has passed.",
                    status_code=400,
                )

            nav = ship_row.get("nav") or {}
            nav_status = str(nav.get("status", ""))
            nav_wp = str(nav.get("waypointSymbol", ""))
            if nav_status == ShipNavStatus.IN_TRANSIT.value:
                raise AppError(
                    ErrorCode.SHIP_IN_TRANSIT,
                    f"Ship {ship_symbol!r} cannot deliver contract cargo while in transit.",
                    status_code=400,
                )

            deliver_items = list(contract.terms.deliver or [])
            matching_indices = [
                idx for idx, item in enumerate(deliver_items) if item.tradeSymbol == trade_sym.value
            ]
            if not matching_indices:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Contract {clean_cid!r} does not require trade good {trade_sym.value}.",
                    status_code=400,
                    data={"tradeSymbol": trade_sym.value},
                )

            dest_indices = [
                idx for idx in matching_indices if deliver_items[idx].destinationSymbol == nav_wp
            ]
            if not dest_indices:
                expected_dest = deliver_items[matching_indices[0]].destinationSymbol
                raise AppError(
                    ErrorCode.NAVIGATE_INVALID_DESTINATION,
                    f"Ship {ship_symbol!r} is at {nav_wp!r}, expected delivery destination {expected_dest!r}.",
                    status_code=400,
                    data={"waypointSymbol": nav_wp, "destinationSymbol": expected_dest},
                )

            # Prefer an unfulfilled matching slot at this destination if multiple exist
            target_idx = next(
                (
                    idx
                    for idx in dest_indices
                    if deliver_items[idx].unitsFulfilled < deliver_items[idx].unitsRequired
                ),
                dest_indices[0],
            )
            target_item = deliver_items[target_idx]
            remaining = target_item.unitsRequired - target_item.unitsFulfilled
            if remaining <= 0:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Contract delivery requirement for {trade_sym.value} is already completely fulfilled.",
                    status_code=400,
                    data={
                        "tradeSymbol": trade_sym.value,
                        "unitsRequired": target_item.unitsRequired,
                        "unitsFulfilled": target_item.unitsFulfilled,
                    },
                )

            current_cargo = ShipCargo.model_validate(ship_row["cargo"])
            # Verify ship actually carries at least the requested `units` in cargo before capping
            _ = remove_cargo_item(current_cargo, trade_sym, int(units))

            effective_units = min(int(units), remaining)
            new_cargo = remove_cargo_item(current_cargo, trade_sym, effective_units)
            validate_cargo_integrity(new_cargo)

            new_fulfilled = min(
                target_item.unitsRequired,
                target_item.unitsFulfilled + effective_units,
            )
            updated_deliver: list[ContractDeliverGood] = list(deliver_items)
            updated_deliver[target_idx] = target_item.model_copy(
                update={"unitsFulfilled": new_fulfilled}
            )
            updated_terms = contract.terms.model_copy(update={"deliver": updated_deliver})

            if (
                expected_contract_version is not None
                and contract_rec.version != expected_contract_version
            ):
                raise OCCConflictError("CONTRACT")
            if expected_ship_version is not None and ship_ver != expected_ship_version:
                raise OCCConflictError("SHIP")

            surql = """
            BEGIN TRANSACTION;

            LET $ship_upd = UPDATE $ship_id SET
                cargo = $new_cargo,
                version += 1
            WHERE version = $ship_ver
              AND agent = $agent_id
              AND nav.status != 'IN_TRANSIT'
              AND nav.waypointSymbol = $destination_symbol
              AND cargo.capacity = $cargo_capacity
              AND cargo.units >= $effective_units
              AND (cargo.units - $effective_units) = $new_cargo_units
              AND array::len(cargo.inventory[WHERE symbol = $trade_symbol AND units >= $effective_units]) > 0
            RETURN AFTER;
            IF array::len($ship_upd) == 0 {
                THROW "CONFLICT:SHIP";
            };

            LET $c_upd = UPDATE $contract_id SET
                terms = $new_terms,
                version += 1
            WHERE version = $contract_ver
              AND agent = $agent_id
              AND accepted = true
              AND fulfilled = false
              AND (revoked IS NONE OR revoked = false)
              AND <datetime>terms.deadline > <datetime>$now_iso
            RETURN AFTER;
            IF array::len($c_upd) == 0 {
                THROW "CONFLICT:CONTRACT";
            };

            {
                contract: $c_upd[0],
                ship: $ship_upd[0]
            };
            COMMIT TRANSACTION;
            """
            outputs = await self._execute_tx_with_mvcc_retry(
                surql,
                {
                    "ship_id": ship_rid,
                    "ship_ver": ship_ver,
                    "contract_id": contract_rid,
                    "contract_ver": contract_rec.version,
                    "agent_id": agent_id,
                    "destination_symbol": target_item.destinationSymbol,
                    "trade_symbol": trade_sym.value,
                    "effective_units": int(effective_units),
                    "cargo_capacity": int(new_cargo.capacity),
                    "new_cargo_units": int(new_cargo.units),
                    "new_cargo": new_cargo.model_dump(mode="json"),
                    "new_terms": updated_terms.model_dump(mode="json"),
                    "now_iso": now_iso,
                },
            )
            bundle = _extract_tx_bundle(outputs)
            return (
                self.row_to_contract(bundle["contract"]),
                ShipCargo.model_validate(bundle["ship"]["cargo"]),
            )

        if expected_contract_version is not None or expected_ship_version is not None:
            return await _attempt()
        return await run_occ_transaction(_attempt, max_retries=10, base_delay=0.002)

    async def execute_fulfill_occ(
        self,
        agent_symbol: str,
        contract_id: str,
        new_reputation: int,
        *,
        expected_contract_version: int | None = None,
        expected_agent_version: int | None = None,
        now: datetime | None = None,
    ) -> tuple[Contract, Agent]:
        """Atomically fulfill a completed contract, credit `payment.onFulfilled`, and upsert `faction_reputation`."""
        norm_agent = agent_symbol.strip().upper()
        clean_cid = contract_id.strip()
        if not clean_cid:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Contract ID must not be empty.",
                status_code=404,
            )

        agent_id = self.rid("agent", norm_agent)
        contract_rid = self.rid("contract", clean_cid)
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        async def _attempt() -> tuple[Contract, Agent]:
            res = await self.query(
                """
                SELECT * FROM $contract_id WHERE agent = $agent_id LIMIT 1;
                SELECT * FROM $agent_id LIMIT 1;
                """,
                {
                    "contract_id": contract_rid,
                    "agent_id": agent_id,
                },
            )
            contract_row = first_row(res, 0)
            agent_row = first_row(res, 1)

            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {norm_agent!r} not found.",
                    status_code=404,
                )
            if contract_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Contract {clean_cid!r} not found.",
                    status_code=404,
                )

            contract_rec = self.row_to_record(contract_row)
            contract = contract_rec.contract
            agent_ver = int(agent_row.get("version", 1))

            if contract_rec.revoked:
                raise AppError(
                    ErrorCode.CONTRACT_EXPIRED,
                    f"Contract {clean_cid!r} has expired and been revoked.",
                    status_code=400,
                )
            if not contract.accepted:
                raise AppError(
                    ErrorCode.CONTRACT_NOT_ACCEPTED,
                    f"Contract {clean_cid!r} must be accepted before fulfillment.",
                    status_code=400,
                )
            if contract.fulfilled:
                raise AppError(
                    ErrorCode.CONTRACT_ALREADY_FULFILLED,
                    f"Contract {clean_cid!r} has already been fulfilled.",
                    status_code=400,
                )

            unfulfilled = [
                item
                for item in (contract.terms.deliver or [])
                if item.unitsFulfilled < item.unitsRequired
            ]
            if unfulfilled:
                first_missing = unfulfilled[0]
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    (
                        f"Contract {clean_cid!r} delivery terms are not yet fulfilled "
                        f"({first_missing.tradeSymbol}: {first_missing.unitsFulfilled}/{first_missing.unitsRequired})."
                    ),
                    status_code=400,
                    data={
                        "tradeSymbol": first_missing.tradeSymbol,
                        "unitsFulfilled": first_missing.unitsFulfilled,
                        "unitsRequired": first_missing.unitsRequired,
                    },
                )

            if (
                expected_contract_version is not None
                and contract_rec.version != expected_contract_version
            ):
                raise OCCConflictError("CONTRACT")
            if expected_agent_version is not None and agent_ver != expected_agent_version:
                raise OCCConflictError("AGENT")

            faction_sym = contract.factionSymbol.strip().upper()
            faction_id = self.rid("faction", faction_sym)

            surql = """
            BEGIN TRANSACTION;

            LET $c_upd = UPDATE $contract_id SET
                fulfilled = true,
                version += 1
            WHERE agent = $agent_id
              AND version = $contract_ver
              AND accepted = true
              AND fulfilled = false
              AND (revoked IS NONE OR revoked = false)
              AND (
                  terms.deliver IS NONE
                  OR array::len(terms.deliver[WHERE unitsFulfilled < unitsRequired]) = 0
              )
            RETURN AFTER;
            IF array::len($c_upd) == 0 {
                THROW "CONFLICT:CONTRACT";
            };

            LET $a_upd = UPDATE $agent_id SET
                credits += $on_fulfilled,
                version += 1
            WHERE version = $agent_ver
            RETURN AFTER;
            IF array::len($a_upd) == 0 {
                THROW "CONFLICT:AGENT";
            };

            LET $existing_rep = SELECT id FROM faction_reputation
                                WHERE in = $agent_id AND out = $faction_id
                                LIMIT 1;
            IF array::len($existing_rep) > 0 {
                UPDATE faction_reputation SET
                    reputation = $new_reputation,
                    updated_at = $now_iso
                WHERE in = $agent_id AND out = $faction_id;
            } ELSE {
                RELATE $agent_id->faction_reputation->$faction_id SET
                    reputation = $new_reputation,
                    updated_at = $now_iso;
            };

            {
                contract: $c_upd[0],
                agent: $a_upd[0]
            };
            COMMIT TRANSACTION;
            """
            outputs = await self._execute_tx_with_mvcc_retry(
                surql,
                {
                    "contract_id": contract_rid,
                    "agent_id": agent_id,
                    "faction_id": faction_id,
                    "contract_ver": contract_rec.version,
                    "agent_ver": agent_ver,
                    "on_fulfilled": int(contract.terms.payment.onFulfilled),
                    "new_reputation": int(new_reputation),
                    "now_iso": now_iso,
                },
            )
            bundle = _extract_tx_bundle(outputs)
            return (
                self.row_to_contract(bundle["contract"]),
                AgentRepository._to_agent(bundle["agent"]),
            )

        if expected_contract_version is not None or expected_agent_version is not None:
            return await _attempt()
        return await run_occ_transaction(_attempt, max_retries=10, base_delay=0.002)

    async def reclaim_expired_contract_occ(
        self,
        agent_symbol: str,
        contract_id: str,
        *,
        new_reputation: int | None = None,
        reputation_penalty: int = 5,
        expected_contract_version: int | None = None,
        expected_agent_version: int | None = None,
        now: datetime | None = None,
    ) -> tuple[Contract, Agent]:
        """Atomically revoke an expired accepted unfulfilled contract, clawing back `onAccepted` (allowing negative credits) and reducing reputation."""
        norm_agent = agent_symbol.strip().upper()
        clean_cid = contract_id.strip()
        if not clean_cid:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Contract ID must not be empty.",
                status_code=404,
            )

        agent_id = self.rid("agent", norm_agent)
        contract_rid = self.rid("contract", clean_cid)
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        penalty = abs(int(reputation_penalty))

        async def _attempt() -> tuple[Contract, Agent]:
            res = await self.query(
                """
                SELECT * FROM $contract_id WHERE agent = $agent_id LIMIT 1;
                SELECT * FROM $agent_id LIMIT 1;
                """,
                {
                    "contract_id": contract_rid,
                    "agent_id": agent_id,
                },
            )
            contract_row = first_row(res, 0)
            agent_row = first_row(res, 1)

            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {norm_agent!r} not found.",
                    status_code=404,
                )
            if contract_row is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Contract {clean_cid!r} not found.",
                    status_code=404,
                )

            contract_rec = self.row_to_record(contract_row)
            contract = contract_rec.contract
            agent = AgentRepository._to_agent(agent_row)
            agent_ver = int(agent_row.get("version", 1))
            deadline = _ensure_utc(contract.terms.deadline)

            # Idempotent guard: only reclaim if accepted, unfulfilled, not yet revoked, and past deadline
            if (
                not contract.accepted
                or contract.fulfilled
                or contract_rec.revoked
                or deadline > current_time
            ):
                return contract, agent

            if (
                expected_contract_version is not None
                and contract_rec.version != expected_contract_version
            ):
                raise OCCConflictError("CONTRACT")
            if expected_agent_version is not None and agent_ver != expected_agent_version:
                raise OCCConflictError("AGENT")

            faction_sym = contract.factionSymbol.strip().upper()
            faction_id = self.rid("faction", faction_sym)
            if new_reputation is not None:
                resolved_reputation = int(new_reputation)
            else:
                current_rep = await self.get_faction_reputation(norm_agent, faction_sym)
                resolved_reputation = current_rep - penalty

            surql = """
            BEGIN TRANSACTION;

            LET $c_upd = UPDATE $contract_id SET
                revoked = true,
                expired = true,
                reclaimed_at = $now_iso,
                version += 1
            WHERE agent = $agent_id
              AND version = $contract_ver
              AND accepted = true
              AND fulfilled = false
              AND (revoked IS NONE OR revoked = false)
              AND <datetime>terms.deadline <= <datetime>$now_iso
            RETURN AFTER;
            IF array::len($c_upd) == 0 {
                THROW "CONFLICT:CONTRACT";
            };

            LET $a_upd = UPDATE $agent_id SET
                credits -= $on_accepted,
                version += 1
            WHERE version = $agent_ver
            RETURN AFTER;
            IF array::len($a_upd) == 0 {
                THROW "CONFLICT:AGENT";
            };

            LET $existing_rep = SELECT id FROM faction_reputation
                                WHERE in = $agent_id AND out = $faction_id
                                LIMIT 1;
            IF array::len($existing_rep) > 0 {
                UPDATE faction_reputation SET
                    reputation = $target_reputation,
                    updated_at = $now_iso
                WHERE in = $agent_id AND out = $faction_id;
            } ELSE {
                RELATE $agent_id->faction_reputation->$faction_id SET
                    reputation = $target_reputation,
                    updated_at = $now_iso;
            };

            {
                contract: $c_upd[0],
                agent: $a_upd[0]
            };
            COMMIT TRANSACTION;
            """
            outputs = await self._execute_tx_with_mvcc_retry(
                surql,
                {
                    "contract_id": contract_rid,
                    "agent_id": agent_id,
                    "faction_id": faction_id,
                    "contract_ver": contract_rec.version,
                    "agent_ver": agent_ver,
                    "on_accepted": int(contract.terms.payment.onAccepted),
                    "target_reputation": resolved_reputation,
                    "now_iso": now_iso,
                },
            )
            bundle = _extract_tx_bundle(outputs)
            return (
                self.row_to_contract(bundle["contract"]),
                AgentRepository._to_agent(bundle["agent"]),
            )

        if expected_contract_version is not None or expected_agent_version is not None:
            return await _attempt()
        return await run_occ_transaction(_attempt, max_retries=10, base_delay=0.002)

    async def reclaim_all_expired_contracts_occ(
        self,
        agent_symbol: str,
        *,
        reputation_penalty: int = 5,
        now: datetime | None = None,
    ) -> list[tuple[Contract, Agent]]:
        """Find and atomically reclaim all expired, accepted, unfulfilled, non-revoked contracts for `agent_symbol`."""
        norm_agent = agent_symbol.strip().upper()
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        res = await self.query(
            """
            SELECT * FROM contract
            WHERE agent = $agent_id
              AND accepted = true
              AND fulfilled = false
              AND (revoked IS NONE OR revoked = false)
              AND <datetime>terms.deadline <= <datetime>$now_iso
            ORDER BY created_at ASC, contract_id ASC, id ASC;
            """,
            {
                "agent_id": self.rid("agent", norm_agent),
                "now_iso": now_iso,
            },
        )
        reclaimed: list[tuple[Contract, Agent]] = []
        for row in all_rows(res, 0):
            cid = str(row.get("contract_id") or extract_id(row["id"]))
            result = await self.reclaim_expired_contract_occ(
                norm_agent,
                cid,
                reputation_penalty=reputation_penalty,
                now=current_time,
            )
            reclaimed.append(result)
        return reclaimed

    # ------------------------------------------------------------------
    # Model Mappers & Helpers
    # ------------------------------------------------------------------

    @classmethod
    def _is_row_active_contract(cls, row: dict[str, Any], now: datetime) -> bool:
        if bool(row.get("fulfilled", False)) or bool(row.get("revoked", False)):
            return False
        accepted = bool(row.get("accepted", False))
        if accepted:
            terms = row.get("terms") or {}
            raw_deadline = terms.get("deadline")
            if raw_deadline is None:
                return True
            return _parse_utc_datetime(raw_deadline) > now
        raw_accept_deadline = row.get("deadline_to_accept") or row.get("expiration")
        if raw_accept_deadline is None:
            return True
        return _parse_utc_datetime(raw_accept_deadline) > now

    @classmethod
    def row_to_contract(cls, row: dict[str, Any]) -> Contract:
        cid = str(row.get("contract_id") or extract_id(row["id"]))
        raw_deadline_to_accept = row.get("deadline_to_accept")
        return Contract.model_validate(
            {
                "id": cid,
                "factionSymbol": str(row["faction_symbol"]),
                "type": ContractType(str(row["type"])),
                "terms": row["terms"],
                "accepted": bool(row.get("accepted", False)),
                "fulfilled": bool(row.get("fulfilled", False)),
                "expiration": row["expiration"],
                "deadlineToAccept": raw_deadline_to_accept,
            }
        )

    @classmethod
    def row_to_record(cls, row: dict[str, Any]) -> ContractRecord:
        contract = cls.row_to_contract(row)
        agent_symbol = extract_id(row["agent"])
        revoked = bool(row.get("revoked", False))
        version = int(row.get("version", 1))
        return ContractRecord(
            contract=contract,
            agent_symbol=agent_symbol,
            revoked=revoked,
            version=version,
        )
