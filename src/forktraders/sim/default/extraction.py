"""Default ExtractionSimulator implementation for ForkTraders."""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta

from forktraders.domain.simulation import (
    ComponentWear,
    ExtractionOutcome,
    RefinePlan,
    RefineTarget,
    SiphonOutcome,
    SurveyDraft,
    SurveyOutcome,
    TradeAmount,
)
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ShipConditionComponent,
    ShipConditionEventSymbol,
    ShipModuleSymbol,
    ShipMountSymbol,
    SurveySize,
    TradeSymbol,
    WaypointModifierSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import Ship, ShipCargo, ShipConditionEvent, Survey
from forktraders.schemas.world import Waypoint, WaypointModifier
from forktraders.sim.default.catalog import TRADE_GOODS_BY_SYMBOL
from forktraders.sim.default.config import DefaultSimSettings

_SURVEYOR_MOUNTS: frozenset[ShipMountSymbol] = frozenset(
    {
        ShipMountSymbol.MOUNT_SURVEYOR_I,
        ShipMountSymbol.MOUNT_SURVEYOR_II,
        ShipMountSymbol.MOUNT_SURVEYOR_III,
    }
)

_MINING_MOUNTS: frozenset[ShipMountSymbol] = frozenset(
    {
        ShipMountSymbol.MOUNT_MINING_LASER_I,
        ShipMountSymbol.MOUNT_MINING_LASER_II,
        ShipMountSymbol.MOUNT_MINING_LASER_III,
    }
)

_SIPHON_MOUNTS: frozenset[ShipMountSymbol] = frozenset(
    {
        ShipMountSymbol.MOUNT_GAS_SIPHON_I,
        ShipMountSymbol.MOUNT_GAS_SIPHON_II,
        ShipMountSymbol.MOUNT_GAS_SIPHON_III,
    }
)

_TRAIT_DEPOSIT_POOL: dict[WaypointTraitSymbol, tuple[TradeSymbol, ...]] = {
    WaypointTraitSymbol.MINERAL_DEPOSITS: (
        TradeSymbol.QUARTZ_SAND,
        TradeSymbol.SILICON_CRYSTALS,
        TradeSymbol.PRECIOUS_STONES,
        TradeSymbol.ICE_WATER,
        TradeSymbol.AMMONIA_ICE,
    ),
    WaypointTraitSymbol.COMMON_METAL_DEPOSITS: (
        TradeSymbol.IRON_ORE,
        TradeSymbol.COPPER_ORE,
        TradeSymbol.ALUMINUM_ORE,
    ),
    WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS: (
        TradeSymbol.SILVER_ORE,
        TradeSymbol.GOLD_ORE,
        TradeSymbol.PLATINUM_ORE,
    ),
    WaypointTraitSymbol.RARE_METAL_DEPOSITS: (
        TradeSymbol.URANITE_ORE,
        TradeSymbol.MERITIUM_ORE,
        TradeSymbol.DIAMONDS,
    ),
    WaypointTraitSymbol.ICE_CRYSTALS: (
        TradeSymbol.ICE_WATER,
        TradeSymbol.AMMONIA_ICE,
    ),
    WaypointTraitSymbol.FROZEN: (
        TradeSymbol.ICE_WATER,
        TradeSymbol.AMMONIA_ICE,
    ),
    WaypointTraitSymbol.EXPLOSIVE_GASES: (
        TradeSymbol.HYDROCARBON,
        TradeSymbol.LIQUID_HYDROGEN,
        TradeSymbol.LIQUID_NITROGEN,
    ),
    WaypointTraitSymbol.METHANE_POOLS: (
        TradeSymbol.HYDROCARBON,
        TradeSymbol.LIQUID_HYDROGEN,
    ),
}

_DEFAULT_EXTRACTION_POOL: tuple[TradeSymbol, ...] = (
    TradeSymbol.IRON_ORE,
    TradeSymbol.COPPER_ORE,
    TradeSymbol.QUARTZ_SAND,
    TradeSymbol.SILICON_CRYSTALS,
    TradeSymbol.ICE_WATER,
)

_SIPHON_GOODS: tuple[TradeSymbol, ...] = (
    TradeSymbol.HYDROCARBON,
    TradeSymbol.LIQUID_HYDROGEN,
    TradeSymbol.LIQUID_NITROGEN,
)

