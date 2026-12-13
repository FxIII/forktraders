"""Default ContractSimulator implementation for ForkTraders."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime, timedelta

from forktraders.domain.simulation import ContractDraft
from forktraders.schemas.agent import (
    Agent,
    Contract,
    ContractDeliverGood,
    ContractPayment,
    ContractTerms,
)
from forktraders.schemas.enums import (
    ContractType,
    FactionTraitSymbol,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import Ship
from forktraders.schemas.world import Faction, Waypoint
from forktraders.sim.default.catalog import BASE_TRADE_PRICES
from forktraders.sim.default.config import DefaultSimSettings

_HUB_TRAITS: frozenset[WaypointTraitSymbol] = frozenset(
    {
        WaypointTraitSymbol.MARKETPLACE,
        WaypointTraitSymbol.TRADING_HUB,
        WaypointTraitSymbol.INDUSTRIAL,
        WaypointTraitSymbol.SPRAWLING_CITIES,
        WaypointTraitSymbol.OUTPOST,
        WaypointTraitSymbol.MILITARY_BASE,
        WaypointTraitSymbol.RESEARCH_FACILITY,
        WaypointTraitSymbol.SHIPYARD,
    }
)

_SETTLED_WAYPOINT_TYPES: frozenset[WaypointType] = frozenset(
    {
        WaypointType.PLANET,
        WaypointType.ORBITAL_STATION,
        WaypointType.MOON,
        WaypointType.ASTEROID_BASE,
        WaypointType.FUEL_STATION,
    }
)

_TRAIT_PROCUREMENT_GOODS: dict[WaypointTraitSymbol, tuple[TradeSymbol, ...]] = {
    WaypointTraitSymbol.INDUSTRIAL: (
        TradeSymbol.IRON,
        TradeSymbol.COPPER,
        TradeSymbol.ALUMINUM,
        TradeSymbol.IRON_ORE,
        TradeSymbol.COPPER_ORE,
        TradeSymbol.FAB_MATS,
        TradeSymbol.MACHINERY,
        TradeSymbol.PLASTICS,
    ),
    WaypointTraitSymbol.SHIPYARD: (
        TradeSymbol.SHIP_PLATING,
        TradeSymbol.SHIP_PARTS,
        TradeSymbol.ALUMINUM,
        TradeSymbol.IRON,
        TradeSymbol.ELECTRONICS,
    ),
    WaypointTraitSymbol.MEGA_STRUCTURES: (
        TradeSymbol.FAB_MATS,
        TradeSymbol.IRON,
        TradeSymbol.ALUMINUM,
        TradeSymbol.MACHINERY,
        TradeSymbol.QUANTUM_STABILIZERS,
    ),
    WaypointTraitSymbol.HIGH_TECH: (
        TradeSymbol.SILICON_CRYSTALS,
        TradeSymbol.ELECTRONICS,
        TradeSymbol.MICROPROCESSORS,
        TradeSymbol.ADVANCED_CIRCUITRY,
        TradeSymbol.GOLD,
        TradeSymbol.PLATINUM,
    ),
    WaypointTraitSymbol.RESEARCH_FACILITY: (
        TradeSymbol.SILICON_CRYSTALS,
        TradeSymbol.ELECTRONICS,
        TradeSymbol.MEDICINE,
        TradeSymbol.SILVER,
        TradeSymbol.PLATINUM,
        TradeSymbol.EXOTIC_MATTER,
    ),
    WaypointTraitSymbol.MILITARY_BASE: (
        TradeSymbol.FUEL,
        TradeSymbol.SHIP_PLATING,
        TradeSymbol.SHIP_PARTS,
        TradeSymbol.MEDICINE,
        TradeSymbol.EQUIPMENT,
        TradeSymbol.ELECTRONICS,
    ),
    WaypointTraitSymbol.SPRAWLING_CITIES: (
        TradeSymbol.FOOD,
        TradeSymbol.MEDICINE,
        TradeSymbol.CLOTHING,
        TradeSymbol.FABRICS,
        TradeSymbol.ICE_WATER,
        TradeSymbol.ELECTRONICS,
    ),
    WaypointTraitSymbol.OUTPOST: (
        TradeSymbol.FOOD,
        TradeSymbol.FUEL,
        TradeSymbol.EQUIPMENT,
        TradeSymbol.MEDICINE,
        TradeSymbol.ICE_WATER,
    ),
    WaypointTraitSymbol.SCATTERED_SETTLEMENTS: (
        TradeSymbol.FOOD,
        TradeSymbol.CLOTHING,
        TradeSymbol.FERTILIZERS,
        TradeSymbol.EQUIPMENT,
        TradeSymbol.ICE_WATER,
    ),
    WaypointTraitSymbol.TRADING_HUB: (
        TradeSymbol.FOOD,
        TradeSymbol.FUEL,
        TradeSymbol.IRON,
        TradeSymbol.COPPER,
        TradeSymbol.PLASTICS,
        TradeSymbol.MACHINERY,
    ),
    WaypointTraitSymbol.MARKETPLACE: (
        TradeSymbol.FOOD,
        TradeSymbol.FUEL,
        TradeSymbol.EQUIPMENT,
        TradeSymbol.IRON,
        TradeSymbol.COPPER,
    ),
}

_FACTION_TRAIT_GOODS: dict[FactionTraitSymbol, tuple[TradeSymbol, ...]] = {
    FactionTraitSymbol.INDUSTRIOUS: (
        TradeSymbol.IRON_ORE,
        TradeSymbol.COPPER_ORE,
        TradeSymbol.IRON,
        TradeSymbol.MACHINERY,
    ),
    FactionTraitSymbol.TECHNOLOGICALLY_ADVANCED: (
        TradeSymbol.ELECTRONICS,
        TradeSymbol.MICROPROCESSORS,
        TradeSymbol.SILICON_CRYSTALS,
    ),
    FactionTraitSymbol.RESEARCH_FOCUSED: (
        TradeSymbol.SILICON_CRYSTALS,
        TradeSymbol.PRECIOUS_STONES,
        TradeSymbol.MEDICINE,
    ),
    FactionTraitSymbol.MILITARISTIC: (
        TradeSymbol.FUEL,
        TradeSymbol.SHIP_PLATING,
        TradeSymbol.SHIP_PARTS,
    ),
    FactionTraitSymbol.COMMERCIAL: (
        TradeSymbol.FOOD,
        TradeSymbol.CLOTHING,
        TradeSymbol.EQUIPMENT,
    ),
}

_FALLBACK_GOODS: tuple[TradeSymbol, ...] = (
    TradeSymbol.IRON_ORE,
    TradeSymbol.COPPER_ORE,
    TradeSymbol.ALUMINUM_ORE,
    TradeSymbol.IRON,
    TradeSymbol.COPPER,
    TradeSymbol.FOOD,
    TradeSymbol.FUEL,
    TradeSymbol.EQUIPMENT,
)

_HIGH_TIER_PRICE_THRESHOLD = 1_000
_MID_TIER_PRICE_THRESHOLD = 500


def _deterministic_index(seed: str, length: int) -> int:
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % length


def _select_destination(
    system_waypoints: Sequence[Waypoint],
    faction: Faction,
    ship: Ship,
    agent: Agent,
    seed: str,
) -> Waypoint | None:
    """Rank and deterministically pick a coherent delivery waypoint from system_waypoints."""
    if not system_waypoints:
        return None

    def _rank(wp: Waypoint) -> tuple[int, int, int, int, str]:
        traits = {t.symbol for t in wp.traits}
        is_charted = 0 if WaypointTraitSymbol.UNCHARTED not in traits else 1
        is_complete = 0 if not wp.isUnderConstruction else 1
        has_hub = 0 if traits & _HUB_TRAITS else 1
        is_settled = 0 if wp.type in _SETTLED_WAYPOINT_TYPES else 1
        return (is_charted, is_complete, has_hub, is_settled, wp.symbol)

    ranked = sorted(system_waypoints, key=_rank)
    best_tier = _rank(ranked[0])[:4]
    candidates = [wp for wp in ranked if _rank(wp)[:4] == best_tier]

    # Prefer faction HQ or ship's current waypoint only if it's in the top tier,
    # otherwise pick deterministically among the top-tier candidates.
    _ = faction, ship, agent
    return candidates[_deterministic_index(f"{seed}:dest", len(candidates))]


def _select_trade_good(
    destination: Waypoint | None,
    faction: Faction,
    faction_reputation: int,
    seed: str,
) -> TradeSymbol:
    """Choose a coherent procurement TradeSymbol for the destination and faction."""
    pool: list[TradeSymbol] = []
    seen: set[TradeSymbol] = set()

    if destination is not None:
        for trait in destination.traits:
            for good in _TRAIT_PROCUREMENT_GOODS.get(trait.symbol, ()):
                if good not in seen:
                    seen.add(good)
                    pool.append(good)

    for f_trait in faction.traits:
        for good in _FACTION_TRAIT_GOODS.get(f_trait.symbol, ()):
            if good not in seen:
                seen.add(good)
                pool.append(good)

    if not pool:
        pool = list(_FALLBACK_GOODS)

    # Gate very expensive/exotic goods behind positive faction reputation.
    if faction_reputation < 50:
        affordable = [
            g for g in pool if BASE_TRADE_PRICES.get(g, 100) < _HIGH_TIER_PRICE_THRESHOLD
        ]
        if affordable:
            pool = affordable

    return pool[_deterministic_index(f"{seed}:good", len(pool))]


class DefaultContractSimulator:
    """Simulates contract negotiation and fulfillment reputation progression."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    async def negotiate_contract(
        self,
        agent: Agent,
        faction: Faction,
        faction_reputation: int,
        ship: Ship,
        system_waypoints: Sequence[Waypoint],
        now: datetime,
    ) -> ContractDraft:
        """Negotiate a PROCUREMENT contract scaled by faction reputation and system context."""
        seed = f"{agent.symbol}:{faction.symbol.value}:{ship.symbol}:{now.isoformat()}"

        destination = _select_destination(system_waypoints, faction, ship, agent, seed)
        destination_symbol = (
            destination.symbol
            if destination is not None
            else (faction.headquarters or ship.nav.waypointSymbol or agent.headquarters)
        )

        trade_symbol = _select_trade_good(destination, faction, faction_reputation, seed)
        unit_price = BASE_TRADE_PRICES.get(trade_symbol, 100)

        if faction_reputation >= 0:
            raw_units = self._settings.contract_base_units + round(
                faction_reputation * self._settings.contract_units_per_reputation
            )
        else:
            penalty_scale = max(0.5, 1.0 + faction_reputation * 0.005)
            raw_units = round(self._settings.contract_base_units * penalty_scale)

        if unit_price >= _MID_TIER_PRICE_THRESHOLD:
            raw_units = max(self._settings.contract_min_units, raw_units // 2)

        units = max(
            self._settings.contract_min_units,
            min(self._settings.contract_max_units, raw_units),
        )

        if faction_reputation >= 0:
            rep_bonus = min(
                self._settings.contract_max_reputation_bonus,
                faction_reputation * self._settings.contract_reputation_reward_bonus_per_point,
            )
            rep_multiplier = 1.0 + rep_bonus
        else:
            rep_multiplier = max(0.5, 1.0 + faction_reputation * 0.005)

        total_payment = max(
            self._settings.contract_min_total_payment,
            round(units * unit_price * self._settings.contract_reward_multiplier * rep_multiplier),
        )
        on_accepted = round(total_payment * self._settings.contract_on_accepted_ratio)
        on_fulfilled = total_payment - on_accepted

        deadline_to_accept = now + timedelta(hours=self._settings.contract_accept_hours)
        deadline_days = (
            self._settings.contract_base_deadline_days
            + (units / 100.0) * self._settings.contract_deadline_days_per_100_units
        )
        deadline = max(
            deadline_to_accept + timedelta(hours=1),
            now + timedelta(days=deadline_days),
        )

        return ContractDraft(
            type=ContractType.PROCUREMENT,
            terms=ContractTerms(
                deadline=deadline,
                payment=ContractPayment(
                    onAccepted=on_accepted,
                    onFulfilled=on_fulfilled,
                ),
                deliver=[
                    ContractDeliverGood(
                        tradeSymbol=trade_symbol.value,
                        destinationSymbol=destination_symbol,
                        unitsRequired=units,
                        unitsFulfilled=0,
                    )
                ],
            ),
            deadline_to_accept=deadline_to_accept,
        )

    async def evaluate_fulfillment_reputation(
        self,
        agent: Agent,
        contract: Contract,
        current_reputation: int,
        now: datetime,
    ) -> int:
        """Compute updated faction reputation after fulfilling a contract."""
        _ = agent
        if now <= contract.terms.deadline:
            delta = self._settings.contract_fulfill_reputation_gain
            if contract.terms.deadline - now >= timedelta(days=1):
                delta += self._settings.contract_early_fulfill_reputation_bonus
        else:
            delta = -self._settings.contract_late_fulfill_reputation_penalty

        updated = current_reputation + delta
        return max(
            self._settings.contract_min_reputation,
            min(self._settings.contract_max_reputation, updated),
        )
