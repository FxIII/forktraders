"""Repository for Surveys, resource extraction/siphon/refinement, and atomic waypoint charting."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import random
from typing import Any
from uuid import uuid4

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import (
    BaseRepository,
    OCCConflictError,
    first_row,
)
from forktraders.db.repositories.market_repo import (
    add_cargo_item,
    remove_cargo_item,
    validate_cargo_integrity,
)
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ComponentHealth, ComponentWear, TradeAmount
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ShipNavStatus,
    SurveySize,
    TradeSymbol,
    WaypointModifierSymbol,
)
from forktraders.schemas.fleet import (
    Cooldown,
    ShipCargo,
    ShipEngine,
    ShipFrame,
    ShipReactor,
    Survey,
    SurveyDeposit,
)
from forktraders.schemas.transactions import ChartTransaction
from forktraders.schemas.world import Chart, Waypoint, WaypointModifier


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_utc_datetime(raw: datetime | str) -> datetime:
    dt = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
    return _ensure_utc(dt)


def _clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, round(float(value), 6)))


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


def _build_cooldown_doc(
    ship_symbol: str,
    *,
    now: datetime,
    new_cooldown: Cooldown | None = None,
    cooldown_seconds: int | None = None,
) -> dict[str, Any]:
    if new_cooldown is not None:
        total = max(0, int(new_cooldown.totalSeconds))
        exp = (
            _ensure_utc(new_cooldown.expiration).isoformat()
            if new_cooldown.expiration is not None
            else (
                (now + timedelta(seconds=total)).isoformat()
                if total > 0
                else None
            )
        )
        return {
            "shipSymbol": ship_symbol,
            "totalSeconds": total,
            "expiration": exp,
        }

    total = max(0, int(cooldown_seconds or 0))
    exp = (now + timedelta(seconds=total)).isoformat() if total > 0 else None
    return {
        "shipSymbol": ship_symbol,
        "totalSeconds": total,
        "expiration": exp,
    }


def _append_ship_health_clauses(
    set_clauses: list[str],
    params: dict[str, Any],
    *,
    wear: ComponentWear | None = None,
    new_frame: ShipFrame | None = None,
    new_reactor: ShipReactor | None = None,
    new_engine: ShipEngine | None = None,
    frame_health: ComponentHealth | None = None,
    reactor_health: ComponentHealth | None = None,
    engine_health: ComponentHealth | None = None,
) -> None:
    """Append SurrealQL `SET` clauses for full component replacement, explicit health, or relative wear deltas."""
    # Frame
    if new_frame is not None:
        set_clauses.append("frame = $new_frame")
        params["new_frame"] = new_frame.model_dump(mode="json")
    elif frame_health is not None:
        set_clauses.append("frame.condition = $frame_condition")
        set_clauses.append("frame.integrity = $frame_integrity")
        params["frame_condition"] = _clamp_unit(frame_health.condition)
        params["frame_integrity"] = _clamp_unit(frame_health.integrity)
    elif wear is not None and (
        wear.frame_condition_delta != 0.0 or wear.frame_integrity_delta != 0.0
    ):
        set_clauses.append(
            "frame.condition = math::clamp(frame.condition + $frame_cond_delta, 0.0, 1.0)"
        )
        set_clauses.append(
            "frame.integrity = math::clamp(frame.integrity + $frame_int_delta, 0.0, 1.0)"
        )
        params["frame_cond_delta"] = float(wear.frame_condition_delta)
        params["frame_int_delta"] = float(wear.frame_integrity_delta)

    # Reactor
    if new_reactor is not None:
        set_clauses.append("reactor = $new_reactor")
        params["new_reactor"] = new_reactor.model_dump(mode="json")
    elif reactor_health is not None:
        set_clauses.append("reactor.condition = $reactor_condition")
        set_clauses.append("reactor.integrity = $reactor_integrity")
        params["reactor_condition"] = _clamp_unit(reactor_health.condition)
        params["reactor_integrity"] = _clamp_unit(reactor_health.integrity)
    elif wear is not None and (
        wear.reactor_condition_delta != 0.0 or wear.reactor_integrity_delta != 0.0
    ):
        set_clauses.append(
            "reactor.condition = math::clamp(reactor.condition + $reactor_cond_delta, 0.0, 1.0)"
        )
        set_clauses.append(
            "reactor.integrity = math::clamp(reactor.integrity + $reactor_int_delta, 0.0, 1.0)"
        )
        params["reactor_cond_delta"] = float(wear.reactor_condition_delta)
        params["reactor_int_delta"] = float(wear.reactor_integrity_delta)

    # Engine
    if new_engine is not None:
        set_clauses.append("engine = $new_engine")
        params["new_engine"] = new_engine.model_dump(mode="json")
    elif engine_health is not None:
        set_clauses.append("engine.condition = $engine_condition")
        set_clauses.append("engine.integrity = $engine_integrity")
        params["engine_condition"] = _clamp_unit(engine_health.condition)
        params["engine_integrity"] = _clamp_unit(engine_health.integrity)
    elif wear is not None and (
        wear.engine_condition_delta != 0.0 or wear.engine_integrity_delta != 0.0
    ):
        set_clauses.append(
            "engine.condition = math::clamp(engine.condition + $engine_cond_delta, 0.0, 1.0)"
        )
        set_clauses.append(
            "engine.integrity = math::clamp(engine.integrity + $engine_int_delta, 0.0, 1.0)"
        )
        params["engine_cond_delta"] = float(wear.engine_condition_delta)
        params["engine_int_delta"] = float(wear.engine_integrity_delta)


def apply_waypoint_modifier_changes(
    current_modifiers: Sequence[WaypointModifier] | None,
    *,
    added_modifiers: Sequence[WaypointModifier] = (),
    removed_modifiers: Sequence[WaypointModifierSymbol] = (),
) -> list[WaypointModifier]:
    """Compute updated `Waypoint.modifiers` after removing `removed_modifiers` and merging `added_modifiers`."""
    removed_set = set(removed_modifiers)
    by_symbol: dict[WaypointModifierSymbol, WaypointModifier] = {}
    for mod in current_modifiers or ():
        if mod.symbol not in removed_set:
            by_symbol[mod.symbol] = mod
    for mod in added_modifiers:
        if mod.symbol not in removed_set:
            by_symbol[mod.symbol] = mod
    return list(by_symbol.values())


def apply_refinement_to_cargo(
    cargo: ShipCargo,
    *,
    consumed: Sequence[TradeAmount],
    produced: Sequence[TradeAmount],
    catalog_goods: Mapping[TradeSymbol | str, TradeGood] | None = None,
) -> ShipCargo:
    """Remove `consumed` items first and add `produced` items, enforcing availability and capacity."""
    updated = cargo
    for item in consumed:
        if item.units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Refinement consumed units must be >= 1 (got {item.units}).",
                status_code=400,
            )
        updated = remove_cargo_item(updated, item.trade_symbol, item.units)

    existing_meta: dict[TradeSymbol, TradeGood] = {
        inv.symbol: TradeGood(symbol=inv.symbol, name=inv.name, description=inv.description)
        for inv in cargo.inventory
    }
    if catalog_goods is not None:
        for key, good in catalog_goods.items():
            sym = key if isinstance(key, TradeSymbol) else TradeSymbol(str(key))
            existing_meta[sym] = good

    for item in produced:
        if item.units < 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Refinement produced units must be >= 1 (got {item.units}).",
                status_code=400,
            )
        good = existing_meta.get(item.trade_symbol)
        if good is None:
            readable_name = item.trade_symbol.value.replace("_", " ").title()
            good = TradeGood(
                symbol=item.trade_symbol,
                name=readable_name,
                description=f"Refined {readable_name.lower()}.",
            )
        updated = add_cargo_item(updated, good, item.units)

    validate_cargo_integrity(updated)
    return updated


@dataclass(frozen=True, slots=True)
class SurveyPersistenceItem:
    """Pairs a signed OpenAPI `Survey` with its initial `uses_remaining` (`max_extractions`)."""

    survey: Survey
    uses_remaining: int


@dataclass(frozen=True, slots=True)
class SurveyRecord:
    """Hydrated `survey:<signature>` database record."""

    survey: Survey
    waypoint_symbol: str
    max_extractions: int
    uses_remaining: int
    version: int

    @property
    def signature(self) -> str:
        return self.survey.signature

    @property
    def deposits(self) -> list[SurveyDeposit]:
        return self.survey.deposits

    @property
    def expiration(self) -> datetime:
        return self.survey.expiration

    @property
    def size(self) -> SurveySize:
        return self.survey.size

    @property
    def is_exhausted(self) -> bool:
        return self.uses_remaining <= 0


@dataclass(frozen=True, slots=True)
class CreateSurveysResult:
    """Atomic result of `create_surveys_occ`."""

    ship_record: ShipRecord
    survey_records: list[SurveyRecord]

    @property
    def surveys(self) -> list[Survey]:
        return [rec.survey for rec in self.survey_records]

    @property
    def cooldown(self) -> Cooldown:
        return self.ship_record.ship.cooldown


@dataclass(frozen=True, slots=True)
class ExtractExecutionResult:
    """Atomic result of `execute_extract_occ` (with or without `Survey` and `WaypointModifier` changes)."""

    ship_record: ShipRecord
    survey_record: SurveyRecord | None = None
    waypoint: Waypoint | None = None
    waypoint_version: int | None = None

    @property
    def cargo(self) -> ShipCargo:
        return self.ship_record.ship.cargo

    @property
    def cooldown(self) -> Cooldown:
        return self.ship_record.ship.cooldown


@dataclass(frozen=True, slots=True)
class SiphonExecutionResult:
    """Atomic result of `execute_siphon_occ`."""

    ship_record: ShipRecord

    @property
    def cargo(self) -> ShipCargo:
        return self.ship_record.ship.cargo

    @property
    def cooldown(self) -> Cooldown:
        return self.ship_record.ship.cooldown


@dataclass(frozen=True, slots=True)
class RefineExecutionResult:
    """Atomic result of `execute_refine_occ`."""

    ship_record: ShipRecord
    consumed: list[TradeAmount]
    produced: list[TradeAmount]

    @property
    def cargo(self) -> ShipCargo:
        return self.ship_record.ship.cargo

    @property
    def cooldown(self) -> Cooldown:
        return self.ship_record.ship.cooldown


@dataclass(frozen=True, slots=True)
class ChartExecutionResult:
    """Atomic result of `execute_chart_occ`."""

    chart: Chart
    waypoint: Waypoint
    waypoint_version: int
    transaction: ChartTransaction
    agent: Agent
    agent_version: int


class SurveyRepository(BaseRepository):
    """Data access and single-roundtrip SurrealQL OCC mutations for surveys, resources, and charting."""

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
    # Reads
    # ------------------------------------------------------------------

    async def get_survey_row(self, signature: str) -> dict[str, Any] | None:
        """Fetch raw `survey:<signature>` row using parameterized `RecordID`."""
        clean = signature.strip()
        if not clean:
            return None
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("survey", clean)},
        )
        return first_row(res, 0)

    async def get_survey(self, signature: str) -> SurveyRecord | None:
        """Fetch and hydrate `SurveyRecord` for `survey:<signature>`."""
        row = await self.get_survey_row(signature)
        return self.row_to_record(row) if row is not None else None

    async def get_waypoint_record(self, waypoint_symbol: str) -> tuple[Waypoint, int] | None:
        """Fetch `(Waypoint, version)` for `waypoint:<waypoint_symbol>`."""
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("waypoint", waypoint_symbol)},
        )
        row = first_row(res, 0)
        if row is None:
            return None
        return UniverseRepository._to_waypoint(row), int(row.get("version", 1))

    async def get_catalog_good(self, symbol: TradeSymbol | str) -> TradeGood | None:
        """Fetch a `TradeGood` entry from `catalog_item:<symbol>` if present."""
        key = symbol.value if isinstance(symbol, TradeSymbol) else str(symbol).strip().upper()
        if not key:
            return None
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("catalog_item", key)},
        )
        row = first_row(res, 0)
        if row is None or row.get("kind") != "GOOD":
            return None
        return TradeGood.model_validate(row["payload"])

    # ------------------------------------------------------------------
    # OCC Mutations: Surveys & Resources
    # ------------------------------------------------------------------

    async def create_surveys_occ(
        self,
        *,
        ship_symbol: str,
        expected_ship_version: int,
        surveys: Sequence[SurveyPersistenceItem | tuple[Survey, int] | Survey],
        uses_remaining: Sequence[int] | int | None = None,
        default_uses_remaining: int = 1,
        agent_symbol: str | None = None,
        waypoint_symbol: str | None = None,
        expected_status: ShipNavStatus | None = ShipNavStatus.IN_ORBIT,
        new_cooldown: Cooldown | None = None,
        cooldown_seconds: int | None = None,
        wear: ComponentWear | None = None,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        frame_health: ComponentHealth | None = None,
        reactor_health: ComponentHealth | None = None,
        engine_health: ComponentHealth | None = None,
        now: datetime | None = None,
    ) -> CreateSurveysResult:
        """Atomically persist `survey:<signature>` records and update `ship` cooldown, wear/health, and `version`."""
        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        normalized_items: list[SurveyPersistenceItem] = []
        uses_seq = (
            list(uses_remaining)
            if isinstance(uses_remaining, Sequence) and not isinstance(uses_remaining, (str, bytes))
            else None
        )
        if uses_seq is not None and len(uses_seq) != len(surveys):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"uses_remaining length ({len(uses_seq)}) must match surveys length ({len(surveys)}).",
                status_code=400,
            )

        seen_signatures: set[str] = set()
        for idx, entry in enumerate(surveys):
            if isinstance(entry, SurveyPersistenceItem):
                srv = entry.survey
                uses = int(entry.uses_remaining)
            elif isinstance(entry, tuple):
                srv, raw_uses = entry
                uses = int(raw_uses)
            else:
                srv = entry
                if uses_seq is not None:
                    uses = int(uses_seq[idx])
                elif isinstance(uses_remaining, int):
                    uses = int(uses_remaining)
                else:
                    uses = int(default_uses_remaining)

            if uses < 1:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Survey uses_remaining must be >= 1 on creation (got {uses}).",
                    status_code=400,
                )
            if waypoint_symbol is not None and srv.symbol != waypoint_symbol:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Survey symbol {srv.symbol!r} does not match waypoint {waypoint_symbol!r}.",
                    status_code=400,
                )
            if srv.signature in seen_signatures:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Duplicate survey signature {srv.signature!r} in batch.",
                    status_code=400,
                )
            seen_signatures.add(srv.signature)
            normalized_items.append(SurveyPersistenceItem(survey=srv, uses_remaining=uses))

        survey_ids = [self.rid("survey", item.survey.signature) for item in normalized_items]
        survey_docs: list[dict[str, Any]] = [
            {
                "id": survey_ids[idx],
                "doc": {
                    "signature": item.survey.signature,
                    "waypoint_symbol": item.survey.symbol,
                    "deposits": [d.model_dump(mode="json") for d in item.survey.deposits],
                    "expiration": _ensure_utc(item.survey.expiration).isoformat(),
                    "size": item.survey.size.value,
                    "max_extractions": item.uses_remaining,
                    "uses_remaining": item.uses_remaining,
                    "version": 1,
                },
            }
            for idx, item in enumerate(normalized_items)
        ]

        set_clauses = [
            "cooldown = $cooldown",
            "version += 1",
        ]
        where_clauses = [
            "version = $expected_ship_version",
            "(cooldown.expiration IS NONE OR <datetime>cooldown.expiration <= <datetime>$now_iso)",
        ]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "expected_ship_version": int(expected_ship_version),
            "cooldown": _build_cooldown_doc(
                ship_symbol,
                now=current_time,
                new_cooldown=new_cooldown,
                cooldown_seconds=cooldown_seconds,
            ),
            "now_iso": now_iso,
            "surveys": survey_docs,
            "survey_ids": survey_ids,
        }
        if agent_symbol is not None:
            where_clauses.append("agent = $agent_id")
            params["agent_id"] = self.rid("agent", agent_symbol.strip().upper())
        if expected_status is not None:
            where_clauses.append("nav.status = $expected_status")
            params["expected_status"] = expected_status.value
        if waypoint_symbol is not None:
            where_clauses.append("nav.waypointSymbol = $waypoint_symbol")
            params["waypoint_symbol"] = waypoint_symbol

        _append_ship_health_clauses(
            set_clauses,
            params,
            wear=wear,
            new_frame=new_frame,
            new_reactor=new_reactor,
            new_engine=new_engine,
            frame_health=frame_health,
            reactor_health=reactor_health,
            engine_health=engine_health,
        )

        set_sql = ",\n            ".join(set_clauses)
        where_sql = "\n          AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;

        LET $ship_upd = UPDATE $ship_id SET
            {set_sql}
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {{
            THROW "CONFLICT:SHIP";
        }};

        FOR $entry IN $surveys {{
            LET $dup = SELECT id FROM $entry.id LIMIT 1;
            IF array::len($dup) > 0 {{
                THROW "CONFLICT:SURVEY_EXISTS";
            }};
            CREATE $entry.id CONTENT $entry.doc;
        }};

        LET $created_surveys = IF array::len($survey_ids) > 0 THEN (SELECT * FROM $survey_ids) ELSE [] END;

        {{
            ship: $ship_upd[0],
            surveys: $created_surveys
        }};
        COMMIT TRANSACTION;
        """
        outputs = await self._execute_tx_with_mvcc_retry(surql, params)
        bundle = _extract_tx_bundle(outputs)
        ship_rec = ShipRepository.row_to_record(bundle["ship"], now=current_time)
        by_sig = {
            str(r["signature"]): self.row_to_record(r)
            for r in bundle.get("surveys", [])
            if isinstance(r, dict)
        }
        created_records = [
            by_sig[item.survey.signature]
            for item in normalized_items
            if item.survey.signature in by_sig
        ]
        return CreateSurveysResult(
            ship_record=ship_rec,
            survey_records=created_records,
        )

    async def execute_extract_occ(
        self,
        *,
        ship_symbol: str,
        expected_ship_version: int,
        new_cargo: ShipCargo,
        units_added: int | None = None,
        agent_symbol: str | None = None,
        waypoint_symbol: str | None = None,
        expected_status: ShipNavStatus | None = ShipNavStatus.IN_ORBIT,
        survey_signature: str | None = None,
        survey: Survey | None = None,
        delete_exhausted_survey: bool = False,
        new_waypoint_modifiers: Sequence[WaypointModifier] | None = None,
        expected_waypoint_version: int | None = None,
        new_cooldown: Cooldown | None = None,
        cooldown_seconds: int | None = None,
        wear: ComponentWear | None = None,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        frame_health: ComponentHealth | None = None,
        reactor_health: ComponentHealth | None = None,
        engine_health: ComponentHealth | None = None,
        now: datetime | None = None,
    ) -> ExtractExecutionResult:
        """Atomically execute resource extraction on `ship` with optional `survey` decrement and `waypoint.modifiers` update.

        When `survey_signature` (or `survey`) is provided, atomically decrements
        `survey.uses_remaining` guarded by `uses_remaining > 0 AND <datetime>expiration > <datetime>$now_iso`
        in the same single-roundtrip SurrealQL transaction, preventing over-extraction under
        concurrent multi-ship `extract/survey` bursts.
        """
        validate_cargo_integrity(new_cargo)
        if units_added is not None and units_added < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Extracted units_added must be >= 0 (got {units_added}).",
                status_code=400,
            )
        if survey_signature is not None and survey is not None and survey_signature != survey.signature:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Conflicting survey_signature and survey.signature passed to execute_extract_occ.",
                status_code=400,
            )

        resolved_sig = survey.signature if survey is not None else survey_signature
        resolved_wp_symbol = waypoint_symbol or (survey.symbol if survey is not None else None)
        if survey is not None and waypoint_symbol is not None and survey.symbol != waypoint_symbol:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Survey waypoint {survey.symbol!r} does not match ship waypoint {waypoint_symbol!r}.",
                status_code=400,
            )
        if new_waypoint_modifiers is not None and not resolved_wp_symbol:
            raise ValueError(
                "waypoint_symbol is required when updating new_waypoint_modifiers in execute_extract_occ."
            )

        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        set_clauses = [
            "cargo = $new_cargo",
            "cooldown = $cooldown",
            "version += 1",
        ]
        where_clauses = [
            "version = $expected_ship_version",
            "cargo.capacity = $cargo_capacity",
            "$new_cargo_units <= cargo.capacity",
            "(cooldown.expiration IS NONE OR <datetime>cooldown.expiration <= <datetime>$now_iso)",
        ]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "expected_ship_version": int(expected_ship_version),
            "new_cargo": new_cargo.model_dump(mode="json"),
            "cargo_capacity": int(new_cargo.capacity),
            "new_cargo_units": int(new_cargo.units),
            "cooldown": _build_cooldown_doc(
                ship_symbol,
                now=current_time,
                new_cooldown=new_cooldown,
                cooldown_seconds=cooldown_seconds,
            ),
            "now_iso": now_iso,
        }
        if units_added is not None:
            where_clauses.append("(cargo.units + $units_added) <= cargo.capacity")
            where_clauses.append("(cargo.units + $units_added) = $new_cargo_units")
            params["units_added"] = int(units_added)
        if agent_symbol is not None:
            where_clauses.append("agent = $agent_id")
            params["agent_id"] = self.rid("agent", agent_symbol.strip().upper())
        if expected_status is not None:
            where_clauses.append("nav.status = $expected_status")
            params["expected_status"] = expected_status.value
        if resolved_wp_symbol is not None:
            where_clauses.append("nav.waypointSymbol = $waypoint_symbol")
            params["waypoint_symbol"] = resolved_wp_symbol

        _append_ship_health_clauses(
            set_clauses,
            params,
            wear=wear,
            new_frame=new_frame,
            new_reactor=new_reactor,
            new_engine=new_engine,
            frame_health=frame_health,
            reactor_health=reactor_health,
            engine_health=engine_health,
        )

        survey_block = "LET $survey_out = NONE;"
        if resolved_sig is not None:
            clean_sig = resolved_sig.strip()
            if not clean_sig:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Survey signature must be non-empty.",
                    status_code=400,
                )
            params["survey_id"] = self.rid("survey", clean_sig)
            params["delete_exhausted_survey"] = bool(delete_exhausted_survey)

            if resolved_wp_symbol is not None:
                survey_wp_where = "AND waypoint_symbol = $waypoint_symbol"
                survey_wp_diag = """
                IF $existing_survey[0].waypoint_symbol != $waypoint_symbol {
                    THROW "CONFLICT:SURVEY_WAYPOINT_MISMATCH";
                };
                """
            else:
                survey_wp_where = ""
                survey_wp_diag = ""

            survey_block = f"""
            LET $survey_upd = UPDATE $survey_id SET
                uses_remaining -= 1,
                version += 1
            WHERE uses_remaining > 0
              AND <datetime>expiration > <datetime>$now_iso
              {survey_wp_where}
            RETURN AFTER;
            IF array::len($survey_upd) == 0 {{
                LET $existing_survey = SELECT waypoint_symbol, uses_remaining, expiration FROM $survey_id LIMIT 1;
                IF array::len($existing_survey) == 0 {{
                    THROW "CONFLICT:SURVEY_NOT_FOUND";
                }};
                {survey_wp_diag}
                IF <datetime>$existing_survey[0].expiration <= <datetime>$now_iso {{
                    THROW "CONFLICT:SURVEY_EXPIRED";
                }};
                THROW "CONFLICT:SURVEY_EXHAUSTED";
            }};
            LET $survey_out = $survey_upd[0];
            IF $delete_exhausted_survey AND $survey_out.uses_remaining <= 0 {{
                DELETE $survey_id;
            }};
            """

        waypoint_block = "LET $wp_out = NONE;"
        if new_waypoint_modifiers is not None:
            assert resolved_wp_symbol is not None
            params["waypoint_id"] = self.rid("waypoint", resolved_wp_symbol)
            params["new_modifiers"] = [m.model_dump(mode="json") for m in new_waypoint_modifiers]
            if expected_waypoint_version is not None:
                params["expected_waypoint_version"] = int(expected_waypoint_version)
                wp_where = "WHERE version = $expected_waypoint_version"
            else:
                wp_where = ""
            waypoint_block = f"""
            LET $wp_upd = UPDATE $waypoint_id SET
                modifiers = $new_modifiers,
                version += 1
            {wp_where}
            RETURN AFTER;
            IF array::len($wp_upd) == 0 {{
                THROW "CONFLICT:WAYPOINT";
            }};
            LET $wp_out = $wp_upd[0];
            """

        set_sql = ",\n            ".join(set_clauses)
        where_sql = "\n          AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;

        {survey_block}

        LET $ship_upd = UPDATE $ship_id SET
            {set_sql}
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {{
            THROW "CONFLICT:SHIP";
        }};

        {waypoint_block}

        {{
            ship: $ship_upd[0],
            survey: $survey_out,
            waypoint: $wp_out
        }};
        COMMIT TRANSACTION;
        """

        try:
            outputs = await self._execute_tx_with_mvcc_retry(surql, params)
        except OCCConflictError as exc:
            if exc.reason == "SURVEY_EXHAUSTED":
                raise AppError(
                    ErrorCode.CONCURRENCY_CONFLICT,
                    "Survey has been exhausted.",
                    status_code=409,
                    data={"reason": "SURVEY_EXHAUSTED", "signature": resolved_sig},
                ) from exc
            if exc.reason == "SURVEY_EXPIRED":
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Survey has expired.",
                    status_code=400,
                    data={"reason": "SURVEY_EXPIRED", "signature": resolved_sig},
                ) from exc
            if exc.reason == "SURVEY_WAYPOINT_MISMATCH":
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Survey does not belong to the ship's current waypoint.",
                    status_code=400,
                    data={"reason": "SURVEY_WAYPOINT_MISMATCH", "signature": resolved_sig},
                ) from exc
            if exc.reason == "SURVEY_NOT_FOUND":
                raise AppError(
                    ErrorCode.CONCURRENCY_CONFLICT if delete_exhausted_survey else ErrorCode.VALIDATION_ERROR,
                    "Survey does not exist or has already been exhausted.",
                    status_code=409 if delete_exhausted_survey else 400,
                    data={"reason": "SURVEY_NOT_FOUND", "signature": resolved_sig},
                ) from exc
            raise

        bundle = _extract_tx_bundle(outputs)
        ship_rec = ShipRepository.row_to_record(bundle["ship"], now=current_time)
        survey_row = bundle.get("survey")
        wp_row = bundle.get("waypoint")

        return ExtractExecutionResult(
            ship_record=ship_rec,
            survey_record=self.row_to_record(survey_row) if isinstance(survey_row, dict) else None,
            waypoint=UniverseRepository._to_waypoint(wp_row) if isinstance(wp_row, dict) else None,
            waypoint_version=int(wp_row.get("version", 1)) if isinstance(wp_row, dict) else None,
        )

    async def execute_siphon_occ(
        self,
        *,
        ship_symbol: str,
        expected_ship_version: int,
        new_cargo: ShipCargo,
        units_added: int | None = None,
        agent_symbol: str | None = None,
        waypoint_symbol: str | None = None,
        expected_status: ShipNavStatus | None = ShipNavStatus.IN_ORBIT,
        new_cooldown: Cooldown | None = None,
        cooldown_seconds: int | None = None,
        wear: ComponentWear | None = None,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        frame_health: ComponentHealth | None = None,
        reactor_health: ComponentHealth | None = None,
        engine_health: ComponentHealth | None = None,
        now: datetime | None = None,
    ) -> SiphonExecutionResult:
        """Atomically update `ship` cargo, reactor cooldown, component health/wear, and `version` for gas siphoning."""
        validate_cargo_integrity(new_cargo)
        if units_added is not None and units_added < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Siphoned units_added must be >= 0 (got {units_added}).",
                status_code=400,
            )

        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        set_clauses = [
            "cargo = $new_cargo",
            "cooldown = $cooldown",
            "version += 1",
        ]
        where_clauses = [
            "version = $expected_ship_version",
            "cargo.capacity = $cargo_capacity",
            "$new_cargo_units <= cargo.capacity",
            "(cooldown.expiration IS NONE OR <datetime>cooldown.expiration <= <datetime>$now_iso)",
        ]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "expected_ship_version": int(expected_ship_version),
            "new_cargo": new_cargo.model_dump(mode="json"),
            "cargo_capacity": int(new_cargo.capacity),
            "new_cargo_units": int(new_cargo.units),
            "cooldown": _build_cooldown_doc(
                ship_symbol,
                now=current_time,
                new_cooldown=new_cooldown,
                cooldown_seconds=cooldown_seconds,
            ),
            "now_iso": now_iso,
        }
        if units_added is not None:
            where_clauses.append("(cargo.units + $units_added) <= cargo.capacity")
            where_clauses.append("(cargo.units + $units_added) = $new_cargo_units")
            params["units_added"] = int(units_added)
        if agent_symbol is not None:
            where_clauses.append("agent = $agent_id")
            params["agent_id"] = self.rid("agent", agent_symbol.strip().upper())
        if expected_status is not None:
            where_clauses.append("nav.status = $expected_status")
            params["expected_status"] = expected_status.value
        if waypoint_symbol is not None:
            where_clauses.append("nav.waypointSymbol = $waypoint_symbol")
            params["waypoint_symbol"] = waypoint_symbol

        _append_ship_health_clauses(
            set_clauses,
            params,
            wear=wear,
            new_frame=new_frame,
            new_reactor=new_reactor,
            new_engine=new_engine,
            frame_health=frame_health,
            reactor_health=reactor_health,
            engine_health=engine_health,
        )

        set_sql = ",\n            ".join(set_clauses)
        where_sql = "\n          AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;

        LET $ship_upd = UPDATE $ship_id SET
            {set_sql}
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {{
            THROW "CONFLICT:SHIP";
        }};

        {{
            ship: $ship_upd[0]
        }};
        COMMIT TRANSACTION;
        """
        outputs = await self._execute_tx_with_mvcc_retry(surql, params)
        bundle = _extract_tx_bundle(outputs)
        return SiphonExecutionResult(
            ship_record=ShipRepository.row_to_record(bundle["ship"], now=current_time),
        )

    async def execute_refine_occ(
        self,
        *,
        ship_symbol: str,
        expected_ship_version: int,
        new_cargo: ShipCargo | None = None,
        current_cargo: ShipCargo | None = None,
        consumed: Sequence[TradeAmount] = (),
        produced: Sequence[TradeAmount] = (),
        catalog_goods: Mapping[TradeSymbol | str, TradeGood] | None = None,
        agent_symbol: str | None = None,
        waypoint_symbol: str | None = None,
        expected_status: ShipNavStatus | None = None,
        new_cooldown: Cooldown | None = None,
        cooldown_seconds: int | None = None,
        wear: ComponentWear | None = None,
        new_frame: ShipFrame | None = None,
        new_reactor: ShipReactor | None = None,
        new_engine: ShipEngine | None = None,
        frame_health: ComponentHealth | None = None,
        reactor_health: ComponentHealth | None = None,
        engine_health: ComponentHealth | None = None,
        now: datetime | None = None,
    ) -> RefineExecutionResult:
        """Atomically remove consumed cargo, add produced cargo, set cooldown, apply wear/health, and bump `ship.version`."""
        consumed_list = list(consumed)
        produced_list = list(produced)

        if new_cargo is None:
            if current_cargo is None:
                raise ValueError(
                    "execute_refine_occ requires either `new_cargo` or `current_cargo`."
                )
            resolved_catalog: dict[TradeSymbol | str, TradeGood] = dict(catalog_goods or {})
            existing_syms = {item.symbol for item in current_cargo.inventory}
            for item in produced_list:
                if item.trade_symbol not in existing_syms and item.trade_symbol not in resolved_catalog:
                    db_good = await self.get_catalog_good(item.trade_symbol)
                    if db_good is not None:
                        resolved_catalog[item.trade_symbol] = db_good
            resolved_cargo = apply_refinement_to_cargo(
                current_cargo,
                consumed=consumed_list,
                produced=produced_list,
                catalog_goods=resolved_catalog,
            )
        else:
            resolved_cargo = new_cargo
            validate_cargo_integrity(resolved_cargo)

        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()

        set_clauses = [
            "cargo = $new_cargo",
            "cooldown = $cooldown",
            "version += 1",
        ]
        where_clauses = [
            "version = $expected_ship_version",
            "nav.status != 'IN_TRANSIT'",
            "cargo.capacity = $cargo_capacity",
            "$new_cargo_units <= cargo.capacity",
            "(cooldown.expiration IS NONE OR <datetime>cooldown.expiration <= <datetime>$now_iso)",
        ]
        params: dict[str, Any] = {
            "ship_id": self.rid("ship", ship_symbol),
            "expected_ship_version": int(expected_ship_version),
            "new_cargo": resolved_cargo.model_dump(mode="json"),
            "cargo_capacity": int(resolved_cargo.capacity),
            "new_cargo_units": int(resolved_cargo.units),
            "cooldown": _build_cooldown_doc(
                ship_symbol,
                now=current_time,
                new_cooldown=new_cooldown,
                cooldown_seconds=cooldown_seconds,
            ),
            "now_iso": now_iso,
        }
        if agent_symbol is not None:
            where_clauses.append("agent = $agent_id")
            params["agent_id"] = self.rid("agent", agent_symbol.strip().upper())
        if expected_status is not None:
            where_clauses.append("nav.status = $expected_status")
            params["expected_status"] = expected_status.value
        if waypoint_symbol is not None:
            where_clauses.append("nav.waypointSymbol = $waypoint_symbol")
            params["waypoint_symbol"] = waypoint_symbol

        # Aggregate per-symbol consumed counts so DB-level inventory checks remain exact
        # even if a RefinePlan lists the same symbol more than once.
        consumed_by_sym: dict[TradeSymbol, int] = {}
        for item in consumed_list:
            if item.units < 1:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Refinement consumed units must be >= 1 (got {item.units}).",
                    status_code=400,
                )
            consumed_by_sym[item.trade_symbol] = consumed_by_sym.get(item.trade_symbol, 0) + int(
                item.units
            )

        total_produced = 0
        for item in produced_list:
            if item.units < 1:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Refinement produced units must be >= 1 (got {item.units}).",
                    status_code=400,
                )
            total_produced += int(item.units)

        for idx, (sym, req_units) in enumerate(consumed_by_sym.items()):
            sym_param = f"cons_sym_{idx}"
            units_param = f"cons_units_{idx}"
            where_clauses.append(
                f"array::len(cargo.inventory[WHERE symbol = ${sym_param} AND units >= ${units_param}]) > 0"
            )
            params[sym_param] = sym.value
            params[units_param] = req_units

        if consumed_list or produced_list:
            total_consumed = sum(consumed_by_sym.values())
            where_clauses.append(
                "(cargo.units - $total_consumed + $total_produced) = $new_cargo_units"
            )
            params["total_consumed"] = int(total_consumed)
            params["total_produced"] = int(total_produced)

        _append_ship_health_clauses(
            set_clauses,
            params,
            wear=wear,
            new_frame=new_frame,
            new_reactor=new_reactor,
            new_engine=new_engine,
            frame_health=frame_health,
            reactor_health=reactor_health,
            engine_health=engine_health,
        )

        set_sql = ",\n            ".join(set_clauses)
        where_sql = "\n          AND ".join(where_clauses)
        surql = f"""
        BEGIN TRANSACTION;

        LET $ship_upd = UPDATE $ship_id SET
            {set_sql}
        WHERE {where_sql}
        RETURN AFTER;
        IF array::len($ship_upd) == 0 {{
            THROW "CONFLICT:SHIP";
        }};

        {{
            ship: $ship_upd[0]
        }};
        COMMIT TRANSACTION;
        """
        outputs = await self._execute_tx_with_mvcc_retry(surql, params)
        bundle = _extract_tx_bundle(outputs)
        return RefineExecutionResult(
            ship_record=ShipRepository.row_to_record(bundle["ship"], now=current_time),
            consumed=consumed_list,
            produced=produced_list,
        )

    # ------------------------------------------------------------------
    # OCC Mutation: Charting
    # ------------------------------------------------------------------

    async def execute_chart_occ(
        self,
        *,
        agent_symbol: str,
        ship_symbol: str,
        waypoint_symbol: str,
        reward: int,
        submitted_by: str | None = None,
        expected_waypoint_version: int | None = None,
        expected_agent_version: int | None = None,
        expected_ship_version: int | None = None,
        now: datetime | None = None,
    ) -> ChartExecutionResult:
        """Atomically chart an uncharted waypoint (`chart IS NONE`), strip `UNCHARTED`, reward agent, and log ledger event."""
        if reward < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Chart reward must be >= 0 (got {reward}).",
                status_code=400,
            )

        normalized_agent = agent_symbol.strip().upper()
        if not normalized_agent:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "agent_symbol must be non-empty.",
                status_code=400,
            )

        current_time = _ensure_utc(now or datetime.now(UTC))
        now_iso = current_time.isoformat()
        resolved_submitted_by = (submitted_by or normalized_agent).strip()

        chart_model = Chart(
            waypointSymbol=waypoint_symbol,
            submittedBy=resolved_submitted_by,
            submittedOn=current_time,
        )
        chart_doc = {
            "waypointSymbol": waypoint_symbol,
            "submittedBy": resolved_submitted_by,
            "submittedOn": now_iso,
        }
        ledger_doc = {
            "kind": "CHART",
            "waypoint_symbol": waypoint_symbol,
            "ship_symbol": ship_symbol,
            "trade_symbol": None,
            "total_price": int(reward),
            "timestamp": now_iso,
        }

        ship_where_clauses = [
            "agent = $agent_id",
            "nav.waypointSymbol = $waypoint_symbol",
            "nav.status != 'IN_TRANSIT'",
        ]
        params: dict[str, Any] = {
            "agent_id": self.rid("agent", normalized_agent),
            "ship_id": self.rid("ship", ship_symbol),
            "waypoint_id": self.rid("waypoint", waypoint_symbol),
            "ledger_id": self.rid("ship_ledger_event", uuid4().hex),
            "waypoint_symbol": waypoint_symbol,
            "reward": int(reward),
            "chart_doc": chart_doc,
            "ledger_doc": ledger_doc,
        }
        if expected_ship_version is not None:
            ship_where_clauses.append("version = $expected_ship_version")
            params["expected_ship_version"] = int(expected_ship_version)

        wp_where_clauses = ["chart IS NONE"]
        if expected_waypoint_version is not None:
            wp_where_clauses.append("version = $expected_waypoint_version")
            params["expected_waypoint_version"] = int(expected_waypoint_version)

        if expected_agent_version is not None:
            agent_where_sql = "WHERE version = $expected_agent_version"
            params["expected_agent_version"] = int(expected_agent_version)
        else:
            agent_where_sql = ""

        ship_where_sql = " AND ".join(ship_where_clauses)
        wp_where_sql = " AND ".join(wp_where_clauses)

        surql = f"""
        BEGIN TRANSACTION;

        LET $ship_chk = SELECT id FROM $ship_id
                        WHERE {ship_where_sql}
                        LIMIT 1;
        IF array::len($ship_chk) == 0 {{
            THROW "CONFLICT:SHIP";
        }};

        LET $wp_upd = UPDATE $waypoint_id SET
            chart = $chart_doc,
            traits = traits[WHERE symbol != 'UNCHARTED'],
            version += 1
        WHERE {wp_where_sql}
        RETURN AFTER;
        IF array::len($wp_upd) == 0 {{
            LET $wp_existing = SELECT chart FROM $waypoint_id LIMIT 1;
            IF array::len($wp_existing) == 0 {{
                THROW "CONFLICT:WAYPOINT_NOT_FOUND";
            }};
            IF $wp_existing[0].chart != NONE {{
                THROW "CONFLICT:WAYPOINT_CHARTED";
            }};
            THROW "CONFLICT:WAYPOINT";
        }};

        LET $sys_id = type::record('system', $wp_upd[0].system_symbol);
        UPDATE $sys_id SET has_charted_waypoint = true
        WHERE symbol = $wp_upd[0].system_symbol;

        LET $agent_upd = UPDATE $agent_id SET
            credits += $reward,
            chart_count += 1,
            version += 1
        {agent_where_sql}
        RETURN AFTER;
        IF array::len($agent_upd) == 0 {{
            THROW "CONFLICT:AGENT";
        }};

        CREATE $ledger_id CONTENT $ledger_doc;

        {{
            waypoint: $wp_upd[0],
            agent: $agent_upd[0]
        }};
        COMMIT TRANSACTION;
        """

        try:
            outputs = await self._execute_tx_with_mvcc_retry(surql, params)
        except OCCConflictError as exc:
            if exc.reason == "WAYPOINT_CHARTED":
                raise AppError(
                    ErrorCode.WAYPOINT_CHARTED,
                    f"Waypoint {waypoint_symbol!r} has already been charted.",
                    status_code=400,
                    data={"waypointSymbol": waypoint_symbol},
                ) from exc
            if exc.reason == "WAYPOINT_NOT_FOUND":
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Waypoint {waypoint_symbol!r} not found.",
                    status_code=404,
                ) from exc
            raise

        bundle = _extract_tx_bundle(outputs)
        wp_row = bundle["waypoint"]
        agent_row = bundle["agent"]

        tx_model = ChartTransaction(
            waypointSymbol=waypoint_symbol,
            shipSymbol=ship_symbol,
            totalPrice=int(reward),
            timestamp=current_time,
        )
        return ChartExecutionResult(
            chart=chart_model,
            waypoint=UniverseRepository._to_waypoint(wp_row),
            waypoint_version=int(wp_row.get("version", 1)),
            transaction=tx_model,
            agent=AgentRepository._to_agent(agent_row),
            agent_version=int(agent_row.get("version", 1)),
        )

    # ------------------------------------------------------------------
    # Model Mappers
    # ------------------------------------------------------------------

    @staticmethod
    def row_to_record(row: dict[str, Any]) -> SurveyRecord:
        """Convert a `survey` DB document into a `SurveyRecord`."""
        signature = str(row["signature"])
        waypoint_symbol = str(row["waypoint_symbol"])
        raw_deposits = row.get("deposits", [])
        deposits: list[SurveyDeposit] = [
            SurveyDeposit.model_validate(d)
            if isinstance(d, dict)
            else SurveyDeposit(symbol=TradeSymbol(str(d)))
            for d in raw_deposits
        ]
        expiration = _parse_utc_datetime(row["expiration"])
        size = SurveySize(str(row["size"]))
        uses_remaining = int(row.get("uses_remaining", 0))
        max_extractions = int(row.get("max_extractions", max(1, uses_remaining)))
        version = int(row.get("version", 1))

        return SurveyRecord(
            survey=Survey(
                signature=signature,
                symbol=waypoint_symbol,
                deposits=deposits,
                expiration=expiration,
                size=size,
            ),
            waypoint_symbol=waypoint_symbol,
            max_extractions=max_extractions,
            uses_remaining=uses_remaining,
            version=version,
        )