_REFINE_RECIPES: dict[RefineTarget, tuple[TradeSymbol, TradeSymbol]] = {
    RefineTarget.IRON: (TradeSymbol.IRON_ORE, TradeSymbol.IRON),
    RefineTarget.COPPER: (TradeSymbol.COPPER_ORE, TradeSymbol.COPPER),
    RefineTarget.SILVER: (TradeSymbol.SILVER_ORE, TradeSymbol.SILVER),
    RefineTarget.GOLD: (TradeSymbol.GOLD_ORE, TradeSymbol.GOLD),
    RefineTarget.ALUMINUM: (TradeSymbol.ALUMINUM_ORE, TradeSymbol.ALUMINUM),
    RefineTarget.PLATINUM: (TradeSymbol.PLATINUM_ORE, TradeSymbol.PLATINUM),
    RefineTarget.URANITE: (TradeSymbol.URANITE_ORE, TradeSymbol.URANITE),
    RefineTarget.MERITIUM: (TradeSymbol.MERITIUM_ORE, TradeSymbol.MERITIUM),
    RefineTarget.FUEL: (TradeSymbol.HYDROCARBON, TradeSymbol.FUEL),
}


def _trade_good(symbol: TradeSymbol) -> TradeGood:
    good = TRADE_GOODS_BY_SYMBOL.get(symbol)
    if good is not None:
        return good
    return TradeGood(
        symbol=symbol,
        name=symbol.value.replace("_", " ").title(),
        description=f"Trade good {symbol.value}.",
    )


def _has_module(ship: Ship, symbol: ShipModuleSymbol) -> bool:
    return any(module.symbol == symbol for module in ship.modules)


def _mount_strength(ship: Ship, allowed: frozenset[ShipMountSymbol], default: int = 1) -> int:
    total = sum(mount.strength or 1 for mount in ship.mounts if mount.symbol in allowed)
    return max(default, total)


def _waypoint_deposit_pool(waypoint: Waypoint) -> tuple[TradeSymbol, ...]:
    pool: list[TradeSymbol] = []
    for trait in waypoint.traits:
        goods = _TRAIT_DEPOSIT_POOL.get(trait.symbol)
        if goods:
            pool.extend(goods)
    return tuple(pool) if pool else _DEFAULT_EXTRACTION_POOL


def _waypoint_modifiers(waypoint: Waypoint) -> set[WaypointModifierSymbol]:
    if not waypoint.modifiers:
        return set()
    return {mod.symbol for mod in waypoint.modifiers}


