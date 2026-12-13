"""M5 Block A tests: DefaultContractSimulator, settings, and profile wiring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.domain.simulation import ContractDraft, ContractSimulator
from forktraders.schemas.agent import (
    Agent,
    Contract,
    ContractDeliverGood,
    ContractPayment,
    ContractTerms,
)
from forktraders.schemas.enums import (
    ContractType,
    FactionSymbol,
    FactionTraitSymbol,
    ShipCrewRotation,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipCrew,
    ShipFuel,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipRegistration,
)
from forktraders.schemas.world import Faction, FactionTrait, Waypoint
from forktraders.sim.default.catalog import SHIP_TEMPLATES, make_waypoint_trait
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.contracts import DefaultContractSimulator
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


def _make_agent(symbol: str = "AGENT1", hq: str = "X1-A1-A1") -> Agent:
    return Agent(
        accountId="acc-1",
        symbol=symbol,
        headquarters=hq,
        credits=175_000,
        startingFaction="COSMIC",
        shipCount=2,
    )


def _make_faction(
    symbol: FactionSymbol = FactionSymbol.COSMIC,
    hq: str | None = "X1-A1-A1",
    traits: tuple[FactionTraitSymbol, ...] = (FactionTraitSymbol.INDUSTRIOUS,),
) -> Faction:
    return Faction(
        symbol=symbol,
        name=f"{symbol.value} Faction",
        description="Test faction",
        headquarters=hq,
        traits=[
            FactionTrait(symbol=t, name=t.value, description=t.value)
            for t in traits
        ],
        isRecruiting=True,
    )


def _make_waypoint(
    symbol: str = "X1-A1-A1",
    waypoint_type: WaypointType = WaypointType.PLANET,
    traits: tuple[WaypointTraitSymbol, ...] = (
        WaypointTraitSymbol.MARKETPLACE,
        WaypointTraitSymbol.INDUSTRIAL,
    ),
    is_under_construction: bool = False,
) -> Waypoint:
    system_symbol = "-".join(symbol.split("-")[:2])
    return Waypoint(
        symbol=symbol,
        type=waypoint_type,
        systemSymbol=system_symbol,
        x=10,
        y=20,
        orbitals=[],
        traits=[make_waypoint_trait(t) for t in traits],
        isUnderConstruction=is_under_construction,
    )


def _make_ship(
    symbol: str = "AGENT1-1",
    waypoint_symbol: str = "X1-A1-A1",
) -> Ship:
    template = SHIP_TEMPLATES[ShipType.SHIP_COMMAND_FRIGATE]
    system_symbol = "-".join(waypoint_symbol.split("-")[:2])
    now = datetime(2026, 1, 1, tzinfo=UTC)
    route_wp = ShipNavRouteWaypoint(
        symbol=waypoint_symbol,
        type=WaypointType.PLANET,
        systemSymbol=system_symbol,
        x=10,
        y=20,
    )
    return Ship(
        symbol=symbol,
        registration=ShipRegistration(
            name=symbol,
            factionSymbol="COSMIC",
            role=ShipRole.COMMAND,
        ),
        nav=ShipNav(
            systemSymbol=system_symbol,
            waypointSymbol=waypoint_symbol,
            route=ShipNavRoute(
                destination=route_wp,
                origin=route_wp,
                departureTime=now,
                arrival=now,
            ),
            status=ShipNavStatus.DOCKED,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        crew=ShipCrew(
            current=template.crew.required,
            required=template.crew.required,
            capacity=template.crew.capacity,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=template.frame.model_copy(deep=True),
        reactor=template.reactor.model_copy(deep=True),
        engine=template.engine.model_copy(deep=True),
        cooldown=Cooldown(shipSymbol=symbol, totalSeconds=0, remainingSeconds=0),
        modules=[m.model_copy(deep=True) for m in template.modules],
        mounts=[m.model_copy(deep=True) for m in template.mounts],
        cargo=ShipCargo(capacity=40, units=0, inventory=[]),
        fuel=ShipFuel(current=400, capacity=400),
    )


def test_default_contract_simulator_protocol_and_registry_wiring() -> None:
    sim = DefaultContractSimulator()
    assert isinstance(sim, ContractSimulator)

    registry = create_default_registry()
    bundle = registry.build(
        AppSettings(),
        SimulationContext(db=AsyncSurreal("mem://")),
    )
    assert isinstance(bundle.contracts, DefaultContractSimulator)
    assert isinstance(bundle.contracts, ContractSimulator)


@pytest.mark.asyncio
async def test_negotiate_contract_produces_coherent_procurement_draft() -> None:
    sim = DefaultContractSimulator()
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    agent = _make_agent()
    faction = _make_faction()
    ship = _make_ship()

    uncharted_wp = _make_waypoint(
        "X1-A1-U9",
        waypoint_type=WaypointType.ASTEROID,
        traits=(WaypointTraitSymbol.UNCHARTED,),
    )
    nebula_wp = _make_waypoint(
        "X1-A1-N1",
        waypoint_type=WaypointType.NEBULA,
        traits=(),
    )
    hub_wp = _make_waypoint(
        "X1-A1-H2",
        waypoint_type=WaypointType.ORBITAL_STATION,
        traits=(WaypointTraitSymbol.MARKETPLACE, WaypointTraitSymbol.INDUSTRIAL),
    )

    draft = await sim.negotiate_contract(
        agent=agent,
        faction=faction,
        faction_reputation=0,
        ship=ship,
        system_waypoints=[uncharted_wp, nebula_wp, hub_wp],
        now=now,
    )

    assert isinstance(draft, ContractDraft)
    assert draft.type == ContractType.PROCUREMENT
    assert draft.deadline_to_accept > now
    assert draft.terms.deadline > draft.deadline_to_accept
    assert draft.terms.payment.onAccepted >= 0
    assert draft.terms.payment.onFulfilled > 0
    assert draft.terms.deliver is not None
    assert len(draft.terms.deliver) == 1

    deliver = draft.terms.deliver[0]
    assert deliver.destinationSymbol == hub_wp.symbol
    assert deliver.unitsRequired >= DefaultSimSettings().contract_min_units
    assert deliver.unitsFulfilled == 0
    assert TradeSymbol(deliver.tradeSymbol) in TradeSymbol


@pytest.mark.asyncio
async def test_negotiate_contract_is_deterministic_and_scales_with_reputation() -> None:
    sim = DefaultContractSimulator()
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    agent = _make_agent()
    faction = _make_faction()
    ship = _make_ship()
    waypoints = [_make_waypoint("X1-A1-A1")]

    draft_low_a = await sim.negotiate_contract(agent, faction, 0, ship, waypoints, now)
    draft_low_b = await sim.negotiate_contract(agent, faction, 0, ship, waypoints, now)
    assert draft_low_a == draft_low_b

    draft_high = await sim.negotiate_contract(agent, faction, 100, ship, waypoints, now)
    assert draft_high.terms.deliver is not None
    assert draft_low_a.terms.deliver is not None

    low_units = draft_low_a.terms.deliver[0].unitsRequired
    high_units = draft_high.terms.deliver[0].unitsRequired
    assert high_units > low_units

    low_total = draft_low_a.terms.payment.onAccepted + draft_low_a.terms.payment.onFulfilled
    high_total = draft_high.terms.payment.onAccepted + draft_high.terms.payment.onFulfilled
    assert high_total > low_total

    draft_neg = await sim.negotiate_contract(agent, faction, -50, ship, waypoints, now)
    assert draft_neg.terms.deliver is not None
    neg_total = draft_neg.terms.payment.onAccepted + draft_neg.terms.payment.onFulfilled
    assert neg_total <= low_total


@pytest.mark.asyncio
async def test_negotiate_contract_respects_custom_settings_and_empty_waypoints() -> None:
    settings = DefaultSimSettings(
        contract_base_units=40,
        contract_min_units=10,
        contract_max_units=200,
        contract_on_accepted_ratio=0.25,
        contract_reward_multiplier=3.0,
        contract_min_total_payment=50_000,
        contract_accept_hours=12,
        contract_base_deadline_days=5,
    )
    sim = DefaultContractSimulator(settings)
    now = datetime(2026, 2, 1, 8, 0, tzinfo=UTC)
    agent = _make_agent(hq="X1-Z9-HQ")
    faction = _make_faction(hq="X1-Z9-FAC")
    ship = _make_ship(waypoint_symbol="X1-Z9-SHP")

    draft = await sim.negotiate_contract(agent, faction, 0, ship, [], now)
    assert draft.deadline_to_accept == now + timedelta(hours=12)
    assert draft.terms.deliver is not None
    assert draft.terms.deliver[0].destinationSymbol == "X1-Z9-FAC"

    total = draft.terms.payment.onAccepted + draft.terms.payment.onFulfilled
    assert total >= 50_000
    assert draft.terms.payment.onAccepted == round(total * 0.25)


@pytest.mark.asyncio
async def test_evaluate_fulfillment_reputation_on_time_early_late_and_clamped() -> None:
    settings = DefaultSimSettings(
        contract_fulfill_reputation_gain=10,
        contract_early_fulfill_reputation_bonus=5,
        contract_late_fulfill_reputation_penalty=3,
        contract_min_reputation=-20,
        contract_max_reputation=50,
    )
    sim = DefaultContractSimulator(settings)
    agent = _make_agent()
    deadline = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    contract = Contract(
        id="c-1",
        factionSymbol="COSMIC",
        type=ContractType.PROCUREMENT,
        terms=ContractTerms(
            deadline=deadline,
            payment=ContractPayment(onAccepted=10_000, onFulfilled=40_000),
            deliver=[
                ContractDeliverGood(
                    tradeSymbol="IRON_ORE",
                    destinationSymbol="X1-A1-A1",
                    unitsRequired=60,
                    unitsFulfilled=60,
                )
            ],
        ),
        accepted=True,
        fulfilled=False,
        expiration=deadline,
    )

    # Early fulfillment (>= 1 day before deadline) gets base + early bonus.
    rep_early = await sim.evaluate_fulfillment_reputation(
        agent, contract, current_reputation=10, now=deadline - timedelta(days=2)
    )
    assert rep_early == 25

    # On-time fulfillment within last day gets base gain only.
    rep_ontime = await sim.evaluate_fulfillment_reputation(
        agent, contract, current_reputation=10, now=deadline - timedelta(hours=2)
    )
    assert rep_ontime == 20

    # Late fulfillment applies penalty.
    rep_late = await sim.evaluate_fulfillment_reputation(
        agent, contract, current_reputation=10, now=deadline + timedelta(hours=1)
    )
    assert rep_late == 7

    # Clamped to max and min bounds.
    assert (
        await sim.evaluate_fulfillment_reputation(
            agent, contract, current_reputation=45, now=deadline - timedelta(days=2)
        )
        == 50
    )
    assert (
        await sim.evaluate_fulfillment_reputation(
            agent, contract, current_reputation=-19, now=deadline + timedelta(hours=1)
        )
        == -20
    )
