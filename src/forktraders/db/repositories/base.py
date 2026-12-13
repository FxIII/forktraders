"""Base SurrealDB repository helpers, single-roundtrip transactions, and OCC retry."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import random
from typing import Any, TypeVar

from surrealdb import AsyncSurreal, RecordID

from forktraders.db.client import record_id
from forktraders.domain.errors import AppError, ErrorCode

T = TypeVar("T")


class OCCConflictError(Exception):
    """Raised when a SurrealQL optimistic concurrency or state guard fails."""

    def __init__(self, reason: str = "CONFLICT") -> None:
        super().__init__(reason)
        self.reason = reason


def extract_id(value: Any) -> str:
    """Extract the plain string identifier from a SurrealDB RecordID or string."""
    if isinstance(value, RecordID):
        return str(value.id)
    if isinstance(value, str):
        if ":" in value:
            _, raw = value.split(":", 1)
            return raw.strip("⟨⟩`")
        return value
    return str(value)


def first_row(query_result: Any, stmt_idx: int = 0) -> dict[str, Any] | None:
    """Return the first dict row of statement `stmt_idx` from `db.query(...)`."""
    rows = all_rows(query_result, stmt_idx)
    return rows[0] if rows else None


def all_rows(query_result: Any, stmt_idx: int = 0) -> list[dict[str, Any]]:
    """Return all dict rows of statement `stmt_idx` from `db.query(...)`."""
    if not isinstance(query_result, list) or len(query_result) <= stmt_idx:
        return []
    stmt = query_result[stmt_idx]
    if isinstance(stmt, list):
        return [r for r in stmt if isinstance(r, dict)]
    if isinstance(stmt, dict) and stmt_idx == 0:
        return [stmt]
    return []


def scalar_list(query_result: Any, stmt_idx: int = 0) -> list[Any]:
    """Return scalar list results (e.g. from `SELECT VALUE ...`) at `stmt_idx`."""
    if not isinstance(query_result, list) or len(query_result) <= stmt_idx:
        return []
    stmt = query_result[stmt_idx]
    if isinstance(stmt, list):
        return stmt
    return []


def count_value(query_result: Any, stmt_idx: int = 0) -> int:
    """Extract integer `total` from `SELECT count() AS total FROM ... GROUP ALL`."""
    row = first_row(query_result, stmt_idx)
    if row is None:
        return 0
    return int(row.get("total", 0))


async def execute_transaction(
    db: AsyncSurreal,
    surql: str,
    params: dict[str, Any] | None = None,
) -> list[Any]:
    """Execute a single-roundtrip SurrealQL transaction and surface THROW conflicts."""
    stripped = surql.strip()
    upper = stripped.upper()
    if not upper.startswith("BEGIN"):
        script = f"BEGIN TRANSACTION;\n{stripped}\nCOMMIT TRANSACTION;"
    else:
        script = stripped

    raw = await db.query_raw(script, params or {})
    stmt_results: list[dict[str, Any]] = raw.get("result", [])
    outputs: list[Any] = []
    errors: list[str] = []

    for stmt in stmt_results:
        if stmt.get("status") == "ERR":
            errors.append(str(stmt.get("result", "Transaction failed")))
        else:
            outputs.append(stmt.get("result"))

    if errors:
        for detail in errors:
            if "CONFLICT:" in detail:
                reason = detail.split("CONFLICT:", 1)[1].strip()
                raise OCCConflictError(reason)
        for detail in errors:
            lower = detail.lower()
            if (
                "conflict" in lower
                or "already exists" in lower
                or "idx_agent_symbol" in lower
                or "database index" in lower
            ):
                if "idx_agent_symbol" in lower or "agent:" in lower:
                    raise OCCConflictError("AGENT_SYMBOL_CONFLICT")
                raise OCCConflictError(detail)
        specific = [
            e
            for e in errors
            if "not executed due to a failed transaction" not in e
            and "transaction was aborted due to a prior error" not in e
        ]
        raise RuntimeError(specific[0] if specific else errors[0])

    return outputs


async def run_occ_transaction(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 3,
    base_delay: float = 0.005,
) -> T:
    """Retry `operation` on transient `OCCConflictError` up to `max_retries` times."""
    last_exc: OCCConflictError | None = None
    for attempt in range(max_retries + 1):
        try:
            return await operation()
        except OCCConflictError as exc:
            last_exc = exc
            if attempt >= max_retries:
                break
            jitter = random.uniform(0.5, 1.5)
            await asyncio.sleep(base_delay * (2**attempt) * jitter)

    reason = last_exc.reason if last_exc is not None else "CONFLICT"
    raise AppError(
        ErrorCode.CONCURRENCY_CONFLICT,
        f"Concurrent modification conflict ({reason}); please retry.",
        status_code=409,
        data={"reason": reason},
    )


class BaseRepository:
    """Base class for SurrealDB repositories."""

    def __init__(self, db: AsyncSurreal) -> None:
        self._db = db

    @staticmethod
    def rid(table: str, symbol: str) -> RecordID:
        """Build a parameterized `RecordID(table, symbol)`."""
        return record_id(table, symbol)

    async def query(
        self,
        surql: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Execute a parameterized read/write SurrealQL query."""
        return await self._db.query(surql, params or {})

    async def execute_tx(
        self,
        surql: str,
        params: dict[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a single-roundtrip SurrealQL `BEGIN ... COMMIT` transaction."""
        return await execute_transaction(self._db, surql, params)