class DefaultExtractionSimulator:
    """Simulates surveying, mining extraction, gas siphoning, and cargo refinement."""

    def __init__(
        self,
        settings: DefaultSimSettings | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._settings = settings or DefaultSimSettings()
        self._rng = rng or random.Random()

    def _scaled_cooldown(self, ship: Ship, base_seconds: int) -> int:
        reactor_health = max(0.25, ship.reactor.condition)
        effective_power = max(1.0, ship.reactor.powerOutput * reactor_health)
        divisor = 1.0 + (effective_power / self._settings.cooldown_power_scale)
        return max(self._settings.cooldown_min_seconds, math.ceil(base_seconds / divisor))

    def _compute_wear_and_events(
        self,
        ship: Ship,
        base_wear: float,
        *,
        frame_event_symbol: ShipConditionEventSymbol,
        frame_event_name: str,
        frame_event_desc: str,
        reactor_event_symbol: ShipConditionEventSymbol = ShipConditionEventSymbol.ENERGY_SPIKE_FROM_MINERAL,
    ) -> tuple[ComponentWear, tuple[ShipConditionEvent, ...]]:
        if base_wear <= 0.0:
            return ComponentWear(), ()

        frame_delta = -min(ship.frame.condition, base_wear)
        reactor_delta = -min(ship.reactor.condition, base_wear * 0.5)

        events: list[ShipConditionEvent] = []
        threshold = self._settings.nav_condition_event_threshold
        if ship.frame.condition < threshold:
            events.append(
                ShipConditionEvent(
                    symbol=frame_event_symbol,
                    component=ShipConditionComponent.FRAME,
                    name=frame_event_name,
                    description=frame_event_desc,
                )
            )
        if ship.reactor.condition < threshold:
            events.append(
                ShipConditionEvent(
                    symbol=reactor_event_symbol,
                    component=ShipConditionComponent.REACTOR,
                    name="Reactor Energy Spike",
                    description="Degraded reactor condition caused an energy spike during operation.",
                )
            )
        return (
            ComponentWear(
                frame_condition_delta=frame_delta,
                reactor_condition_delta=reactor_delta,
            ),
            tuple(events),
        )

    async def create_surveys(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
    ) -> SurveyOutcome:
        """Generate one or more deposit surveys at a waypoint."""
        strength = _mount_strength(ship, _SURVEYOR_MOUNTS, default=1)
        survey_count = min(self._settings.survey_max_count, max(1, strength))

        pool = _waypoint_deposit_pool(waypoint)
        surveyor_allowed: set[TradeSymbol] = set()
        for mount in ship.mounts:
            if mount.symbol in _SURVEYOR_MOUNTS and mount.deposits:
                for dep in mount.deposits:
                    try:
                        surveyor_allowed.add(TradeSymbol(dep))
                    except ValueError:
                        continue
        if surveyor_allowed:
            filtered = tuple(sym for sym in pool if sym in surveyor_allowed)
            if filtered:
                pool = filtered

        size_choices = (SurveySize.SMALL, SurveySize.MODERATE, SurveySize.LARGE)
        max_extractions_by_size = {
            SurveySize.SMALL: self._settings.survey_small_max_extractions,
            SurveySize.MODERATE: self._settings.survey_moderate_max_extractions,
            SurveySize.LARGE: self._settings.survey_large_max_extractions,
        }

        expiration = now + timedelta(seconds=self._settings.survey_expiration_seconds)
        surveys: list[SurveyDraft] = []
        for _ in range(survey_count):
            if strength >= 3:
                size = self._rng.choice((SurveySize.MODERATE, SurveySize.LARGE))
            elif strength >= 2:
                size = self._rng.choice(size_choices)
            else:
                size = self._rng.choice((SurveySize.SMALL, SurveySize.MODERATE))

            deposit_count = 3 if size == SurveySize.SMALL else (4 if size == SurveySize.MODERATE else 6)
            deposits = tuple(self._rng.choice(pool) for _ in range(deposit_count))
            surveys.append(
                SurveyDraft(
                    deposits=deposits,
                    expiration=expiration,
                    size=size,
                    max_extractions=max_extractions_by_size[size],
                )
            )

        wear, events = self._compute_wear_and_events(
            ship,
            self._settings.survey_wear_base,
            frame_event_symbol=ShipConditionEventSymbol.SENSOR_CALIBRATION_DRIFT,
            frame_event_name="Sensor Calibration Drift",
            frame_event_desc="Degraded hull alignment caused survey calibration drift.",
        )
        return SurveyOutcome(
            surveys=tuple(surveys),
            cooldown_seconds=self._scaled_cooldown(ship, self._settings.survey_base_cooldown_seconds),
            wear=wear,
            events=events,
        )

    async def extract(
        self,
        ship: Ship,
        waypoint: Waypoint,
        survey: Survey | None,
        available_cargo_space: int,
        now: datetime,
    ) -> ExtractionOutcome:
        """Extract raw resources from a waypoint, optionally guided by a Survey."""
        _ = now
        if survey is not None and survey.deposits:
            yield_symbol = self._rng.choice([d.symbol for d in survey.deposits])
        else:
            yield_symbol = self._rng.choice(_waypoint_deposit_pool(waypoint))

        mining_strength = _mount_strength(ship, _MINING_MOUNTS, default=1)
        min_y = self._settings.extract_base_min_yield
        max_y = max(min_y, self._settings.extract_base_max_yield)
        raw_units = float(self._rng.randint(min_y, max_y) + mining_strength)

        if survey is not None:
            raw_units += self._settings.extract_survey_yield_bonus
            if survey.size == SurveySize.LARGE:
                raw_units += 2
            elif survey.size == SurveySize.MODERATE:
                raw_units += 1

        if _has_module(ship, ShipModuleSymbol.MODULE_MINERAL_PROCESSOR_I):
            raw_units *= self._settings.extract_mineral_processor_multiplier

        existing_mods = _waypoint_modifiers(waypoint)
        if WaypointModifierSymbol.STRIPPED in existing_mods:
            raw_units *= self._settings.extract_stripped_yield_multiplier

        if available_cargo_space <= 0:
            units = 0
        else:
            units = max(1, min(available_cargo_space, math.floor(raw_units)))

        added_modifiers: list[WaypointModifier] = []
        if (
            WaypointModifierSymbol.STRIPPED not in existing_mods
            and self._rng.random() < self._settings.extract_stripped_probability
        ):
            added_modifiers.append(
                WaypointModifier(
                    symbol=WaypointModifierSymbol.STRIPPED,
                    name="Stripped",
                    description="This waypoint's surface deposits have been heavily depleted.",
                )
            )
        if (
            WaypointModifierSymbol.UNSTABLE not in existing_mods
            and self._rng.random() < self._settings.extract_unstable_probability
        ):
            added_modifiers.append(
                WaypointModifier(
                    symbol=WaypointModifierSymbol.UNSTABLE,
                    name="Unstable",
                    description="Subsurface mining has destabilized the surrounding strata.",
                )
            )

        wear, events = self._compute_wear_and_events(
            ship,
            self._settings.extract_wear_base,
            frame_event_symbol=ShipConditionEventSymbol.VIBRATION_DAMAGE_FROM_DRILLING,
            frame_event_name="Vibration Damage From Drilling",
            frame_event_desc="Degraded frame condition amplified drilling vibration damage.",
        )
        return ExtractionOutcome(
            yield_good=_trade_good(yield_symbol),
            units=units,
            cooldown_seconds=self._scaled_cooldown(ship, self._settings.extract_base_cooldown_seconds),
            added_modifiers=tuple(added_modifiers),
            wear=wear,
            events=events,
        )

    async def siphon(
        self,
        ship: Ship,
        waypoint: Waypoint,
        available_cargo_space: int,
        now: datetime,
    ) -> SiphonOutcome:
        """Siphon atmospheric gases from a GAS_GIANT waypoint."""
        _ = now
        if waypoint.type != WaypointType.GAS_GIANT:
            raise ValueError(
                f"Cannot siphon waypoint {waypoint.symbol} of type {waypoint.type.value}; expected GAS_GIANT"
            )

        trait_symbols = {t.symbol for t in waypoint.traits}
        if WaypointTraitSymbol.EXPLOSIVE_GASES in trait_symbols:
            pool = (
                TradeSymbol.HYDROCARBON,
                TradeSymbol.HYDROCARBON,
                TradeSymbol.LIQUID_HYDROGEN,
                TradeSymbol.LIQUID_NITROGEN,
            )
        else:
            pool = _SIPHON_GOODS

        yield_symbol = self._rng.choice(pool)
        siphon_strength = _mount_strength(ship, _SIPHON_MOUNTS, default=1)
        min_y = self._settings.siphon_base_min_yield
        max_y = max(min_y, self._settings.siphon_base_max_yield)
        raw_units = float(self._rng.randint(min_y, max_y) + math.ceil(siphon_strength / 3))

        if _has_module(ship, ShipModuleSymbol.MODULE_GAS_PROCESSOR_I):
            raw_units *= self._settings.siphon_gas_processor_multiplier

        if available_cargo_space <= 0:
            units = 0
        else:
            units = max(1, min(available_cargo_space, math.floor(raw_units)))

        wear, events = self._compute_wear_and_events(
            ship,
            self._settings.siphon_wear_base,
            frame_event_symbol=ShipConditionEventSymbol.PRESSURE_DIFFERENTIAL_STRESS,
            frame_event_name="Pressure Differential Stress",
            frame_event_desc="Atmospheric pressure differentials stressed the degraded hull.",
            reactor_event_symbol=ShipConditionEventSymbol.COOLANT_LEAK,
        )
        return SiphonOutcome(
            yield_good=_trade_good(yield_symbol),
            units=units,
            cooldown_seconds=self._scaled_cooldown(ship, self._settings.siphon_base_cooldown_seconds),
            wear=wear,
            events=events,
        )

    async def plan_refinement(
        self,
        ship: Ship,
        produce: RefineTarget,
        cargo: ShipCargo,
        now: datetime,
    ) -> RefinePlan:
        """Plan raw-to-refined conversion for the given RefineTarget."""
        _ = now
        input_symbol, output_symbol = _REFINE_RECIPES[produce]

        if produce == RefineTarget.FUEL:
            in_per_batch = self._settings.refine_fuel_input_per_batch
            out_per_batch = self._settings.refine_fuel_output_per_batch
        else:
            in_per_batch = self._settings.refine_ore_input_per_batch
            out_per_batch = self._settings.refine_ore_output_per_batch

        available_input = sum(
            item.units for item in cargo.inventory if item.symbol == input_symbol
        )
        possible_batches = available_input // in_per_batch
        if possible_batches <= 0:
            raise ValueError(
                f"Insufficient {input_symbol.value} in cargo to refine {produce.value}: "
                f"need at least {in_per_batch}, have {available_input}"
            )

        batches = min(possible_batches, self._settings.refine_max_batches_per_action)
        consumed_units = batches * in_per_batch
        produced_units = batches * out_per_batch

        wear, events = self._compute_wear_and_events(
            ship,
            self._settings.refine_wear_base,
            frame_event_symbol=ShipConditionEventSymbol.THERMAL_EXPANSION_MISMATCH,
            frame_event_name="Thermal Expansion Mismatch",
            frame_event_desc="Refinery heat caused thermal expansion stress on the degraded frame.",
        )
        return RefinePlan(
            consumed=(TradeAmount(trade_symbol=input_symbol, units=consumed_units),),
            produced=(TradeAmount(trade_symbol=output_symbol, units=produced_units),),
            cooldown_seconds=self._scaled_cooldown(ship, self._settings.refine_base_cooldown_seconds),
            wear=wear,
            events=events,
        )
