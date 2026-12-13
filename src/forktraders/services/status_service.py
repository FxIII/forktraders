"""Global server status, error code catalog, and universe reset orchestration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from surrealdb import AsyncSurreal

from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.repositories.server_repo import ServerRepository
from forktraders.domain.errors import ErrorCode
from forktraders.domain.simulation import UniverseGenerator


async def perform_universe_reset(
    db: AsyncSurreal,
    universe_generator: UniverseGenerator,
    *,
    reset_id: str | None = None,
    now: datetime | None = None,
    reset_frequency: str = "biweekly",
) -> dict[str, Any]:
    """Generate a new universe via `UniverseGenerator` and bootstrap SurrealDB atomically."""
    ts = now or datetime.now(UTC)
    resolved_reset_id = reset_id or f"reset-{uuid4().hex[:12]}"
    reset_date = ts.date().isoformat()
    next_reset = (ts + timedelta(days=14)).isoformat()

    generated = await universe_generator.generate(resolved_reset_id, ts)
    return await bootstrap_universe(
        db,
        generated,
        reset_id=resolved_reset_id,
        reset_date=reset_date,
        next_reset=next_reset,
        reset_frequency=reset_frequency,
        now=ts,
    )


class StatusService:
    """Handles `GET /v2/`, `GET /v2/error-codes`, and universe reset orchestration."""

    def __init__(
        self,
        db: AsyncSurreal,
        universe_generator: UniverseGenerator | None = None,
    ) -> None:
        self._db = db
        self._server_repo = ServerRepository(db)
        self._universe_generator = universe_generator

    async def get_status(self) -> dict[str, Any]:
        """Return the top-level SpaceTraders server status payload (without `{data}` wrapper)."""
        now = datetime.now(UTC)
        snapshot = await self._server_repo.get_status_snapshot()
        state = snapshot["state"]

        return {
            "status": state.get(
                "status", "SpaceTraders is currently online and available to play"
            ),
            "version": state.get("version", "v2.3.0"),
            "resetDate": state.get("reset_date", now.date().isoformat()),
            "description": state.get(
                "description",
                "ForkTraders SpaceTraders API v2.3.0 compatible server",
            ),
            "stats": snapshot["stats"],
            "health": {
                "lastMarketUpdate": state.get("last_market_update", now.isoformat()),
            },
            "leaderboards": snapshot["leaderboards"],
            "serverResets": {
                "next": state.get("next_reset", (now + timedelta(days=14)).isoformat()),
                "frequency": state.get("reset_frequency", "biweekly"),
            },
            "announcements": state.get("announcements", []),
            "links": state.get("links", []),
        }

    @staticmethod
    def get_error_codes() -> dict[str, Any]:
        """Return the canonical error code catalog (without `{data}` wrapper)."""
        return {
            "errorCodes": [
                {"code": int(member), "name": name}
                for name, member in ErrorCode.__members__.items()
            ]
        }

    async def reset_universe(
        self,
        *,
        reset_id: str | None = None,
        now: datetime | None = None,
        reset_frequency: str = "biweekly",
    ) -> dict[str, Any]:
        if self._universe_generator is None:
            raise RuntimeError("StatusService requires a UniverseGenerator to reset the universe")
        return await perform_universe_reset(
            self._db,
            self._universe_generator,
            reset_id=reset_id,
            now=now,
            reset_frequency=reset_frequency,
        )
