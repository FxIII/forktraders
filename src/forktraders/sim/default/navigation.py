"""Default NavigationSimulator implementation for ForkTraders."""

from __future__ import annotations

import math
from datetime import datetime

from forktraders.domain.simulation import (
    ComponentWear,
    JumpPlan,
    TransitAdjustment,
    TransitEndpoint,
    TransitPlan,
)
from forktraders.schemas.enums import (
    ShipConditionComponent,
    ShipConditionEventSymbol,
    ShipNavFlightMode,
)
from forktraders.schemas.fleet import Ship, ShipConditionEvent
from forktraders.schemas.world import System, Waypoint
from forktraders.sim.default.config import DefaultSimSettings


def _euclidean_distance(x1: int | float, y1: int | float, x2: int | float, y2: int | float) -> float:
    return math.hypot(x2 - x1, y2 - y1)


class DefaultNavigationSimulator:
    """Plans intra-system navigation, inter-system warp, in-transit recalculation, and jumps."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    def _speed_multiplier(self, flight_mode: ShipNavFlightMode) -> float:
        mapping = {
            ShipNavFlightMode.DRIFT: self._settings.nav_drift_speed_multiplier,
            ShipNavFlightMode.STEALTH: self._settings.nav_stealth_speed_multiplier,
            ShipNavFlightMode.CRUISE: self._settings.nav_cruise_speed_multiplier,
            ShipNavFlightMode.BURN: self._settings.nav_burn_speed_multiplier,
        }
        return mapping[flight_mode]

    def _fuel_multiplier(self, flight_mode: ShipNavFlightMode) -> float:
        mapping = {
            ShipNavFlightMode.DRIFT: self._settings.nav_drift_fuel_multiplier,
            ShipNavFlightMode.STEALTH: self._settings.nav_stealth_fuel_multiplier,
            ShipNavFlightMode.CRUISE: self._settings.nav_cruise_fuel_multiplier,
            ShipNavFlightMode.BURN: self._settings.nav_burn_fuel_multiplier,
        }
        return mapping[flight_mode]

    def _wear_multiplier(self, flight_mode: ShipNavFlightMode) -> float:
        mapping = {
            ShipNavFlightMode.DRIFT: self._settings.nav_drift_wear_multiplier,
            ShipNavFlightMode.STEALTH: self._settings.nav_stealth_wear_multiplier,
            ShipNavFlightMode.CRUISE: self._settings.nav_cruise_wear_multiplier,
            ShipNavFlightMode.BURN: self._settings.nav_burn_wear_multiplier,
        }
        return mapping[flight_mode]

    def _health_speed_factor(self, ship: Ship) -> float:
        """Compute speed multiplier from frame condition/integrity and engine condition."""
        frame_health = 0.5 * ship.frame.condition + 0.5 * ship.frame.integrity
        engine_health = 0.5 + 0.5 * ship.engine.condition
        raw_factor = frame_health * engine_health
        return max(self._settings.nav_min_condition_speed_factor, min(1.0, raw_factor))

    def _compute_duration_seconds(
        self,
        ship: Ship,
        distance: float,
        flight_mode: ShipNavFlightMode,
        duration_scale: float,
    ) -> int:
        if distance <= 0.0:
            return self._settings.nav_min_transit_seconds

        effective_speed = (
            max(1, ship.engine.speed)
            * self._speed_multiplier(flight_mode)
            * self._health_speed_factor(ship)
            * self._settings.nav_base_speed_factor
        )
        raw_seconds = (distance * duration_scale) / max(1e-6, effective_speed)
        return max(self._settings.nav_min_transit_seconds, math.ceil(raw_seconds))

    def _compute_fuel_consumed(
        self,
        ship: Ship,
        distance: float,
        flight_mode: ShipNavFlightMode,
        extra_fuel_multiplier: float = 1.0,
    ) -> int:
        if distance <= 0.0 or ship.fuel.capacity <= 0:
            return 0
        fuel_mult = self._fuel_multiplier(flight_mode) * extra_fuel_multiplier
        if fuel_mult <= 0.0:
            return 0
        raw_fuel = distance * self._settings.nav_base_fuel_per_distance * fuel_mult
        return max(1, math.ceil(raw_fuel))

    def _compute_wear_and_events(
        self,
        ship: Ship,
        distance: float,
        flight_mode: ShipNavFlightMode,
        *,
        include_reactor: bool = False,
    ) -> tuple[ComponentWear, tuple[ShipConditionEvent, ...]]:
        if distance <= 0.0:
            return ComponentWear(), ()

        base_wear = (
            distance
            * self._settings.nav_base_wear_per_distance
            * self._wear_multiplier(flight_mode)
        )
        frame_delta = -min(ship.frame.condition, base_wear)
        engine_delta = -min(ship.engine.condition, base_wear)
        reactor_delta = -min(ship.reactor.condition, base_wear * 0.5) if include_reactor else 0.0

        events: list[ShipConditionEvent] = []
        threshold = self._settings.nav_condition_event_threshold
        if ship.frame.condition < threshold:
            events.append(
                ShipConditionEvent(
                    symbol=ShipConditionEventSymbol.STRUCTURAL_STRESS_FRACTURES,
                    component=ShipConditionComponent.FRAME,
                    name="Structural Stress Fractures",
                    description="Degraded frame condition caused structural stress fractures during transit.",
                )
            )
        if ship.engine.condition < threshold:
            events.append(
                ShipConditionEvent(
                    symbol=ShipConditionEventSymbol.THRUSTER_NOZZLE_WEAR,
                    component=ShipConditionComponent.ENGINE,
                    name="Thruster Nozzle Wear",
                    description="Degraded engine condition caused thruster nozzle wear during transit.",
                )
            )
        if include_reactor and ship.reactor.condition < threshold:
            events.append(
                ShipConditionEvent(
                    symbol=ShipConditionEventSymbol.REACTOR_OVERLOAD,
                    component=ShipConditionComponent.REACTOR,
                    name="Reactor Overload",
                    description="Degraded reactor condition caused a reactor overload during transit.",
                )
            )

        wear = ComponentWear(
            frame_condition_delta=frame_delta,
            engine_condition_delta=engine_delta,
            reactor_condition_delta=reactor_delta,
        )
        return wear, tuple(events)

    async def plan_navigate(
        self,
        ship: Ship,
        origin: Waypoint,
        destination: Waypoint,
        flight_mode: ShipNavFlightMode,
        now: datetime,
    ) -> TransitPlan:
        """Plan intra-system navigation between two waypoints."""
        _ = now
        distance = (
            0.0
            if origin.symbol == destination.symbol
            else _euclidean_distance(origin.x, origin.y, destination.x, destination.y)
        )
        duration_seconds = self._compute_duration_seconds(
            ship, distance, flight_mode, self._settings.nav_duration_scale
        )
        fuel_consumed = self._compute_fuel_consumed(ship, distance, flight_mode)
        wear, events = self._compute_wear_and_events(ship, distance, flight_mode)
        return TransitPlan(
            duration_seconds=duration_seconds,
            fuel_consumed=fuel_consumed,
            wear=wear,
            events=events,
        )

    async def plan_warp(
        self,
        ship: Ship,
        origin: TransitEndpoint,
        destination: TransitEndpoint,
        flight_mode: ShipNavFlightMode,
        now: datetime,
    ) -> TransitPlan:
        """Plan inter-system warp between two transit endpoints."""
        _ = now
        if origin.system.symbol != destination.system.symbol:
            distance = _euclidean_distance(
                origin.system.x,
                origin.system.y,
                destination.system.x,
                destination.system.y,
            )
        elif origin.waypoint.symbol != destination.waypoint.symbol:
            distance = _euclidean_distance(
                origin.waypoint.x,
                origin.waypoint.y,
                destination.waypoint.x,
                destination.waypoint.y,
            )
        else:
            distance = 0.0

        duration_seconds = self._compute_duration_seconds(
            ship, distance, flight_mode, self._settings.warp_duration_scale
        )
        fuel_consumed = self._compute_fuel_consumed(
            ship,
            distance,
            flight_mode,
            extra_fuel_multiplier=self._settings.warp_fuel_multiplier,
        )
        wear, events = self._compute_wear_and_events(
            ship, distance, flight_mode, include_reactor=True
        )
        return TransitPlan(
            duration_seconds=duration_seconds,
            fuel_consumed=fuel_consumed,
            wear=wear,
            events=events,
        )

    async def recalculate_transit(
        self,
        ship: Ship,
        origin: TransitEndpoint,
        destination: TransitEndpoint,
        new_flight_mode: ShipNavFlightMode,
        elapsed_seconds: float,
        now: datetime,
    ) -> TransitAdjustment:
        """Recalculate remaining transit time and additional fuel on flight-mode change."""
        _ = now
        is_inter_system = origin.system.symbol != destination.system.symbol
        if is_inter_system:
            total_distance = _euclidean_distance(
                origin.system.x,
                origin.system.y,
                destination.system.x,
                destination.system.y,
            )
            duration_scale = self._settings.warp_duration_scale
            extra_fuel_mult = self._settings.warp_fuel_multiplier
        elif origin.waypoint.symbol != destination.waypoint.symbol:
            total_distance = _euclidean_distance(
                origin.waypoint.x,
                origin.waypoint.y,
                destination.waypoint.x,
                destination.waypoint.y,
            )
            duration_scale = self._settings.nav_duration_scale
            extra_fuel_mult = 1.0
        else:
            total_distance = 0.0
            duration_scale = self._settings.nav_duration_scale
            extra_fuel_mult = 1.0

        total_planned_seconds = max(
            1.0,
            (ship.nav.route.arrival - ship.nav.route.departureTime).total_seconds(),
        )
        clamped_elapsed = max(0.0, elapsed_seconds)
        remaining_fraction = max(0.0, min(1.0, 1.0 - (clamped_elapsed / total_planned_seconds)))
        remaining_distance = total_distance * remaining_fraction

        remaining_seconds = self._compute_duration_seconds(
            ship, remaining_distance, new_flight_mode, duration_scale
        )

        old_remaining_fuel = self._compute_fuel_consumed(
            ship,
            remaining_distance,
            ship.nav.flightMode,
            extra_fuel_multiplier=extra_fuel_mult,
        )
        new_remaining_fuel = self._compute_fuel_consumed(
            ship,
            remaining_distance,
            new_flight_mode,
            extra_fuel_multiplier=extra_fuel_mult,
        )
        additional_fuel_consumed = max(0, new_remaining_fuel - old_remaining_fuel)

        wear, events = self._compute_wear_and_events(
            ship,
            remaining_distance,
            new_flight_mode,
            include_reactor=is_inter_system,
        )
        return TransitAdjustment(
            remaining_seconds=remaining_seconds,
            additional_fuel_consumed=additional_fuel_consumed,
            wear=wear,
            events=events,
        )

    async def plan_jump(
        self,
        ship: Ship,
        origin_system: System,
        destination_system: System,
        now: datetime,
    ) -> JumpPlan:
        """Plan an inter-system jump-gate jump cooldown and component wear."""
        _ = now
        if origin_system.symbol == destination_system.symbol:
            distance = 0.0
            cooldown_seconds = self._settings.jump_min_cooldown_seconds
        else:
            distance = _euclidean_distance(
                origin_system.x,
                origin_system.y,
                destination_system.x,
                destination_system.y,
            )
            raw_cooldown = (
                self._settings.jump_base_cooldown_seconds
                + distance * self._settings.jump_cooldown_per_distance
            )
            cooldown_seconds = max(
                self._settings.jump_min_cooldown_seconds,
                math.ceil(raw_cooldown),
            )

        wear_amount = self._settings.jump_wear_base if distance > 0.0 else 0.0
        wear = ComponentWear(
            frame_condition_delta=-min(ship.frame.condition, wear_amount),
            reactor_condition_delta=-min(ship.reactor.condition, wear_amount),
            engine_condition_delta=-min(ship.engine.condition, wear_amount * 0.5),
        )

        events: list[ShipConditionEvent] = []
        if distance > 0.0 and ship.reactor.condition < self._settings.nav_condition_event_threshold:
            events.append(
                ShipConditionEvent(
                    symbol=ShipConditionEventSymbol.REACTOR_OVERLOAD,
                    component=ShipConditionComponent.REACTOR,
                    name="Reactor Overload",
                    description="Degraded reactor condition caused a reactor overload during jump.",
                )
            )

        return JumpPlan(
            cooldown_seconds=cooldown_seconds,
            wear=wear,
            events=tuple(events),
        )
