"""Lazy reconciliation for ship arrivals and dynamic reactor cooldown computation."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import math

from forktraders.db.repositories.base import OCCConflictError
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.schemas.enums import ShipNavStatus
from forktraders.schemas.fleet import Cooldown


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def compute_cooldown(
    ship_symbol: str,
    total_seconds: int,
    expiration: datetime | str | None,
    now: datetime | None = None,
) -> Cooldown:
    """Compute a `Cooldown` with dynamic `remainingSeconds` from `(totalSeconds, expiration)`."""
    current_time = _ensure_utc(now or datetime.now(UTC))
    normalized_total = max(0, int(total_seconds))
    if expiration is None:
        return Cooldown(
            shipSymbol=ship_symbol,
            totalSeconds=normalized_total,
            remainingSeconds=0,
            expiration=None,
        )

    exp_dt = datetime.fromisoformat(expiration) if isinstance(expiration, str) else expiration
    exp_utc = _ensure_utc(exp_dt)
    remaining = max(0, math.ceil((exp_utc - current_time).total_seconds()))
    return Cooldown(
        shipSymbol=ship_symbol,
        totalSeconds=normalized_total,
        remainingSeconds=remaining,
        expiration=exp_utc,
    )


def refresh_cooldown(cooldown: Cooldown, now: datetime | None = None) -> Cooldown:
    """Recompute `remainingSeconds` on an existing `Cooldown` model at `now`."""
    return compute_cooldown(
        ship_symbol=cooldown.shipSymbol,
        total_seconds=cooldown.totalSeconds,
        expiration=cooldown.expiration,
        now=now,
    )


def active_cooldown_or_none(cooldown: Cooldown, now: datetime | None = None) -> Cooldown | None:
    """Return the active `Cooldown` if `remainingSeconds > 0`, else `None` (for HTTP 204)."""
    refreshed = refresh_cooldown(cooldown, now=now)
    return refreshed if refreshed.remainingSeconds > 0 else None


def _with_refreshed_cooldown(record: ShipRecord, now: datetime) -> ShipRecord:
    refreshed_cd = refresh_cooldown(record.ship.cooldown, now=now)
    if refreshed_cd == record.ship.cooldown:
        return record
    return ShipRecord(
        ship=record.ship.model_copy(update={"cooldown": refreshed_cd}),
        agent_symbol=record.agent_symbol,
        version=record.version,
    )


async def reconcile_ship_arrival(
    ship_repo: ShipRepository,
    ship_record: ShipRecord,
    now: datetime | None = None,
    *,
    max_retries: int = 3,
) -> ShipRecord:
    """Lazily transition an arrived ship `IN_TRANSIT` -> `IN_ORBIT` and record `visited_system`.

    If a concurrent request already reconciled or modified the ship, re-reads and
    converges without surfacing spurious OCC conflicts.
    """
    current_time = _ensure_utc(now or datetime.now(UTC))
    current = ship_record

    for _ in range(max_retries + 1):
        nav = current.ship.nav
        if nav.status != ShipNavStatus.IN_TRANSIT:
            return _with_refreshed_cooldown(current, current_time)

        arrival_utc = _ensure_utc(nav.route.arrival)
        if arrival_utc > current_time:
            return _with_refreshed_cooldown(current, current_time)

        try:
            return await ship_repo.reconcile_arrival_occ(
                current.ship.symbol,
                agent_symbol=current.agent_symbol,
                expected_version=current.version,
                destination_waypoint=nav.route.destination.symbol,
                destination_system=nav.route.destination.systemSymbol,
                now=current_time,
            )
        except OCCConflictError:
            fresh = await ship_repo.get_ship_record(
                current.ship.symbol,
                now=current_time,
            )
            if fresh is None:
                raise
            current = fresh

    return _with_refreshed_cooldown(current, current_time)


async def reconcile_ships_arrival(
    ship_repo: ShipRepository,
    ship_records: Sequence[ShipRecord],
    now: datetime | None = None,
) -> list[ShipRecord]:
    """Lazily reconcile a sequence of ship records (e.g. a page of `GET /v2/my/ships`)."""
    current_time = _ensure_utc(now or datetime.now(UTC))
    reconciled: list[ShipRecord] = []
    for rec in ship_records:
        reconciled.append(await reconcile_ship_arrival(ship_repo, rec, now=current_time))
    return reconciled
