"""Fleet scan service: scan systems, waypoints, and ships with OCC cooldown persistence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import math
from typing import Any

from surrealdb import AsyncSurreal

from forktraders.db.client import record_id
from forktraders.db.repositories.base import all_rows, execute_transaction, run_occ_transaction
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ExplorationSimulator, ScanProfile, ScanScope
from forktraders.schemas.enums import ShipNavStatus
from forktraders.schemas.fleet import (
    Cooldown,
    ScannedShip,
    ScannedShipComponentSymbol,
    ScannedSystem,
    ScannedWaypoint,
    Ship,
)
from forktraders.services.reconciliation import active_cooldown_or_none, reconcile_ship_arrival

SENSOR_ARRAY_PREFIX = "MOUNT_SENSOR_ARRAY_"


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _extract_tx_row(outputs: list[Any]) -> dict[str, Any]:
    """Extract the final returned record dict from `execute_transaction` outputs."""
    for item in reversed(outputs):
        if isinstance(item, list) and item and isinstance(item[0], dict):
            return item[0]
        if isinstance(item, dict):
            return item
    raise RuntimeError("Transaction completed without returning updated ship row")


def _has_sensor_array(ship: Ship) -> bool:
    return any(mount.symbol.value.startswith(SENSOR_ARRAY_PREFIX) for mount in ship.mounts)


def _build_cooldown(ship_symbol: str, cooldown_seconds: int, now: datetime) -> Cooldown:
    total_seconds = max(0, int(cooldown_seconds))
    if total_seconds == 0:
        return Cooldown(
            shipSymbol=ship_symbol,
            totalSeconds=0,
            remainingSeconds=0,
            expiration=None,
        )
    expiration = now + timedelta(seconds=total_seconds)
    return Cooldown(
        shipSymbol=ship_symbol,
        totalSeconds=total_seconds,
        remainingSeconds=total_seconds,
        expiration=expiration,
    )


def _effective_scanned_target(
    target: Ship,
    waypoints_by_symbol: dict[str, tuple[int, int]],
    now: datetime,
) -> tuple[Ship, float, float]:
    """Resolve effective nav state (with lazy arrival) and `(x, y)` coordinates for a candidate ship."""
    nav = target.nav
    route = nav.route

    if nav.status == ShipNavStatus.IN_TRANSIT:
        arrival_utc = _ensure_utc(route.arrival)
        if arrival_utc <= now:
            arrived_nav = nav.model_copy(
                update={
                    "status": ShipNavStatus.IN_ORBIT,
                    "systemSymbol": route.destination.systemSymbol,
                    "waypointSymbol": route.destination.symbol,
                }
            )
            effective_ship = target.model_copy(update={"nav": arrived_nav})
            coords = waypoints_by_symbol.get(
                route.destination.symbol,
                (route.destination.x, route.destination.y),
            )
            return effective_ship, float(coords[0]), float(coords[1])

        departure_utc = _ensure_utc(route.departureTime)
        total_duration = (arrival_utc - departure_utc).total_seconds()
        if total_duration <= 0.0:
            progress = 1.0
        else:
            elapsed = (now - departure_utc).total_seconds()
            progress = max(0.0, min(1.0, elapsed / total_duration))

        x = route.origin.x + (route.destination.x - route.origin.x) * progress
        y = route.origin.y + (route.destination.y - route.origin.y) * progress
        return target, x, y

    coords = waypoints_by_symbol.get(
        nav.waypointSymbol,
        (route.destination.x, route.destination.y),
    )
    return target, float(coords[0]), float(coords[1])


def _project_scanned_ship(target: Ship) -> ScannedShip:
    return ScannedShip(
        symbol=target.symbol,
        registration=target.registration,
        nav=target.nav,
        frame=ScannedShipComponentSymbol(symbol=target.frame.symbol.value),
        reactor=ScannedShipComponentSymbol(symbol=target.reactor.symbol.value),
        engine=ScannedShipComponentSymbol(symbol=target.engine.symbol.value),
        mounts=[
            ScannedShipComponentSymbol(symbol=mount.symbol.value)
            for mount in target.mounts
        ],
    )


class FleetScanService:
    """Application service for `/v2/my/ships/{shipSymbol}/scan/{systems,waypoints,ships}`."""

    def __init__(
        self,
        db: AsyncSurreal,
        exploration: ExplorationSimulator,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._ship_repo = ShipRepository(db)
        self._universe_repo = UniverseRepository(db)
        self._exploration = exploration
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self, now: datetime | None) -> datetime:
        return _ensure_utc(now if now is not None else self._clock())

    async def _prepare_scanner(
        self,
        agent_symbol: str,
        ship_symbol: str,
        scope: ScanScope,
        now: datetime,
    ) -> tuple[ShipRecord, ScanProfile]:
        normalized_agent = agent_symbol.strip().upper()
        normalized_ship = ship_symbol.strip().upper()

        record = await self._ship_repo.get_agent_ship_record(
            normalized_agent,
            normalized_ship,
            now=now,
        )
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {normalized_ship!r} not found.",
                status_code=404,
            )

        record = await reconcile_ship_arrival(self._ship_repo, record, now=now)
        ship = record.ship

        if ship.nav.status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                f"Ship {ship.symbol} is in transit and cannot perform scans.",
                status_code=400,
            )

        active_cd = active_cooldown_or_none(ship.cooldown, now=now)
        if active_cd is not None:
            raise AppError(
                ErrorCode.COOLDOWN_CONFLICT,
                f"Ship {ship.symbol} reactor is on cooldown for {active_cd.remainingSeconds} seconds.",
                status_code=409,
                data={"cooldown": active_cd.model_dump(mode="json", exclude_none=True)},
            )

        if not _has_sensor_array(ship):
            raise AppError(
                ErrorCode.SHIP_MISSING_MOUNT,
                f"Ship {ship.symbol} requires a MOUNT_SENSOR_ARRAY_* mount to scan.",
                status_code=400,
            )

        profile = await self._exploration.get_scan_profile(ship, scope, now)
        return record, profile

    async def _persist_cooldown_occ(
        self,
        record: ShipRecord,
        cooldown_seconds: int,
        now: datetime,
    ) -> Cooldown:
        ship_symbol = record.ship.symbol
        new_cooldown = _build_cooldown(ship_symbol, cooldown_seconds, now)
        now_iso = now.isoformat()
        cooldown_doc = {
            "shipSymbol": ship_symbol,
            "totalSeconds": new_cooldown.totalSeconds,
            "expiration": (
                _ensure_utc(new_cooldown.expiration).isoformat()
                if new_cooldown.expiration is not None
                else None
            ),
        }

        surql = """
        BEGIN TRANSACTION;
        LET $updated = UPDATE $ship_id SET
            cooldown = $cooldown,
            version += 1
        WHERE version = $expected_version
          AND nav.status != 'IN_TRANSIT'
          AND (
              cooldown.expiration IS NONE
              OR cooldown.expiration IS NULL
              OR <datetime>cooldown.expiration <= <datetime>$now_iso
          )
        RETURN AFTER;
        IF array::len($updated) == 0 {
            THROW "CONFLICT:SHIP";
        };
        SELECT * FROM $ship_id LIMIT 1;
        COMMIT TRANSACTION;
        """
        outputs = await execute_transaction(
            self._db,
            surql,
            {
                "ship_id": record_id("ship", ship_symbol),
                "cooldown": cooldown_doc,
                "expected_version": record.version,
                "now_iso": now_iso,
            },
        )
        updated_record = ShipRepository.row_to_record(_extract_tx_row(outputs), now=now)
        return updated_record.ship.cooldown

    # ------------------------------------------------------------------
    # Scan Systems
    # ------------------------------------------------------------------

    async def scan_systems(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Cooldown, list[ScannedSystem]]:
        """Scan nearby systems within the ship's sensor profile using a bounding-box DB query."""
        current_time = self._now(now)

        async def _op() -> tuple[Cooldown, list[ScannedSystem]]:
            record, profile = await self._prepare_scanner(
                agent_symbol,
                ship_symbol,
                ScanScope.SYSTEM,
                current_time,
            )
            ship = record.ship

            origin_system = await self._universe_repo.get_system(ship.nav.systemSymbol)
            if origin_system is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"System {ship.nav.systemSymbol!r} not found.",
                    status_code=404,
                )

            max_distance = max(0, int(profile.max_distance))
            res = await self._db.query(
                """
                SELECT * FROM system
                WHERE x >= $min_x AND x <= $max_x
                  AND y >= $min_y AND y <= $max_y
                ORDER BY symbol ASC;
                """,
                {
                    "min_x": origin_system.x - max_distance,
                    "max_x": origin_system.x + max_distance,
                    "min_y": origin_system.y - max_distance,
                    "max_y": origin_system.y + max_distance,
                },
            )

            candidates: list[tuple[float, ScannedSystem]] = []
            for row in all_rows(res, 0):
                x = int(row["x"])
                y = int(row["y"])
                dist = math.hypot(x - origin_system.x, y - origin_system.y)
                if dist > max_distance:
                    continue
                candidates.append(
                    (
                        dist,
                        ScannedSystem(
                            symbol=str(row["symbol"]),
                            sectorSymbol=str(row["sector_symbol"]),
                            type=row["type"],
                            x=x,
                            y=y,
                            distance=round(dist),
                        ),
                    )
                )

            candidates.sort(key=lambda item: (item[0], item[1].symbol))
            scanned = [item[1] for item in candidates]

            cooldown = await self._persist_cooldown_occ(
                record,
                profile.cooldown_seconds,
                current_time,
            )
            return cooldown, scanned

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Scan Waypoints
    # ------------------------------------------------------------------

    async def scan_waypoints(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Cooldown, list[ScannedWaypoint]]:
        """Scan waypoints in the current system (exposing real traits on UNCHARTED waypoints)."""
        current_time = self._now(now)

        async def _op() -> tuple[Cooldown, list[ScannedWaypoint]]:
            record, profile = await self._prepare_scanner(
                agent_symbol,
                ship_symbol,
                ScanScope.WAYPOINT,
                current_time,
            )
            ship = record.ship

            origin_wp = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
            if origin_wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Waypoint {ship.nav.waypointSymbol!r} not found.",
                    status_code=404,
                )

            max_distance = max(0, int(profile.max_distance))
            res = await self._db.query(
                """
                SELECT * FROM waypoint
                WHERE system_symbol = $system_symbol
                  AND x >= $min_x AND x <= $max_x
                  AND y >= $min_y AND y <= $max_y
                ORDER BY symbol ASC;
                """,
                {
                    "system_symbol": ship.nav.systemSymbol,
                    "min_x": origin_wp.x - max_distance,
                    "max_x": origin_wp.x + max_distance,
                    "min_y": origin_wp.y - max_distance,
                    "max_y": origin_wp.y + max_distance,
                },
            )

            candidates: list[tuple[float, ScannedWaypoint]] = []
            for row in all_rows(res, 0):
                wp = UniverseRepository._to_waypoint(row)
                dist = math.hypot(wp.x - origin_wp.x, wp.y - origin_wp.y)
                if dist > max_distance:
                    continue
                candidates.append(
                    (
                        dist,
                        ScannedWaypoint(
                            symbol=wp.symbol,
                            type=wp.type,
                            systemSymbol=wp.systemSymbol,
                            x=wp.x,
                            y=wp.y,
                            orbitals=wp.orbitals,
                            faction=wp.faction,
                            traits=wp.traits,
                            chart=wp.chart,
                        ),
                    )
                )

            candidates.sort(key=lambda item: (item[0], item[1].symbol))
            scanned = [item[1] for item in candidates]

            cooldown = await self._persist_cooldown_occ(
                record,
                profile.cooldown_seconds,
                current_time,
            )
            return cooldown, scanned

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Scan Ships
    # ------------------------------------------------------------------

    async def scan_ships(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Cooldown, list[ScannedShip]]:
        """Scan ships in the current system with lazy arrival visibility and stealth detection."""
        current_time = self._now(now)

        async def _op() -> tuple[Cooldown, list[ScannedShip]]:
            record, profile = await self._prepare_scanner(
                agent_symbol,
                ship_symbol,
                ScanScope.SHIP,
                current_time,
            )
            ship = record.ship

            origin_wp = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
            if origin_wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Waypoint {ship.nav.waypointSymbol!r} not found.",
                    status_code=404,
                )

            system_waypoints = await self._universe_repo.list_system_waypoints_raw(
                ship.nav.systemSymbol
            )
            waypoints_by_symbol = {wp.symbol: (wp.x, wp.y) for wp in system_waypoints}

            max_distance = max(0, int(profile.max_distance))
            now_iso = current_time.isoformat()

            res = await self._db.query(
                """
                SELECT * FROM ship
                WHERE symbol != $scanner_symbol
                  AND (
                      (nav.systemSymbol = $system_symbol AND nav.status != 'IN_TRANSIT')
                      OR (
                          nav.status = 'IN_TRANSIT'
                          AND nav.route.destination.systemSymbol = $system_symbol
                          AND <datetime>nav.route.arrival <= <datetime>$now_iso
                      )
                      OR (
                          nav.status = 'IN_TRANSIT'
                          AND nav.route.origin.systemSymbol = $system_symbol
                          AND nav.route.destination.systemSymbol = $system_symbol
                          AND <datetime>nav.route.arrival > <datetime>$now_iso
                      )
                  )
                ORDER BY symbol ASC;
                """,
                {
                    "scanner_symbol": ship.symbol,
                    "system_symbol": ship.nav.systemSymbol,
                    "now_iso": now_iso,
                },
            )

            candidates: list[tuple[float, ScannedShip]] = []
            for row in all_rows(res, 0):
                raw_target = ShipRepository.row_to_ship(row, now=current_time)
                effective_target, target_x, target_y = _effective_scanned_target(
                    raw_target,
                    waypoints_by_symbol,
                    current_time,
                )
                dist = math.hypot(target_x - origin_wp.x, target_y - origin_wp.y)
                if dist > max_distance:
                    continue

                detected = await self._exploration.is_ship_detected(
                    ship,
                    effective_target,
                    dist,
                    current_time,
                )
                if not detected:
                    continue

                candidates.append((dist, _project_scanned_ship(effective_target)))

            candidates.sort(key=lambda item: (item[0], item[1].symbol))
            scanned = [item[1] for item in candidates]

            cooldown = await self._persist_cooldown_occ(
                record,
                profile.cooldown_seconds,
                current_time,
            )
            return cooldown, scanned

        return await run_occ_transaction(_op)
