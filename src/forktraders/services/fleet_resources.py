"""Fleet resources service: survey, extract, extract with survey, siphon, and refine."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from surrealdb import AsyncSurreal

from forktraders.db.repositories.base import run_occ_transaction
from forktraders.db.repositories.market_repo import add_cargo_item
from forktraders.db.repositories.ship_repo import ShipRecord, ShipRepository
from forktraders.db.repositories.survey_repo import (
    SurveyPersistenceItem,
    SurveyRepository,
    apply_waypoint_modifier_changes,
)
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ExtractionSimulator, RefineTarget, TradeAmount
from forktraders.schemas.enums import ShipNavStatus, WaypointType
from forktraders.schemas.fleet import (
    Cooldown,
    Extraction,
    ExtractionYield,
    Ship,
    ShipCargo,
    ShipConditionEvent,
    Siphon,
    SiphonYield,
    Survey,
)
from forktraders.schemas.world import Waypoint, WaypointModifier
from forktraders.services.reconciliation import active_cooldown_or_none, reconcile_ship_arrival
from forktraders.services.survey_signer import SurveySigner

SURVEYOR_MOUNT_PREFIX = "MOUNT_SURVEYOR_"
MINING_LASER_MOUNT_PREFIX = "MOUNT_MINING_LASER_"
GAS_SIPHON_MOUNT_PREFIX = "MOUNT_GAS_SIPHON_"
GAS_PROCESSOR_MODULE_PREFIX = "MODULE_GAS_PROCESSOR_"
ORE_REFINERY_MODULE_PREFIX = "MODULE_ORE_REFINERY_"
FUEL_REFINERY_MODULE_PREFIX = "MODULE_FUEL_REFINERY_"
MICRO_REFINERY_MODULE_PREFIX = "MODULE_MICRO_REFINERY_"

EXTRACTABLE_WAYPOINT_TYPES: frozenset[WaypointType] = frozenset(
    {
        WaypointType.ASTEROID,
        WaypointType.ASTEROID_FIELD,
        WaypointType.ENGINEERED_ASTEROID,
        WaypointType.ASTEROID_BASE,
    }
)


@dataclass(frozen=True, slots=True)
class SurveyResult:
    """Result of `create_survey`."""

    cooldown: Cooldown
    surveys: list[Survey]


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """Result of `extract_resources` or `extract_with_survey`."""

    cooldown: Cooldown
    extraction: Extraction
    cargo: ShipCargo
    modifiers: list[WaypointModifier]
    events: list[ShipConditionEvent]


@dataclass(frozen=True, slots=True)
class SiphonResult:
    """Result of `siphon_resources`."""

    cooldown: Cooldown
    siphon: Siphon
    cargo: ShipCargo
    events: list[ShipConditionEvent]


@dataclass(frozen=True, slots=True)
class RefineResult:
    """Result of `refine_materials`."""

    cargo: ShipCargo
    cooldown: Cooldown
    produced: list[TradeAmount]
    consumed: list[TradeAmount]
    events: list[ShipConditionEvent]


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_refine_target(produce: RefineTarget | str) -> RefineTarget:
    if isinstance(produce, RefineTarget):
        return produce
    raw = str(produce).strip().upper()
    try:
        return RefineTarget(raw)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid refinement target {produce!r}.",
            status_code=400,
            data={"produce": str(produce)},
        ) from exc


def _has_mount_prefix(ship: Ship, prefix: str) -> bool:
    return any(mount.symbol.value.startswith(prefix) for mount in ship.mounts)


def _has_module_prefix(ship: Ship, prefix: str) -> bool:
    return any(module.symbol.value.startswith(prefix) for module in ship.modules)


def _has_compatible_refinery(ship: Ship, target: RefineTarget) -> bool:
    if _has_module_prefix(ship, MICRO_REFINERY_MODULE_PREFIX):
        return True
    if target == RefineTarget.FUEL:
        return _has_module_prefix(ship, FUEL_REFINERY_MODULE_PREFIX)
    return _has_module_prefix(ship, ORE_REFINERY_MODULE_PREFIX)


class FleetResourcesService:
    """Application service for surveying, extraction, gas siphoning, and cargo refinement."""

    def __init__(
        self,
        db: AsyncSurreal,
        extraction: ExtractionSimulator,
        survey_signer: SurveySigner,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._ship_repo = ShipRepository(db)
        self._survey_repo = SurveyRepository(db)
        self._extraction = extraction
        self._survey_signer = survey_signer
        self._clock = clock or (lambda: datetime.now(UTC))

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

    @staticmethod
    def _require_in_orbit(ship: Ship, action: str) -> None:
        if ship.nav.status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                f"Ship {ship.symbol} is currently in transit and cannot {action}.",
                status_code=400,
            )
        if ship.nav.status != ShipNavStatus.IN_ORBIT:
            raise AppError(
                ErrorCode.SHIP_NOT_IN_ORBIT,
                f"Ship {ship.symbol} must be in orbit to {action}.",
                status_code=400,
            )

    @staticmethod
    def _require_not_in_transit(ship: Ship, action: str) -> None:
        if ship.nav.status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                f"Ship {ship.symbol} is currently in transit and cannot {action}.",
                status_code=400,
            )

    @staticmethod
    def _require_no_cooldown(ship: Ship, now: datetime) -> None:
        active_cd = active_cooldown_or_none(ship.cooldown, now=now)
        if active_cd is not None:
            raise AppError(
                ErrorCode.COOLDOWN_CONFLICT,
                f"Ship {ship.symbol} reactor is on cooldown for {active_cd.remainingSeconds} seconds.",
                status_code=409,
                data={"cooldown": active_cd.model_dump(mode="json", exclude_none=True)},
            )

    @staticmethod
    def _require_cargo_space(ship: Ship, action: str) -> int:
        available = ship.cargo.capacity - ship.cargo.units
        if ship.cargo.capacity <= 0 or available <= 0:
            raise AppError(
                ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT,
                f"Ship {ship.symbol} cargo hold is full ({ship.cargo.units}/{ship.cargo.capacity}) "
                f"and cannot {action}.",
                status_code=400,
                data={"units": ship.cargo.units, "capacity": ship.cargo.capacity},
            )
        return available

    async def _load_waypoint_record(self, waypoint_symbol: str) -> tuple[Waypoint, int]:
        pair = await self._survey_repo.get_waypoint_record(waypoint_symbol)
        if pair is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {waypoint_symbol!r} not found.",
                status_code=404,
            )
        return pair

    # ------------------------------------------------------------------
    # Survey
    # ------------------------------------------------------------------

    async def create_survey(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> SurveyResult:
        """Create one or more HMAC-signed deposit surveys at the ship's current asteroid waypoint."""
        current_time = self._now(now)

        async def _op() -> SurveyResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            self._require_in_orbit(ship, "create a survey")
            self._require_no_cooldown(ship, current_time)

            if not _has_mount_prefix(ship, SURVEYOR_MOUNT_PREFIX):
                raise AppError(
                    ErrorCode.SHIP_MISSING_MOUNT,
                    f"Ship {ship.symbol} requires a MOUNT_SURVEYOR_* mount to survey.",
                    status_code=400,
                )

            waypoint, _wp_ver = await self._load_waypoint_record(ship.nav.waypointSymbol)
            if waypoint.type not in EXTRACTABLE_WAYPOINT_TYPES:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Waypoint {waypoint.symbol} of type {waypoint.type.value} cannot be surveyed.",
                    status_code=400,
                    data={"waypointSymbol": waypoint.symbol, "waypointType": waypoint.type.value},
                )

            outcome = await self._extraction.create_surveys(ship, waypoint, current_time)
            items = [
                SurveyPersistenceItem(
                    survey=self._survey_signer.sign_draft(waypoint.symbol, draft),
                    uses_remaining=draft.max_extractions,
                )
                for draft in outcome.surveys
            ]

            res = await self._survey_repo.create_surveys_occ(
                ship_symbol=ship.symbol,
                expected_ship_version=record.version,
                surveys=items,
                agent_symbol=agent_symbol,
                waypoint_symbol=waypoint.symbol,
                expected_status=ShipNavStatus.IN_ORBIT,
                cooldown_seconds=outcome.cooldown_seconds,
                wear=outcome.wear,
                now=current_time,
            )
            return SurveyResult(cooldown=res.cooldown, surveys=res.surveys)

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Extract (plain & survey-guided)
    # ------------------------------------------------------------------

    async def _execute_extraction(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        survey: Survey | None,
        now: datetime | None,
    ) -> ExtractionResult:
        current_time = self._now(now)
        if survey is not None:
            self._survey_signer.verify(survey, now=current_time)

        async def _op() -> ExtractionResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            self._require_in_orbit(ship, "extract resources")
            self._require_no_cooldown(ship, current_time)
            available_space = self._require_cargo_space(ship, "extract resources")

            if not _has_mount_prefix(ship, MINING_LASER_MOUNT_PREFIX):
                raise AppError(
                    ErrorCode.SHIP_MISSING_MOUNT,
                    f"Ship {ship.symbol} requires a MOUNT_MINING_LASER_* mount to extract resources.",
                    status_code=400,
                )

            waypoint, wp_version = await self._load_waypoint_record(ship.nav.waypointSymbol)
            if waypoint.type not in EXTRACTABLE_WAYPOINT_TYPES:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Waypoint {waypoint.symbol} of type {waypoint.type.value} cannot be extracted.",
                    status_code=400,
                    data={"waypointSymbol": waypoint.symbol, "waypointType": waypoint.type.value},
                )

            if survey is not None:
                self._survey_signer.verify(
                    survey,
                    waypoint_symbol=ship.nav.waypointSymbol,
                    now=current_time,
                )

            outcome = await self._extraction.extract(
                ship,
                waypoint,
                survey,
                available_space,
                current_time,
            )
            units = min(available_space, max(0, int(outcome.units)))
            new_cargo = (
                add_cargo_item(ship.cargo, outcome.yield_good, units)
                if units > 0
                else ship.cargo
            )

            new_modifiers: list[WaypointModifier] | None = None
            expected_wp_ver: int | None = None
            if outcome.added_modifiers or outcome.removed_modifiers:
                new_modifiers = apply_waypoint_modifier_changes(
                    waypoint.modifiers,
                    added_modifiers=outcome.added_modifiers,
                    removed_modifiers=outcome.removed_modifiers,
                )
                expected_wp_ver = wp_version

            res = await self._survey_repo.execute_extract_occ(
                ship_symbol=ship.symbol,
                expected_ship_version=record.version,
                new_cargo=new_cargo,
                units_added=units,
                agent_symbol=agent_symbol,
                waypoint_symbol=waypoint.symbol,
                expected_status=ShipNavStatus.IN_ORBIT,
                survey=survey,
                new_waypoint_modifiers=new_modifiers,
                expected_waypoint_version=expected_wp_ver,
                cooldown_seconds=outcome.cooldown_seconds,
                wear=outcome.wear,
                now=current_time,
            )

            resulting_modifiers = list(
                (res.waypoint.modifiers if res.waypoint is not None else waypoint.modifiers) or ()
            )
            extraction = Extraction(
                shipSymbol=ship.symbol,
                yield_=ExtractionYield(symbol=outcome.yield_good.symbol, units=units),
            )
            return ExtractionResult(
                cooldown=res.cooldown,
                extraction=extraction,
                cargo=res.cargo,
                modifiers=resulting_modifiers,
                events=list(outcome.events),
            )

        return await run_occ_transaction(_op)

    async def extract_resources(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> ExtractionResult:
        """Extract raw resources from the ship's current extractable waypoint without a survey."""
        return await self._execute_extraction(
            agent_symbol,
            ship_symbol,
            survey=None,
            now=now,
        )

    async def extract_with_survey(
        self,
        agent_symbol: str,
        ship_symbol: str,
        survey: Survey,
        *,
        now: datetime | None = None,
    ) -> ExtractionResult:
        """Extract resources using an HMAC-verified, non-expired, non-exhausted `Survey`."""
        return await self._execute_extraction(
            agent_symbol,
            ship_symbol,
            survey=survey,
            now=now,
        )

    # ------------------------------------------------------------------
    # Siphon
    # ------------------------------------------------------------------

    async def siphon_resources(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> SiphonResult:
        """Siphon atmospheric gases from a `GAS_GIANT` waypoint."""
        current_time = self._now(now)

        async def _op() -> SiphonResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            self._require_in_orbit(ship, "siphon resources")
            self._require_no_cooldown(ship, current_time)
            available_space = self._require_cargo_space(ship, "siphon resources")

            if not _has_mount_prefix(ship, GAS_SIPHON_MOUNT_PREFIX):
                raise AppError(
                    ErrorCode.SHIP_MISSING_MOUNT,
                    f"Ship {ship.symbol} requires a MOUNT_GAS_SIPHON_* mount to siphon resources.",
                    status_code=400,
                )
            if not _has_module_prefix(ship, GAS_PROCESSOR_MODULE_PREFIX):
                raise AppError(
                    ErrorCode.SHIP_MISSING_MODULE,
                    f"Ship {ship.symbol} requires a MODULE_GAS_PROCESSOR_* module to siphon resources.",
                    status_code=400,
                )

            waypoint, _wp_ver = await self._load_waypoint_record(ship.nav.waypointSymbol)
            if waypoint.type != WaypointType.GAS_GIANT:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Waypoint {waypoint.symbol} of type {waypoint.type.value} cannot be siphoned; "
                    "expected GAS_GIANT.",
                    status_code=400,
                    data={"waypointSymbol": waypoint.symbol, "waypointType": waypoint.type.value},
                )

            outcome = await self._extraction.siphon(
                ship,
                waypoint,
                available_space,
                current_time,
            )
            units = min(available_space, max(0, int(outcome.units)))
            new_cargo = (
                add_cargo_item(ship.cargo, outcome.yield_good, units)
                if units > 0
                else ship.cargo
            )

            res = await self._survey_repo.execute_siphon_occ(
                ship_symbol=ship.symbol,
                expected_ship_version=record.version,
                new_cargo=new_cargo,
                units_added=units,
                agent_symbol=agent_symbol,
                waypoint_symbol=waypoint.symbol,
                expected_status=ShipNavStatus.IN_ORBIT,
                cooldown_seconds=outcome.cooldown_seconds,
                wear=outcome.wear,
                now=current_time,
            )
            siphon = Siphon(
                shipSymbol=ship.symbol,
                yield_=SiphonYield(symbol=outcome.yield_good.symbol, units=units),
            )
            return SiphonResult(
                cooldown=res.cooldown,
                siphon=siphon,
                cargo=res.cargo,
                events=list(outcome.events),
            )

        return await run_occ_transaction(_op)

    # ------------------------------------------------------------------
    # Refine
    # ------------------------------------------------------------------

    async def refine_materials(
        self,
        agent_symbol: str,
        ship_symbol: str,
        produce: RefineTarget | str,
        *,
        now: datetime | None = None,
    ) -> RefineResult:
        """Refine raw materials in ship cargo into `produce` using a compatible refinery module."""
        current_time = self._now(now)
        target = _parse_refine_target(produce)

        async def _op() -> RefineResult:
            record = await self._get_reconciled_ship_record(
                agent_symbol,
                ship_symbol,
                current_time,
            )
            ship = record.ship
            self._require_not_in_transit(ship, "refine materials")
            self._require_no_cooldown(ship, current_time)

            if not _has_compatible_refinery(ship, target):
                required_module = (
                    "MODULE_FUEL_REFINERY_* or MODULE_MICRO_REFINERY_*"
                    if target == RefineTarget.FUEL
                    else "MODULE_ORE_REFINERY_* or MODULE_MICRO_REFINERY_*"
                )
                raise AppError(
                    ErrorCode.SHIP_MISSING_MODULE,
                    f"Ship {ship.symbol} requires {required_module} to refine {target.value}.",
                    status_code=400,
                    data={"produce": target.value},
                )

            try:
                plan = await self._extraction.plan_refinement(
                    ship,
                    target,
                    ship.cargo,
                    current_time,
                )
            except ValueError as exc:
                raise AppError(
                    ErrorCode.SHIP_CARGO_MISSING,
                    str(exc),
                    status_code=400,
                    data={"produce": target.value},
                ) from exc

            res = await self._survey_repo.execute_refine_occ(
                ship_symbol=ship.symbol,
                expected_ship_version=record.version,
                current_cargo=ship.cargo,
                consumed=plan.consumed,
                produced=plan.produced,
                agent_symbol=agent_symbol,
                waypoint_symbol=ship.nav.waypointSymbol,
                cooldown_seconds=plan.cooldown_seconds,
                wear=plan.wear,
                now=current_time,
            )
            return RefineResult(
                cargo=res.cargo,
                cooldown=res.cooldown,
                produced=list(res.produced),
                consumed=list(res.consumed),
                events=list(plan.events),
            )

        return await run_occ_transaction(_op)
