"""Default MarketSimulator implementation for ForkTraders."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from forktraders.domain.simulation import MarketTradeKind, TradeQuote
from forktraders.schemas.enums import (
    ActivityLevel,
    MarketTradeType,
    MarketTransactionType,
    SupplyLevel,
    TradeSymbol,
)
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import Construction, MarketTradeGood, Waypoint
from forktraders.sim.default.catalog import BASE_TRADE_PRICES, SUPPLY_CHAIN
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

_REVERSE_SUPPLY_CHAIN: dict[TradeSymbol, tuple[TradeSymbol, ...]] = {}
for _inp, _outs in SUPPLY_CHAIN.items():
    for _out in _outs:
        _REVERSE_SUPPLY_CHAIN[_out] = (*_REVERSE_SUPPLY_CHAIN.get(_out, ()), _inp)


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


class DefaultMarketSimulator:
    """Simulates trade quotes and lazy market evolution with supply chains and construction."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    def _supply_multiplier(self, supply: SupplyLevel) -> float:
        mapping = {
            SupplyLevel.SCARCE: self._settings.market_supply_scarce_multiplier,
            SupplyLevel.LIMITED: self._settings.market_supply_limited_multiplier,
            SupplyLevel.MODERATE: self._settings.market_supply_moderate_multiplier,
            SupplyLevel.HIGH: self._settings.market_supply_high_multiplier,
            SupplyLevel.ABUNDANT: self._settings.market_supply_abundant_multiplier,
        }
        return mapping[supply]

    def _type_bias(self, trade_type: MarketTradeType) -> float:
        mapping = {
            MarketTradeType.EXPORT: self._settings.market_export_price_bias,
            MarketTradeType.IMPORT: self._settings.market_import_price_bias,
            MarketTradeType.EXCHANGE: self._settings.market_exchange_price_bias,
        }
        return mapping[trade_type]

    def _price_bounds(self, good: MarketTradeGood) -> tuple[int, int]:
        base_price = BASE_TRADE_PRICES.get(good.symbol, max(1, good.purchasePrice))
        min_price = max(
            self._settings.market_min_price,
            int(round(base_price * self._settings.market_min_price_multiplier)),
        )
        max_price = max(
            min_price,
            int(round(base_price * self._settings.market_max_price_multiplier)),
        )
        return min_price, max_price

    def _compute_sell_price(self, purchase_price: int) -> int:
        raw_sell = int(round(purchase_price * (1.0 - self._settings.market_spread_ratio)))
        return max(self._settings.market_min_price, min(purchase_price, raw_sell))

    async def quote_trade(
        self,
        waypoint: Waypoint,
        good: MarketTradeGood,
        trade_type: MarketTradeKind,
        units: int,
        now: datetime,
    ) -> TradeQuote:
        del waypoint, now
        if units < 0:
            raise ValueError("Trade units must be non-negative")
        if units == 0:
            unit_price = (
                good.purchasePrice
                if trade_type == MarketTradeKind.PURCHASE
                else good.sellPrice
            )
            return TradeQuote(
                price_per_unit=max(self._settings.market_min_price, unit_price),
                total_price=0,
                updated_good=good.model_copy(),
            )

        min_price, max_price = self._price_bounds(good)
        volume = max(1, good.tradeVolume)
        volume_ratio = units / volume
        impact = min(
            self._settings.market_max_trade_impact,
            self._settings.market_trade_price_impact * volume_ratio,
        )
        supply_steps = int(volume_ratio / self._settings.market_supply_shift_volume_ratio)

        if trade_type == MarketTradeKind.PURCHASE:
            price_per_unit = max(self._settings.market_min_price, good.purchasePrice)
            new_supply = _shift_supply(good.supply, -supply_steps)
            supply_ratio = self._supply_multiplier(new_supply) / self._supply_multiplier(
                good.supply
            )
            raw_purchase = int(
                round(good.purchasePrice * (1.0 + impact) * (0.5 + 0.5 * supply_ratio))
            )
            if impact > 0.0 and raw_purchase == good.purchasePrice and volume_ratio >= 0.5:
                raw_purchase += 1
            new_purchase = max(min_price, min(max_price, raw_purchase))
        else:
            price_per_unit = max(self._settings.market_min_price, good.sellPrice)
            new_supply = _shift_supply(good.supply, supply_steps)
            supply_ratio = self._supply_multiplier(new_supply) / self._supply_multiplier(
                good.supply
            )
            raw_purchase = int(
                round(
                    good.purchasePrice
                    * max(0.1, 1.0 - impact)
                    * (0.5 + 0.5 * supply_ratio)
                )
            )
            if impact > 0.0 and raw_purchase == good.purchasePrice and volume_ratio >= 0.5:
                raw_purchase -= 1
            new_purchase = max(min_price, min(max_price, raw_purchase))

        new_sell = self._compute_sell_price(new_purchase)
        new_activity = (
            _shift_activity(good.activity, 1) if volume_ratio >= 0.5 else good.activity
        )

        updated_good = good.model_copy(
            update={
                "supply": new_supply,
                "activity": new_activity,
                "purchasePrice": new_purchase,
                "sellPrice": new_sell,
            }
        )
        return TradeQuote(
            price_per_unit=price_per_unit,
            total_price=price_per_unit * units,
            updated_good=updated_good,
        )

    async def evolve_market(
        self,
        waypoint: Waypoint,
        current_goods: Sequence[MarketTradeGood],
        recent_transactions: Sequence[MarketTransaction],
        construction: Construction | None,
        last_updated_at: datetime,
        now: datetime,
    ) -> list[MarketTradeGood]:
        del waypoint
        elapsed_seconds = max(0.0, (now - last_updated_at).total_seconds())
        ticks = elapsed_seconds / self._settings.market_evolution_interval_seconds

        purchased_units: dict[str, int] = defaultdict(int)
        sold_units: dict[str, int] = defaultdict(int)
        for tx in recent_transactions:
            if tx.type == MarketTransactionType.PURCHASE:
                purchased_units[tx.tradeSymbol] += tx.units
            elif tx.type == MarketTransactionType.SELL:
                sold_units[tx.tradeSymbol] += tx.units

        construction_demand: dict[TradeSymbol, float] = {}
        if construction is not None and not construction.isComplete:
            for mat in construction.materials:
                if mat.required > 0 and mat.fulfilled < mat.required:
                    construction_demand[mat.tradeSymbol] = (
                        mat.required - mat.fulfilled
                    ) / mat.required

        goods_by_symbol = {good.symbol: good for good in current_goods}
        evolved: list[MarketTradeGood] = []

        for good in current_goods:
            sym = good.symbol
            bought = purchased_units[sym.value]
            sold = sold_units[sym.value]
            total_tx_units = bought + sold
            net_flow = sold - bought
            volume = max(1, good.tradeVolume)

            # Natural supply target by trade type
            if good.type == MarketTradeType.EXPORT:
                target_supply = SupplyLevel.HIGH
            else:
                target_supply = SupplyLevel.MODERATE

            # Supply-chain propagation from local inputs & downstream demand
            sc_price_mult = 1.0
            for inp_sym in _REVERSE_SUPPLY_CHAIN.get(sym, ()):
                inp_good = goods_by_symbol.get(inp_sym)
                if inp_good is None:
                    continue
                if inp_good.supply in (SupplyLevel.HIGH, SupplyLevel.ABUNDANT):
                    target_supply = _shift_supply(target_supply, 1)
                    sc_price_mult *= 1.0 - self._settings.market_supply_chain_bonus
                elif inp_good.supply == SupplyLevel.SCARCE:
                    target_supply = _shift_supply(target_supply, -1)
                    sc_price_mult *= 1.0 + self._settings.market_supply_chain_bonus

            for out_sym in SUPPLY_CHAIN.get(sym, ()):
                out_bought = purchased_units[out_sym.value]
                if out_bought >= volume:
                    sc_price_mult *= 1.0 + (self._settings.market_supply_chain_bonus * 0.5)

            # Construction demand pressure
            construction_mult = 1.0
            if sym in construction_demand:
                remaining_ratio = construction_demand[sym]
                target_supply = (
                    SupplyLevel.SCARCE if remaining_ratio >= 0.75 else SupplyLevel.LIMITED
                )
                construction_mult = 1.0 + (
                    (self._settings.market_construction_demand_multiplier - 1.0)
                    * remaining_ratio
                )

            # Apply recent net transaction flow then time-based mean reversion
            new_supply = good.supply
            shift_threshold = volume * self._settings.market_supply_shift_volume_ratio
            if abs(net_flow) >= shift_threshold:
                flow_steps = 1 if net_flow > 0 else -1
                new_supply = _shift_supply(new_supply, flow_steps)

            if ticks >= 1.0:
                new_supply = _step_supply_toward(new_supply, target_supply, int(ticks))
            elif sym in construction_demand and _SUPPLY_INDEX[new_supply] > _SUPPLY_INDEX[target_supply]:
                new_supply = _step_supply_toward(new_supply, target_supply, 1)

            # Activity evolution
            new_activity = good.activity
            if new_activity is not None:
                if sym in construction_demand:
                    new_activity = (
                        ActivityLevel.RESTRICTED
                        if new_supply == SupplyLevel.SCARCE
                        else ActivityLevel.STRONG
                    )
                elif total_tx_units >= volume:
                    base_act = (
                        ActivityLevel.STRONG
                        if new_activity == ActivityLevel.RESTRICTED
                        else new_activity
                    )
                    new_activity = _shift_activity(base_act, 1)
                elif ticks >= 1.0 and total_tx_units == 0:
                    if new_activity == ActivityLevel.RESTRICTED:
                        new_activity = ActivityLevel.STRONG
                    else:
                        new_activity = _shift_activity(new_activity, -1)

            # Price mean-reversion toward target
            min_price, max_price = self._price_bounds(good)
            base_price = BASE_TRADE_PRICES.get(sym, max(1, good.purchasePrice))
            target_purchase = (
                base_price
                * self._type_bias(good.type)
                * self._supply_multiplier(new_supply)
                * sc_price_mult
                * construction_mult
            )
            target_purchase = max(float(min_price), min(float(max_price), target_purchase))

            effective_ticks = ticks
            if effective_ticks <= 0.0 and (total_tx_units > 0 or sym in construction_demand):
                effective_ticks = 1.0

            if effective_ticks > 0.0:
                alpha = 1.0 - (1.0 - self._settings.market_price_reversion_rate) ** effective_ticks
                blended = good.purchasePrice + alpha * (target_purchase - good.purchasePrice)
                new_purchase = max(min_price, min(max_price, int(round(blended))))
            else:
                new_purchase = good.purchasePrice

            new_sell = self._compute_sell_price(new_purchase)

            evolved.append(
                good.model_copy(
                    update={
                        "supply": new_supply,
                        "activity": new_activity,
                        "purchasePrice": new_purchase,
                        "sellPrice": new_sell,
                    }
                )
            )

        return evolved
