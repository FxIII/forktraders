"""Default ExplorationSimulator implementation for ForkTraders."""

from __future__ import annotations

import math
from datetime import datetime

from forktraders.domain.simulation import ScanProfile, ScanScope
from forktraders.schemas.enums import (
    ShipMountSymbol,
    ShipNavFlightMode,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import Ship
from forktraders.schemas.world import Waypoint
from forktraders.sim.default.config import DefaultSimSettings

_SENSOR_MOUNTS: frozenset[ShipMountSymbol] = frozenset(
    {
        ShipMountSymbol.MOUNT_SENSOR_ARRAY_I,
        ShipMountSymbol.MOUNT_SENSOR_ARRAY_II,
        ShipMountSymbol.MOUNT_SENSOR_ARRAY_III,
    }
)

_TYPE_CHART_BONUS: dict[WaypointType, int] = {
    WaypointType.PLANET: 200,
    WaypointType.GAS_GIANT: 300,
    WaypointType.MOON: 100,
    WaypointType.ORBITAL_STATION: 150,
    WaypointType.JUMP_GATE: 500,
    WaypointType.ASTEROID_FIELD: 100,
    WaypointType.ASTEROID: 50,
    WaypointType.ENGINEERED_ASTEROID: 150,
    WaypointType.ASTEROID_BASE: 200,
    WaypointType.NEBULA: 300,
    WaypointType.DEBRIS_FIELD: 250,
    WaypointType.GRAVITY_WELL: 450,
    WaypointType.ARTIFICIAL_GRAVITY_WELL: 450,
    WaypointType.FUEL_STATION: 50,
}

_RARE_CHART_TRAITS: frozenset[WaypointTraitSymbol] = frozenset(
    {
        WaypointTraitSymbol.VAST_RUINS,
        WaypointTraitSymbol.MEGA_STRUCTURES,
        WaypointTraitSymbol.RARE_METAL_DEPOSITS,
        WaypointTraitSymbol.MICRO_GRAVITY_ANOMALIES,
        WaypointTraitSymbol.RESEARCH_FACILITY,
        WaypointTraitSymbol.HIGH_TECH,
        WaypointTraitSymbol.MILITARY_BASE,
        WaypointTraitSymbol.MUTATED_FLORA,
    }
)


def _sensor_strength(ship: Ship) -> int:
    total = sum(mount.strength or 1 for mount in ship.mounts if mount.symbol in _SENSOR_MOUNTS)
    return max(1, total)


class DefaultExplorationSimulator:
    """Simulates scanning profiles, stealth ship detection, and charting rewards."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    def _scaled_cooldown(self, ship: Ship, base_seconds: int) -> int:
        reactor_health = max(0.25, ship.reactor.condition)
        effective_power = max(1.0, ship.reactor.powerOutput * reactor_health)
        divisor = 1.0 + (effective_power / self._settings.cooldown_power_scale)
        return max(self._settings.cooldown_min_seconds, math.ceil(base_seconds / divisor))

    async def get_scan_profile(
        self,
        ship: Ship,
        scope: ScanScope,
        now: datetime,
    ) -> ScanProfile:
        """Compute scan max distance and cooldown for SYSTEM, WAYPOINT, or SHIP scope."""
        _ = now
        strength = _sensor_strength(ship)
        if scope == ScanScope.SYSTEM:
            max_distance = (
                self._settings.scan_system_base_distance
                + strength * self._settings.scan_system_distance_per_strength
            )
            base_cooldown = self._settings.scan_system_base_cooldown_seconds
        elif scope == ScanScope.WAYPOINT:
            max_distance = (
                self._settings.scan_waypoint_base_distance
                + strength * self._settings.scan_waypoint_distance_per_strength
            )
            base_cooldown = self._settings.scan_waypoint_base_cooldown_seconds
        else:
            max_distance = (
                self._settings.scan_ship_base_distance
                + strength * self._settings.scan_ship_distance_per_strength
            )
            base_cooldown = self._settings.scan_ship_base_cooldown_seconds

        return ScanProfile(
            max_distance=max_distance,
            cooldown_seconds=self._scaled_cooldown(ship, base_cooldown),
        )

    async def is_ship_detected(
        self,
        scanner: Ship,
        target: Ship,
        distance: float,
        now: datetime,
    ) -> bool:
        """Determine whether target ship is detected at distance, accounting for STEALTH mode."""
        profile = await self.get_scan_profile(scanner, ScanScope.SHIP, now)
        effective_range = float(profile.max_distance)
        if target.nav.flightMode == ShipNavFlightMode.STEALTH:
            effective_range *= self._settings.scan_stealth_range_multiplier
        return distance <= effective_range

    async def evaluate_chart_reward(
        self,
        ship: Ship,
        waypoint: Waypoint,
        now: datetime,
    ) -> int:
        """Evaluate credit reward for charting a waypoint based on its type and traits."""
        _ = ship, now
        reward = self._settings.chart_base_reward + _TYPE_CHART_BONUS.get(waypoint.type, 0)
        for trait in waypoint.traits:
            if trait.symbol == WaypointTraitSymbol.UNCHARTED:
                continue
            reward += self._settings.chart_reward_per_trait
            if trait.symbol in _RARE_CHART_TRAITS:
                reward += self._settings.chart_rare_trait_bonus
        return max(self._settings.chart_min_reward, reward)
