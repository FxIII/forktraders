"""Default OnboardingSimulator implementation for ForkTraders."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from forktraders.domain.simulation import (
    ContractDraft,
    OnboardingPlan,
    StartingShipSpec,
)
from forktraders.schemas.agent import (
    ContractDeliverGood,
    ContractPayment,
    ContractTerms,
)
from forktraders.schemas.enums import (
    ContractType,
    ShipRole,
    ShipType,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.world import Faction, ShipyardShip, Waypoint
from forktraders.sim.default.catalog import SHIP_TEMPLATES
from forktraders.sim.default.config import DefaultSimSettings


def _select_headquarters(faction: Faction, faction_waypoints: Sequence[Waypoint]) -> str:
    """Select a deterministic HQ waypoint for the newly registered agent."""
    by_symbol = {wp.symbol: wp for wp in faction_waypoints}

    if faction.headquarters and faction.headquarters in by_symbol:
        return faction.headquarters

    if faction_waypoints:
        def _rank(wp: Waypoint) -> tuple[int, int, int, str]:
            trait_symbols = {t.symbol for t in wp.traits}
            is_charted = 0 if wp.chart is not None else 1
            has_hub = 0 if (
                WaypointTraitSymbol.MARKETPLACE in trait_symbols
                and WaypointTraitSymbol.SHIPYARD in trait_symbols
            ) else 1
            is_primary_type = 0 if wp.type in (
                WaypointType.PLANET,
                WaypointType.ORBITAL_STATION,
            ) else 1
            return (is_charted, has_hub, is_primary_type, wp.symbol)

        best = min(faction_waypoints, key=_rank)
        return best.symbol

    if faction.headquarters:
        return faction.headquarters

    raise ValueError(
        f"Cannot determine headquarters waypoint for faction {faction.symbol.value!r}: "
        "no faction.headquarters and no faction_waypoints provided"
    )


def _resolve_template(
    ship_type: ShipType,
    ship_templates: Mapping[ShipType, ShipyardShip],
) -> ShipyardShip:
    if ship_type in ship_templates:
        return ship_templates[ship_type].model_copy(deep=True)
    if ship_type in SHIP_TEMPLATES:
        return SHIP_TEMPLATES[ship_type].model_copy(deep=True)
    raise KeyError(f"Missing ship template for {ship_type.value!r}")


class DefaultOnboardingSimulator:
    """Plans starting credits, HQ, starter fleet, and initial contract for new agents."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    async def plan_agent_onboarding(
        self,
        agent_symbol: str,
        faction: Faction,
        faction_waypoints: Sequence[Waypoint],
        ship_templates: Mapping[ShipType, ShipyardShip],
        now: datetime,
    ) -> OnboardingPlan:
        hq_symbol = _select_headquarters(faction, faction_waypoints)

        starting_ships = (
            StartingShipSpec(
                ship_type=ShipType.SHIP_COMMAND_FRIGATE,
                role=ShipRole.COMMAND,
                template=_resolve_template(ShipType.SHIP_COMMAND_FRIGATE, ship_templates),
            ),
            StartingShipSpec(
                ship_type=ShipType.SHIP_PROBE,
                role=ShipRole.SATELLITE,
                template=_resolve_template(ShipType.SHIP_PROBE, ship_templates),
            ),
        )

        initial_contract: ContractDraft | None = None
        if self._settings.grant_initial_contract:
            initial_contract = ContractDraft(
                type=ContractType.PROCUREMENT,
                terms=ContractTerms(
                    deadline=now + timedelta(days=self._settings.initial_contract_deadline_days),
                    payment=ContractPayment(
                        onAccepted=self._settings.initial_contract_on_accepted,
                        onFulfilled=self._settings.initial_contract_on_fulfilled,
                    ),
                    deliver=[
                        ContractDeliverGood(
                            tradeSymbol=TradeSymbol.IRON_ORE.value,
                            destinationSymbol=hq_symbol,
                            unitsRequired=self._settings.initial_contract_units,
                            unitsFulfilled=0,
                        )
                    ],
                ),
                deadline_to_accept=now
                + timedelta(hours=self._settings.initial_contract_accept_hours),
            )

        return OnboardingPlan(
            starting_credits=self._settings.starting_credits,
            headquarters_waypoint_symbol=hq_symbol,
            starting_ships=starting_ships,
            initial_contract=initial_contract,
            initial_faction_reputation=self._settings.initial_faction_reputation,
        )
