"""Default ShipyardSimulator implementation for ForkTraders."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from forktraders.domain.simulation import (
    ComponentHealth,
    RepairQuote,
    ScrapQuote,
    ShipPurchaseQuote,
)
from forktraders.schemas.enums import ActivityLevel, ShipFrameSymbol, SupplyLevel, TradeSymbol
from forktraders.schemas.fleet import Ship
from forktraders.schemas.transactions import ShipyardTransaction
from forktraders.schemas.world import Market, Shipyard, ShipyardShip, Waypoint
from forktraders.sim.default.catalog import SHIP_TEMPLATES
from forktraders.sim.default.config import DefaultSimSettings

_SUPPLY_ORDER: tuple[SupplyLevel, ...] = (
    SupplyLevel.SCARCE,
    SupplyLevel.LIMITED,
    SupplyLevel.MODERATE,
    SupplyLevel.HIGH,
    SupplyLevel.ABUNDANT,
)
_SUPPLY_INDEX: dict[SupplyLevel, int] = {level: idx for idx, level in enumerate(_SUPPLY_ORDER)}

_ACTIVITY_ORDER: tuple[ActivityLevel, ...] = (
    ActivityLevel.WEAK,
    ActivityLevel.GROWING,
    ActivityLevel.STRONG,
)
_ACTIVITY_INDEX: dict[ActivityLevel, int] = {level: idx for idx, level in enumerate(_ACTIVITY_ORDER)}

_BASE_PRICE_BY_FRAME: dict[ShipFrameSymbol, int] = {
    tpl.frame.symbol: tpl.purchasePrice for tpl in SHIP_TEMPLATES.values()
}


def _shift_supply(supply: SupplyLevel, delta: int) -> SupplyLevel:
    idx = _SUPPLY_INDEX[supply]
    new_idx = max(0, min(len(_SUPPLY_ORDER) - 1, idx + delta))
    return _SUPPLY_ORDER[new_idx]


def _step_supply_toward(current: SupplyLevel, target: SupplyLevel, max_steps: int) -> SupplyLevel:
    if max_steps <= 0 or current == target:
        return current
    cur_idx = _SUPPLY_INDEX[current]
    tgt_idx = _SUPPLY_INDEX[target]
    if cur_idx < tgt_idx:
        return _SUPPLY_ORDER[min(tgt_idx, cur_idx + max_steps)]
    return _SUPPLY_ORDER[max(tgt_idx, cur_idx - max_steps)]


def _shift_activity(activity: ActivityLevel | None, delta: int) -> ActivityLevel | None:
    if activity is None or activity == ActivityLevel.RESTRICTED:
        return activity
    idx = _ACTIVITY_INDEX[activity]
    new_idx = max(0, min(len(_ACTIVITY_ORDER) - 1, idx + delta))
    return _ACTIVITY_ORDER[new_idx]


class DefaultShipyardSimulator:
    """Simulates ship purchases, repairs with integrity trade-off, scrapping, and evolution."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    def _supply_multiplier(self, supply: SupplyLevel) -> float:
        mapping = {
            SupplyLevel.SCARCE: self._settings.shipyard_supply_scarce_multiplier,
            SupplyLevel.LIMITED: self._settings.shipyard_supply_limited_multiplier,
            SupplyLevel.MODERATE: self._settings.shipyard_supply_moderate_multiplier,
            SupplyLevel.HIGH: self._settings.shipyard_supply_high_multiplier,
            SupplyLevel.ABUNDANT: self._settings.shipyard_supply_abundant_multiplier,
        }
        return mapping[supply]

    def _repair_parts_multiplier(self, local_market: Market | None) -> float:
        if local_market is None or not local_market.tradeGoods:
            return self._settings.shipyard_repair_no_parts_multiplier

        supply_mults = {
            SupplyLevel.ABUNDANT: self._settings.shipyard_repair_abundant_parts_multiplier,
            SupplyLevel.HIGH: self._settings.shipyard_repair_high_parts_multiplier,
            SupplyLevel.MODERATE: 1.0,
            SupplyLevel.LIMITED: self._settings.shipyard_repair_limited_parts_multiplier,
            SupplyLevel.SCARCE: self._settings.shipyard_repair_scarce_parts_multiplier,
        }
        matched = [
            supply_mults[good.supply]
            for good in local_market.tradeGoods
            if good.symbol in (TradeSymbol.SHIP_PARTS, TradeSymbol.SHIP_PLATING)
        ]
        if not matched:
            return self._settings.shipyard_repair_no_parts_multiplier
        return sum(matched) / len(matched)

    def _scrap_market_multiplier(self, local_market: Market | None) -> float:
        if local_market is None or not local_market.tradeGoods:
            return 1.0

        relevant = [
            good.supply
            for good in local_market.tradeGoods
            if good.symbol
            in (TradeSymbol.SHIP_SALVAGE, TradeSymbol.SHIP_PARTS, TradeSymbol.SHIP_PLATING)
        ]
        if not relevant:
            return 1.0

        if any(s in (SupplyLevel.SCARCE, SupplyLevel.LIMITED) for s in relevant):
            return self._settings.shipyard_scrap_high_demand_multiplier
        if all(s in (SupplyLevel.HIGH, SupplyLevel.ABUNDANT) for s in relevant):
            return self._settings.shipyard_scrap_low_demand_multiplier
        return 1.0

    def _repair_component(
        self,
        condition: float,
        integrity: float,
        quality: float,
        parts_multiplier: float,
    ) -> tuple[ComponentHealth, float]:
        damage = max(0.0, 1.0 - condition)
        if damage <= 0.0:
            return ComponentHealth(condition=condition, integrity=integrity), 0.0

        integrity_loss = damage * self._settings.shipyard_repair_integrity_loss_ratio
        floor_integrity = min(integrity, self._settings.shipyard_min_integrity)
        new_integrity = max(floor_integrity, min(1.0, integrity - integrity_loss))
        cost = (
            self._settings.shipyard_repair_base_cost
            * damage
            * max(0.5, quality)
            * parts_multiplier
        )
        return ComponentHealth(condition=1.0, integrity=new_integrity), cost

    async def quote_ship_purchase(
        self,
        waypoint: Waypoint,
        ship_listing: ShipyardShip,
        now: datetime,
    ) -> ShipPurchaseQuote:
        del waypoint, now
        return ShipPurchaseQuote(
            purchase_price=max(1, ship_listing.purchasePrice),
            updated_supply=_shift_supply(ship_listing.supply, -1),
            updated_activity=_shift_activity(ship_listing.activity, 1),
        )

    async def quote_repair(
        self,
        ship: Ship,
        waypoint: Waypoint,
        shipyard: Shipyard,
        local_market: Market | None,
        now: datetime,
    ) -> RepairQuote:
        del waypoint, now
        parts_mult = self._repair_parts_multiplier(local_market)

        frame_health, frame_cost = self._repair_component(
            ship.frame.condition,
            ship.frame.integrity,
            ship.frame.quality,
            parts_mult,
        )
        reactor_health, reactor_cost = self._repair_component(
            ship.reactor.condition,
            ship.reactor.integrity,
            ship.reactor.quality,
            parts_mult,
        )
        engine_health, engine_cost = self._repair_component(
            ship.engine.condition,
            ship.engine.integrity,
            ship.engine.quality,
            parts_mult,
        )

        raw_cost = frame_cost + reactor_cost + engine_cost
        total_price = (
            max(1, int(round(raw_cost + shipyard.modificationsFee)))
            if raw_cost > 0.0
            else 0
        )
        return RepairQuote(
            total_price=total_price,
            frame=frame_health,
            reactor=reactor_health,
            engine=engine_health,
        )

    async def quote_scrap(
        self,
        ship: Ship,
        waypoint: Waypoint,
        shipyard: Shipyard,
        local_market: Market | None,
        now: datetime,
    ) -> ScrapQuote:
        del waypoint, shipyard, now
        base_value = _BASE_PRICE_BY_FRAME.get(ship.frame.symbol)
        if base_value is None:
            base_value = (
                ship.frame.fuelCapacity * 10
                + ship.frame.moduleSlots * 5_000
                + ship.frame.mountingPoints * 5_000
                + ship.reactor.powerOutput * 1_500
                + ship.engine.speed * 1_500
                + len(ship.modules) * 2_500
                + len(ship.mounts) * 2_500
            )

        avg_health = (
            ship.frame.condition
            + ship.frame.integrity
            + ship.reactor.condition
            + ship.reactor.integrity
            + ship.engine.condition
            + ship.engine.integrity
        ) / 6.0
        health_factor = 0.25 + 0.75 * max(0.0, min(1.0, avg_health))
        market_mult = self._scrap_market_multiplier(local_market)

        total_price = max(
            self._settings.shipyard_scrap_min_price,
            int(
                round(
                    base_value
                    * self._settings.shipyard_scrap_value_ratio
                    * health_factor
                    * market_mult
                )
            ),
        )
        return ScrapQuote(total_price=total_price)

    async def evolve_shipyard(
        self,
        waypoint: Waypoint,
        current_ships: Sequence[ShipyardShip],
        recent_transactions: Sequence[ShipyardTransaction],
        last_updated_at: datetime,
        now: datetime,
    ) -> list[ShipyardShip]:
        del waypoint
        elapsed_seconds = max(0.0, (now - last_updated_at).total_seconds())
        ticks = elapsed_seconds / self._settings.shipyard_evolution_interval_seconds

        purchase_counts: dict[str, int] = defaultdict(int)
        for tx in recent_transactions:
            purchase_counts[tx.shipType] += 1

        evolved: list[ShipyardShip] = []
        for ship in current_ships:
            purchases = purchase_counts[ship.type.value]
            template = SHIP_TEMPLATES.get(ship.type)
            target_supply = template.supply if template is not None else SupplyLevel.MODERATE
            base_price = template.purchasePrice if template is not None else ship.purchasePrice

            new_supply = ship.supply
            new_activity = ship.activity

            if purchases > 0:
                new_activity = _shift_activity(
                    ActivityLevel.STRONG
                    if new_activity == ActivityLevel.RESTRICTED
                    else new_activity,
                    1,
                )
            elif ticks >= 1.0:
                new_supply = _step_supply_toward(new_supply, target_supply, int(ticks))
                if new_activity == ActivityLevel.RESTRICTED:
                    new_activity = ActivityLevel.STRONG
                else:
                    new_activity = _shift_activity(new_activity, -1)

            target_price = max(
                1, int(round(base_price * self._supply_multiplier(new_supply)))
            )
            effective_ticks = ticks if ticks > 0.0 else (1.0 if purchases > 0 else 0.0)
            if effective_ticks > 0.0:
                alpha = 1.0 - (1.0 - self._settings.shipyard_price_reversion_rate) ** effective_ticks
                new_price = max(
                    1,
                    int(round(ship.purchasePrice + alpha * (target_price - ship.purchasePrice))),
                )
            else:
                new_price = ship.purchasePrice

            evolved.append(
                ship.model_copy(
                    update={
                        "supply": new_supply,
                        "activity": new_activity,
                        "purchasePrice": new_price,
                    }
                )
            )

        return evolved
