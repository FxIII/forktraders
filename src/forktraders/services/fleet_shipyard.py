"""Fleet shipyard service: purchase ship, repair, scrap, and module/mount modifications."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from surrealdb import AsyncSurreal

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import run_occ_transaction
from forktraders.db.repositories.market_repo import MarketRepository
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.db.repositories.shipyard_repo import (
    PurchaseShipResult,
    RepairShipResult,
    ScrapShipResult,
    ShipModuleModificationResult,
    ShipMountModificationResult,
    ShipyardRecord,
    ShipyardRepository,
)
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ShipyardSimulator
from forktraders.schemas.enums import (
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavStatus,
    ShipType,
    WaypointTraitSymbol,
)
from forktraders.schemas.fleet import ShipModule, ShipMount
from forktraders.schemas.transactions import RepairTransaction, ScrapTransaction
from forktraders.schemas.world import Market, Waypoint
from forktraders.services.reconciliation import reconcile_ship_arrival
from forktraders.services.shipyard_service import ShipyardService


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_ship_type(ship_type: ShipType | str) -> ShipType:
    if isinstance(ship_type, ShipType):
        return ship_type
    raw = str(ship_type).strip().upper()
    try:
        return ShipType(raw)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid ship type {ship_type!r}.",
            status_code=400,
            data={"shipType": str(ship_type)},
        ) from exc


class FleetShipyardService:
    """Application service for ship purchases, repairs, scrapping, and module/mount modifications."""

    def __init__(
        self,
        db: AsyncSurreal,
        shipyard: ShipyardSimulator,
        *,
        evolution_interval_seconds: float = 600.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._ship_repo = ShipRepository(db)
        self._agent_repo = AgentRepository(db)
        self._universe_repo = UniverseRepository(db)
        self._market_repo = MarketRepository(db)
        self._shipyard_repo = ShipyardRepository(db)
        self._shipyard = shipyard
        self._clock = clock or (lambda: datetime.now(UTC))
        self._shipyard_service = ShipyardService(
            db,
            shipyard,
            evolution_interval_seconds=evolution_interval_seconds,
            clock=self._clock,
        )

    def _now(self, now: datetime | None) -> datetime:
        return _ensure_utc(now if now is not None else self._clock())

    async def _get_reconciled_ship_record(
        self,
        agent_symbol: str,
        ship_symbol: str,
        now: datetime,
    ) -> ShipRecord:
        normalized_ship = ship_symbol.strip().upper()
        record = await self._ship_repo.get_agent_ship_record(
            agent_symbol,
            normalized_ship,
            now=now,
        )
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {normalized_ship!r} not found.",
                status_code=404,
            )
        return await reconcile_ship_arrival(self._ship_repo, record, now=now)

    async def _load_docked_ship_at_shipyard(
        self,
        agent_symbol: str,
        ship_symbol: str,
        now: datetime,
        *,
        include_local_market: bool = False,
    ) -> tuple[ShipRecord, Waypoint, ShipyardRecord, Market | None]:
        ship_rec = await self._get_reconciled_ship_record(agent_symbol, ship_symbol, now)
        ship = ship_rec.ship
        if ship.nav.status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                f"Ship {ship.symbol} is in transit and cannot use shipyard services.",
                status_code=400,
            )
        if ship.nav.status != ShipNavStatus.DOCKED:
            raise AppError(
                ErrorCode.SHIP_NOT_DOCKED,
                f"Ship {ship.symbol} must be docked at a shipyard.",
                status_code=400,
            )

        wp = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
        if wp is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {ship.nav.waypointSymbol!r} not found.",
                status_code=404,
            )
        if not any(t.symbol == WaypointTraitSymbol.SHIPYARD for t in wp.traits):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Waypoint {wp.symbol!r} does not have a SHIPYARD.",
                status_code=400,
            )

        sy_rec = await self._shipyard_repo.get_shipyard_record(
            wp.symbol,
            include_transactions=False,
            now=now,
        )
        if sy_rec is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Shipyard at waypoint {wp.symbol!r} not found.",
                status_code=404,
            )

        local_market: Market | None = None
        if include_local_market:
            local_market = await self._market_repo.get_market(
                wp.symbol,
                include_details=True,
                transaction_limit=0,
                now=now,
            )

        return ship_rec, wp, sy_rec, local_market

    # ------------------------------------------------------------------
    # Ship Purchase (`POST /v2/my/ships`)
    # ------------------------------------------------------------------

    async def purchase_ship(
        self,
        agent_symbol: str,
        ship_type: ShipType | str,
        waypoint_symbol: str,
        *,
        now: datetime | None = None,
    ) -> PurchaseShipResult:
        """Purchase a ship of `ship_type` at `waypoint_symbol` with OCC retry."""
        current_time = self._now(now)
        resolved_type = _parse_ship_type(ship_type)
        wp_sym = waypoint_symbol.strip().upper()

        async def _op() -> PurchaseShipResult:
            wp = await self._universe_repo.get_waypoint_raw(wp_sym)
            if wp is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Waypoint {wp_sym!r} not found.",
                    status_code=404,
                )
            if not any(t.symbol == WaypointTraitSymbol.SHIPYARD for t in wp.traits):
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Waypoint {wp_sym!r} does not have a SHIPYARD.",
                    status_code=400,
                )

            present = await self._shipyard_repo.has_agent_ship_present(
                agent_symbol,
                wp_sym,
                now=current_time,
            )
            if not present:
                raise AppError(
                    ErrorCode.WAYPOINT_NO_ACCESS,
                    f"Agent {agent_symbol!r} must have a ship at shipyard {wp_sym!r} to purchase a ship.",
                    status_code=400,
                    data={"waypointSymbol": wp_sym},
                )

            sy_rec = await self._shipyard_repo.get_shipyard_record(
                wp_sym,
                include_transactions=False,
                now=current_time,
            )
            if sy_rec is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    f"Shipyard at waypoint {wp_sym!r} not found.",
                    status_code=404,
                )
            sy_rec = await self._shipyard_service.ensure_shipyard_evolved(
                wp,
                sy_rec,
                now=current_time,
            )

            ships_list = list(sy_rec.shipyard.ships or [])
            listing = next((s for s in ships_list if s.type == resolved_type), None)
            if listing is None:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Shipyard {wp_sym!r} does not sell {resolved_type.value}.",
                    status_code=400,
                    data={"waypointSymbol": wp_sym, "shipType": resolved_type.value},
                )

            quote = await self._shipyard.quote_ship_purchase(wp, listing, current_time)

            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            available_credits = int(agent_row.get("credits", 0))
            if available_credits < quote.purchase_price:
                raise AppError(
                    ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                    f"Insufficient credits to purchase {resolved_type.value} "
                    f"(requires {quote.purchase_price}, available {available_credits}).",
                    status_code=400,
                    data={
                        "required": quote.purchase_price,
                        "available": available_credits,
                    },
                )

            updated_listing = listing.model_copy(
                update={
                    "supply": quote.updated_supply,
                    "activity": quote.updated_activity,
                }
            )
            new_ships = [
                updated_listing if s.type == resolved_type else s for s in ships_list
            ]

            return await self._shipyard_repo.execute_purchase_ship_occ(
                waypoint_symbol=wp_sym,
                agent_symbol=agent_symbol,
                expected_agent_version=int(agent_row.get("version", 1)),
                expected_shipyard_version=sy_rec.version,
                ship_type=resolved_type,
                purchase_price=quote.purchase_price,
                new_shipyard_ships=new_ships,
                ship_listing=listing,
                waypoint=wp,
                faction_symbol=str(agent_row["starting_faction"]),
                require_ship_present=True,
                now=current_time,
            )

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Repair & Scrap
    # ------------------------------------------------------------------

    async def get_repair_quote(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> RepairTransaction:
        """Return a repair cost quote for a ship docked at a shipyard."""
        current_time = self._now(now)
        ship_rec, wp, sy_rec, local_market = await self._load_docked_ship_at_shipyard(
            agent_symbol,
            ship_symbol,
            current_time,
            include_local_market=True,
        )
        quote = await self._shipyard.quote_repair(
            ship_rec.ship,
            wp,
            sy_rec.shipyard,
            local_market,
            current_time,
        )
        return RepairTransaction(
            waypointSymbol=wp.symbol,
            shipSymbol=ship_rec.ship.symbol,
            totalPrice=quote.total_price,
            timestamp=current_time,
        )

    async def repair_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> RepairShipResult:
        """Atomically repair a ship docked at a shipyard with OCC retry."""
        current_time = self._now(now)

        async def _op() -> RepairShipResult:
            ship_rec, wp, sy_rec, local_market = await self._load_docked_ship_at_shipyard(
                agent_symbol,
                ship_symbol,
                current_time,
                include_local_market=True,
            )
            quote = await self._shipyard.quote_repair(
                ship_rec.ship,
                wp,
                sy_rec.shipyard,
                local_market,
                current_time,
            )
            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            available_credits = int(agent_row.get("credits", 0))
            if available_credits < quote.total_price:
                raise AppError(
                    ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                    f"Insufficient credits to repair ship {ship_rec.ship.symbol} "
                    f"(requires {quote.total_price}, available {available_credits}).",
                    status_code=400,
                    data={
                        "required": quote.total_price,
                        "available": available_credits,
                    },
                )
            return await self._shipyard_repo.execute_repair_occ(
                ship_symbol=ship_rec.ship.symbol,
                agent_symbol=agent_symbol,
                waypoint_symbol=wp.symbol,
                expected_ship_version=ship_rec.version,
                expected_agent_version=int(agent_row.get("version", 1)),
                quote=quote,
                now=current_time,
            )

        return await run_occ_transaction(_op)

    async def get_scrap_quote(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ScrapTransaction:
        """Return a scrap payout quote for a ship docked at a shipyard."""
        current_time = self._now(now)
        ship_rec, wp, sy_rec, local_market = await self._load_docked_ship_at_shipyard(
            agent_symbol,
            ship_symbol,
            current_time,
            include_local_market=True,
        )
        quote = await self._shipyard.quote_scrap(
            ship_rec.ship,
            wp,
            sy_rec.shipyard,
            local_market,
            current_time,
        )
        return ScrapTransaction(
            waypointSymbol=wp.symbol,
            shipSymbol=ship_rec.ship.symbol,
            totalPrice=quote.total_price,
            timestamp=current_time,
        )

    async def scrap_ship(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ScrapShipResult:
        """Atomically scrap a ship docked at a shipyard with OCC retry."""
        current_time = self._now(now)

        async def _op() -> ScrapShipResult:
            ship_rec, wp, sy_rec, local_market = await self._load_docked_ship_at_shipyard(
                agent_symbol,
                ship_symbol,
                current_time,
                include_local_market=True,
            )
            quote = await self._shipyard.quote_scrap(
                ship_rec.ship,
                wp,
                sy_rec.shipyard,
                local_market,
                current_time,
            )
            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            return await self._shipyard_repo.execute_scrap_occ(
                ship_symbol=ship_rec.ship.symbol,
                agent_symbol=agent_symbol,
                waypoint_symbol=wp.symbol,
                expected_ship_version=ship_rec.version,
                expected_agent_version=int(agent_row.get("version", 1)),
                quote=quote,
                now=current_time,
            )

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Modules & Mounts
    # ------------------------------------------------------------------

    async def get_modules(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> list[ShipModule]:
        """Return installed modules for a ship after lazy arrival reconciliation."""
        current_time = self._now(now)
        ship_rec = await self._get_reconciled_ship_record(agent_symbol, ship_symbol, current_time)
        return list(ship_rec.ship.modules)

    async def install_module(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: ShipModuleSymbol | str,
        *,
        now: datetime | None = None,
    ) -> ShipModuleModificationResult:
        """Atomically install a module from cargo onto a ship docked at a shipyard."""
        current_time = self._now(now)

        async def _op() -> ShipModuleModificationResult:
            ship_rec, wp, _sy_rec, _ = await self._load_docked_ship_at_shipyard(
                agent_symbol,
                ship_symbol,
                current_time,
                include_local_market=False,
            )
            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            return await self._shipyard_repo.execute_module_install_occ(
                ship_symbol=ship_rec.ship.symbol,
                agent_symbol=agent_symbol,
                waypoint_symbol=wp.symbol,
                module_symbol=symbol,
                expected_ship_version=ship_rec.version,
                expected_agent_version=int(agent_row.get("version", 1)),
                now=current_time,
            )

        return await run_occ_transaction(_op)

    async def remove_module(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: ShipModuleSymbol | str,
        *,
        now: datetime | None = None,
    ) -> ShipModuleModificationResult:
        """Atomically remove an installed module into cargo at a shipyard."""
        current_time = self._now(now)

        async def _op() -> ShipModuleModificationResult:
            ship_rec, wp, _sy_rec, _ = await self._load_docked_ship_at_shipyard(
                agent_symbol,
                ship_symbol,
                current_time,
                include_local_market=False,
            )
            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            return await self._shipyard_repo.execute_module_remove_occ(
                ship_symbol=ship_rec.ship.symbol,
                agent_symbol=agent_symbol,
                waypoint_symbol=wp.symbol,
                module_symbol=symbol,
                expected_ship_version=ship_rec.version,
                expected_agent_version=int(agent_row.get("version", 1)),
                now=current_time,
            )

        return await run_occ_transaction(_op)

    async def get_mounts(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> list[ShipMount]:
        """Return installed mounts for a ship after lazy arrival reconciliation."""
        current_time = self._now(now)
        ship_rec = await self._get_reconciled_ship_record(agent_symbol, ship_symbol, current_time)
        return list(ship_rec.ship.mounts)

    async def install_mount(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: ShipMountSymbol | str,
        *,
        now: datetime | None = None,
    ) -> ShipMountModificationResult:
        """Atomically install a mount from cargo onto a ship docked at a shipyard."""
        current_time = self._now(now)

        async def _op() -> ShipMountModificationResult:
            ship_rec, wp, _sy_rec, _ = await self._load_docked_ship_at_shipyard(
                agent_symbol,
                ship_symbol,
                current_time,
                include_local_market=False,
            )
            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            return await self._shipyard_repo.execute_mount_install_occ(
                ship_symbol=ship_rec.ship.symbol,
                agent_symbol=agent_symbol,
                waypoint_symbol=wp.symbol,
                mount_symbol=symbol,
                expected_ship_version=ship_rec.version,
                expected_agent_version=int(agent_row.get("version", 1)),
                now=current_time,
            )

        return await run_occ_transaction(_op)

    async def remove_mount(
        self,
        agent_symbol: str,
        ship_symbol: str,
        symbol: ShipMountSymbol | str,
        *,
        now: datetime | None = None,
    ) -> ShipMountModificationResult:
        """Atomically remove an installed mount into cargo at a shipyard."""
        current_time = self._now(now)

        async def _op() -> ShipMountModificationResult:
            ship_rec, wp, _sy_rec, _ = await self._load_docked_ship_at_shipyard(
                agent_symbol,
                ship_symbol,
                current_time,
                include_local_market=False,
            )
            agent_row = await self._agent_repo.get_agent_row(agent_symbol)
            if agent_row is None:
                raise AppError(
                    ErrorCode.AGENT_NOT_FOUND,
                    f"Agent {agent_symbol!r} not found.",
                    status_code=404,
                )
            return await self._shipyard_repo.execute_mount_remove_occ(
                ship_symbol=ship_rec.ship.symbol,
                agent_symbol=agent_symbol,
                waypoint_symbol=wp.symbol,
                mount_symbol=symbol,
                expected_ship_version=ship_rec.version,
                expected_agent_version=int(agent_row.get("version", 1)),
                now=current_time,
            )

        return await run_occ_transaction(_op)
