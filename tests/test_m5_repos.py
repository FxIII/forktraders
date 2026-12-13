"""Tests for M5 Block B: ContractRepository & UniverseRepository construction supply OCC."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from surrealdb import AsyncSurreal

from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories.account_repo import AccountRepository
from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.contract_repo import ContractRepository
from forktraders.db.repositories.market_repo import add_cargo_item
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import (
    Agent,
    Contract,
    ContractDeliverGood,
    ContractPayment,
    ContractTerms,
)
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ContractType,
    FactionSymbol,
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
    ShipFuelConsumed,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipRegistration,
)
from forktraders.schemas.world import Construction, ConstructionMaterial, Waypoint
from forktraders.services.fleet_nav import FleetNavService
from forktraders.sim.default.catalog import SHIP_TEMPLATES
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.market import DefaultMarketSimulator
from forktraders.sim.default.navigation import DefaultNavigationSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator

IRON_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.IRON_ORE,
    name="Iron Ore",
    description="Raw iron ore for contract delivery.",
)
COPPER_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.COPPER_ORE,
    name="Copper Ore",
    description="Raw copper ore for contract delivery.",
)
FAB_MATS_GOOD = TradeGood(
    symbol=TradeSymbol.FAB_MATS,
    name="Fab Mats",
    description="Advanced fabrication materials for megastructure construction.",
)
QUANTUM_STABILIZERS_GOOD = TradeGood(
    symbol=TradeSymbol.QUANTUM_STABILIZERS,
    name="Quantum Stabilizers",
    description="Quantum field stabilizers for jump gate construction.",
)


def _make_ship(
    *,
    ship_symbol: str,
    faction_symbol: str,
    waypoint: Waypoint,
    now: datetime,
    status: ShipNavStatus = ShipNavStatus.DOCKED,
    cargo_capacity: int = 80,
) -> Ship:
    tmpl = SHIP_TEMPLATES[ShipType.SHIP_LIGHT_HAULER]
    route_wp = ShipNavRouteWaypoint(
        symbol=waypoint.symbol,
        type=waypoint.type,
        systemSymbol=waypoint.systemSymbol,
        x=waypoint.x,
        y=waypoint.y,
    )
    return Ship(
        symbol=ship_symbol,
        registration=ShipRegistration(
            name=ship_symbol,
            factionSymbol=faction_symbol,
            role=ShipRole.HAULER,
        ),
        nav=ShipNav(
            systemSymbol=waypoint.systemSymbol,
            waypointSymbol=waypoint.symbol,
            route=ShipNavRoute(
                origin=route_wp,
                destination=route_wp,
                departureTime=now,
                arrival=now,
            ),
            status=status,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        crew=ShipCrew(
            current=tmpl.crew.required,
            required=tmpl.crew.required,
            capacity=tmpl.crew.capacity,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=tmpl.frame.model_copy(deep=True),
        reactor=tmpl.reactor.model_copy(deep=True),
        engine=tmpl.engine.model_copy(deep=True),
        modules=[m.model_copy(deep=True) for m in tmpl.modules],
        mounts=[m.model_copy(deep=True) for m in tmpl.mounts],
        cargo=ShipCargo(capacity=cargo_capacity, units=0, inventory=[]),
        fuel=ShipFuel(
            current=tmpl.frame.fuelCapacity,
            capacity=tmpl.frame.fuelCapacity,
            consumed=ShipFuelConsumed(amount=0, timestamp=now),
        ),
        cooldown=Cooldown(
            shipSymbol=ship_symbol,
            totalSeconds=0,
            remainingSeconds=0,
            expiration=None,
        ),
    )


def _make_contract(
    *,
    contract_id: str,
    faction_symbol: str = "COSMIC",
    destination_symbol: str,
    now: datetime,
    on_accepted: int = 15_000,
    on_fulfilled: int = 45_000,
    iron_required: int = 30,
    copper_required: int = 0,
    accept_hours: int = 24,
    deadline_hours: int = 72,
) -> Contract:
    deliver = [
        ContractDeliverGood(
            tradeSymbol=TradeSymbol.IRON_ORE.value,
            destinationSymbol=destination_symbol,
            unitsRequired=iron_required,
            unitsFulfilled=0,
        )
    ]
    if copper_required > 0:
        deliver.append(
            ContractDeliverGood(
                tradeSymbol=TradeSymbol.COPPER_ORE.value,
                destinationSymbol=destination_symbol,
                unitsRequired=copper_required,
                unitsFulfilled=0,
            )
        )
    accept_deadline = now + timedelta(hours=accept_hours)
    return Contract(
        id=contract_id,
        factionSymbol=faction_symbol,
        type=ContractType.PROCUREMENT,
        terms=ContractTerms(
            deadline=now + timedelta(hours=deadline_hours),
            payment=ContractPayment(onAccepted=on_accepted, onFulfilled=on_fulfilled),
            deliver=deliver,
        ),
        accepted=False,
        fulfilled=False,
        expiration=accept_deadline,
        deadlineToAccept=accept_deadline,
    )


async def _seed_m5_world(
    db: AsyncSurreal,
    *,
    now: datetime,
    agent_symbol: str = "TRADER",
    ship_count: int = 6,
    starting_credits: int = 100_000,
    initial_reputation: int = 0,
) -> dict[str, Any]:
    """Bootstrap deterministic universe with an under-construction jump gate and a registered agent fleet."""
    sim_settings = DefaultSimSettings(starter_system_count=2, uncharted_system_count=1)
    universe = await DefaultUniverseGenerator(sim_settings).generate(
        reset_id="reset-m5-repos",
        now=now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m5-repos",
        reset_date="2026-12-11",
        next_reset="2026-12-25T00:00:00Z",
        now=now,
        apply_ddl=False,
    )

    universe_repo = UniverseRepository(db)
    sys0 = universe.systems[0].symbol
    sys1 = universe.systems[1].symbol
    hq_wp = await universe_repo.get_waypoint_raw(f"{sys0}-A1")
    dest_wp = await universe_repo.get_waypoint_raw(f"{sys0}-A2")
    gate_ready_wp = await universe_repo.get_waypoint_raw(f"{sys0}-J1")
    gate_under_cons_wp = await universe_repo.get_waypoint_raw(f"{sys1}-J1")
    assert hq_wp is not None
    assert dest_wp is not None
    assert gate_ready_wp is not None
    assert gate_under_cons_wp is not None
    assert gate_under_cons_wp.isUnderConstruction is True

    acc_repo = AccountRepository(db)
    await acc_repo.create_account(
        account_id=f"acc-{agent_symbol.lower()}",
        email=None,
        token_jti=f"jti-{agent_symbol.lower()}",
        now=now,
    )

    ships = [
        _make_ship(
            ship_symbol=f"{agent_symbol}-{idx}",
            faction_symbol=FactionSymbol.COSMIC.value,
            waypoint=dest_wp,
            now=now,
            status=ShipNavStatus.DOCKED,
            cargo_capacity=80,
        )
        for idx in range(1, ship_count + 1)
    ]
    agent = Agent(
        accountId=f"acc-{agent_symbol.lower()}",
        symbol=agent_symbol,
        headquarters=hq_wp.symbol,
        credits=starting_credits,
        startingFaction=FactionSymbol.COSMIC.value,
        shipCount=len(ships),
    )
    agent_repo = AgentRepository(db)
    await agent_repo.create_registered_agent(
        account_id=agent.accountId,
        agent=agent,
        reset_id="reset-m5-repos",
        ships=ships,
        contract=None,
        initial_faction_reputation=initial_reputation,
        visited_systems=[sys0, sys1],
        now=now,
    )

    return {
        "agent": agent,
        "ships": ships,
        "hq_wp": hq_wp,
        "dest_wp": dest_wp,
        "gate_ready_wp": gate_ready_wp,
        "gate_under_cons_wp": gate_under_cons_wp,
    }


async def _set_ship_state(
    db: AsyncSurreal,
    ship_symbol: str,
    *,
    waypoint: Waypoint | None = None,
    status: ShipNavStatus | None = None,
    cargo: ShipCargo | None = None,
) -> None:
    ship_repo = ShipRepository(db)
    row = await ship_repo.get_ship_row(ship_symbol)
    assert row is not None
    nav = dict(row["nav"])
    if waypoint is not None:
        nav["systemSymbol"] = waypoint.systemSymbol
        nav["waypointSymbol"] = waypoint.symbol
    if status is not None:
        nav["status"] = status.value
    new_cargo = cargo.model_dump(mode="json") if cargo is not None else row["cargo"]
    await db.query(
        """
        UPDATE $ship_id SET
            nav = $nav,
            cargo = $cargo,
            version += 1;
        """,
        {
            "ship_id": record_id("ship", ship_symbol),
            "nav": nav,
            "cargo": new_cargo,
        },
    )


# ---------------------------------------------------------------------------
# 1. Full Contract Lifecycle: negotiate -> accept -> deliver -> fulfill
# ---------------------------------------------------------------------------


async def test_contract_lifecycle_negotiate_accept_deliver_fulfill_and_pagination(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify full contract lifecycle, preconditions, capping, pagination, and faction_reputation RELATE upsert."""
    t0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    ctx = await _seed_m5_world(
        surreal_db,
        now=t0,
        agent_symbol="HAULR",
        ship_count=2,
        starting_credits=100_000,
        initial_reputation=2,
    )
    dest_wp: Waypoint = ctx["dest_wp"]
    hq_wp: Waypoint = ctx["hq_wp"]

    contract_repo = ContractRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)

    # Faction reputation defaults to 0 for an unlinked faction and reads existing RELATE edge for COSMIC
    assert await contract_repo.get_faction_reputation("HAULR", FactionSymbol.COSMIC) == 2
    assert await contract_repo.get_faction_reputation("HAULR", FactionSymbol.VOID) == 0

    # Negotiate contract #1 (with hyphenated ID to exercise parameterized RecordID)
    draft_c1 = _make_contract(
        contract_id="ctr-haulr-01",
        faction_symbol="COSMIC",
        destination_symbol=dest_wp.symbol,
        now=t0,
        on_accepted=12_000,
        on_fulfilled=38_000,
        iron_required=25,
        copper_required=10,
    )
    created = await contract_repo.create_negotiated_contract_occ(
        "HAULR",
        draft_c1,
        ship_symbol="HAULR-1",
        now=t0,
    )
    assert created.id == "ctr-haulr-01"
    assert created.accepted is False
    assert created.fulfilled is False

    # Read back via get_agent_contract & list_agent_contracts; cross-agent isolation returns None
    fetched = await contract_repo.get_agent_contract("HAULR", "ctr-haulr-01")
    assert fetched == created
    assert await contract_repo.get_agent_contract("OTHER", "ctr-haulr-01") is None
    listed, total = await contract_repo.list_agent_contracts("HAULR", page=1, limit=10)
    assert total == 1
    assert listed == [created]

    # Load cargo onto HAULR-1
    loaded_cargo = add_cargo_item(ShipCargo(capacity=80, units=0, inventory=[]), IRON_ORE_GOOD, 30)
    loaded_cargo = add_cargo_item(loaded_cargo, COPPER_ORE_GOOD, 10)
    await _set_ship_state(surreal_db, "HAULR-1", cargo=loaded_cargo)

    # Delivering before accepting must fail with CONTRACT_NOT_ACCEPTED
    with pytest.raises(AppError) as not_acc_exc:
        await contract_repo.execute_deliver_occ(
            "HAULR",
            "ctr-haulr-01",
            ship_symbol="HAULR-1",
            trade_symbol=TradeSymbol.IRON_ORE,
            units=10,
            now=t0 + timedelta(minutes=1),
        )
    assert not_acc_exc.value.code == ErrorCode.CONTRACT_NOT_ACCEPTED

    # Accept contract -> accepted=True and agent.credits += 12_000
    accepted_ctr, updated_agent = await contract_repo.execute_accept_occ(
        "HAULR",
        "ctr-haulr-01",
        now=t0 + timedelta(minutes=2),
    )
    assert accepted_ctr.accepted is True
    assert accepted_ctr.fulfilled is False
    assert updated_agent.credits == 112_000

    # Double-accept must fail with CONTRACT_ALREADY_ACCEPTED without double-crediting
    with pytest.raises(AppError) as dup_acc_exc:
        await contract_repo.execute_accept_occ(
            "HAULR",
            "ctr-haulr-01",
            now=t0 + timedelta(minutes=3),
        )
    assert dup_acc_exc.value.code == ErrorCode.CONTRACT_ALREADY_ACCEPTED

    # Guard checks on deliver: IN_TRANSIT and wrong destination waypoint
    await _set_ship_state(surreal_db, "HAULR-1", status=ShipNavStatus.IN_TRANSIT)
    with pytest.raises(AppError) as transit_exc:
        await contract_repo.execute_deliver_occ(
            "HAULR",
            "ctr-haulr-01",
            ship_symbol="HAULR-1",
            trade_symbol=TradeSymbol.IRON_ORE,
            units=10,
            now=t0 + timedelta(minutes=4),
        )
    assert transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT

    await _set_ship_state(surreal_db, "HAULR-1", waypoint=hq_wp, status=ShipNavStatus.IN_ORBIT)
    with pytest.raises(AppError) as wrong_wp_exc:
        await contract_repo.execute_deliver_occ(
            "HAULR",
            "ctr-haulr-01",
            ship_symbol="HAULR-1",
            trade_symbol=TradeSymbol.IRON_ORE,
            units=10,
            now=t0 + timedelta(minutes=4),
        )
    assert wrong_wp_exc.value.code == ErrorCode.NAVIGATE_INVALID_DESTINATION

    # Move back to destination (IN_ORBIT is allowed since nav.status != 'IN_TRANSIT')
    await _set_ship_state(surreal_db, "HAULR-1", waypoint=dest_wp, status=ShipNavStatus.IN_ORBIT)

    # Partial delivery of 15 IRON_ORE, then over-delivery of 15 IRON_ORE (caps at 25 required, deducting only 10!)
    ctr_after_d1, cargo_after_d1 = await contract_repo.execute_deliver_occ(
        "HAULR",
        "ctr-haulr-01",
        ship_symbol="HAULR-1",
        trade_symbol=TradeSymbol.IRON_ORE,
        units=15,
        now=t0 + timedelta(minutes=5),
    )
    assert ctr_after_d1.terms.deliver is not None
    assert ctr_after_d1.terms.deliver[0].unitsFulfilled == 15
    assert cargo_after_d1.units == 25  # 15 IRON_ORE + 10 COPPER_ORE remaining

    ctr_after_d2, cargo_after_d2 = await contract_repo.execute_deliver_occ(
        "HAULR",
        "ctr-haulr-01",
        ship_symbol="HAULR-1",
        trade_symbol=TradeSymbol.IRON_ORE,
        units=15,
        now=t0 + timedelta(minutes=6),
    )
    assert ctr_after_d2.terms.deliver is not None
    assert ctr_after_d2.terms.deliver[0].unitsFulfilled == 25
    # Only 10 IRON_ORE were needed to reach 25, so 5 IRON_ORE + 10 COPPER_ORE remain in ship cargo!
    assert cargo_after_d2.units == 15

    # Fulfilling before COPPER_ORE is delivered must fail
    with pytest.raises(AppError) as early_fulfill_exc:
        await contract_repo.execute_fulfill_occ(
            "HAULR",
            "ctr-haulr-01",
            new_reputation=12,
            now=t0 + timedelta(minutes=7),
        )
    assert early_fulfill_exc.value.code == ErrorCode.VALIDATION_ERROR

    # Deliver remaining 10 COPPER_ORE while DOCKED
    await _set_ship_state(surreal_db, "HAULR-1", status=ShipNavStatus.DOCKED)
    ctr_after_d3, cargo_after_d3 = await contract_repo.execute_deliver_occ(
        "HAULR",
        "ctr-haulr-01",
        ship_symbol="HAULR-1",
        trade_symbol=TradeSymbol.COPPER_ORE,
        units=10,
        now=t0 + timedelta(minutes=8),
    )
    assert ctr_after_d3.terms.deliver is not None
    assert ctr_after_d3.terms.deliver[1].unitsFulfilled == 10
    assert cargo_after_d3.units == 5

    # Fulfill contract -> fulfilled=True, credits += 38_000 (total 150_000), reputation upserted to 12
    fulfilled_ctr, final_agent = await contract_repo.execute_fulfill_occ(
        "HAULR",
        "ctr-haulr-01",
        new_reputation=12,
        now=t0 + timedelta(minutes=9),
    )
    assert fulfilled_ctr.fulfilled is True
    assert final_agent.credits == 150_000
    assert await contract_repo.get_faction_reputation("HAULR", "COSMIC") == 12

    # Ensure no duplicate faction_reputation edges were created
    factions_page, factions_total = await agent_repo.list_my_factions("HAULR", page=1, limit=10)
    assert factions_total == 1
    assert factions_page == [{"symbol": "COSMIC", "reputation": 12}]

    # Double-fulfill must fail with CONTRACT_ALREADY_FULFILLED
    with pytest.raises(AppError) as dup_fulfill_exc:
        await contract_repo.execute_fulfill_occ(
            "HAULR",
            "ctr-haulr-01",
            new_reputation=20,
            now=t0 + timedelta(minutes=10),
        )
    assert dup_fulfill_exc.value.code == ErrorCode.CONTRACT_ALREADY_FULFILLED

    # Now that ctr-haulr-01 is fulfilled, negotiating a second contract for VOID faction succeeds
    draft_c2 = _make_contract(
        contract_id="ctr-haulr-02",
        faction_symbol="VOID",
        destination_symbol=dest_wp.symbol,
        now=t0 + timedelta(minutes=15),
        on_accepted=5_000,
        on_fulfilled=15_000,
        iron_required=5,
    )
    created_c2 = await contract_repo.create_negotiated_contract_occ(
        "HAULR",
        draft_c2,
        now=t0 + timedelta(minutes=15),
    )
    assert created_c2.id == "ctr-haulr-02"

    # Paginate contracts (limit=1 across 2 pages)
    p1, tot1 = await contract_repo.list_agent_contracts("HAULR", page=1, limit=1)
    p2, tot2 = await contract_repo.list_agent_contracts("HAULR", page=2, limit=1)
    assert tot1 == 2 and tot2 == 2
    assert [c.id for c in p1] == ["ctr-haulr-01"]
    assert [c.id for c in p2] == ["ctr-haulr-02"]

    # Accept, deliver remaining 5 IRON_ORE, and fulfill ctr-haulr-02 -> creates new RELATE edge for VOID!
    await contract_repo.execute_accept_occ("HAULR", "ctr-haulr-02", now=t0 + timedelta(minutes=16))
    await contract_repo.execute_deliver_occ(
        "HAULR",
        "ctr-haulr-02",
        ship_symbol="HAULR-1",
        trade_symbol=TradeSymbol.IRON_ORE,
        units=5,
        now=t0 + timedelta(minutes=17),
    )
    await contract_repo.execute_fulfill_occ(
        "HAULR",
        "ctr-haulr-02",
        new_reputation=7,
        now=t0 + timedelta(minutes=18),
    )
    assert await contract_repo.get_faction_reputation("HAULR", "VOID") == 7
    factions_page2, factions_total2 = await agent_repo.list_my_factions("HAULR", page=1, limit=10)
    assert factions_total2 == 2
    assert factions_page2 == [
        {"symbol": "COSMIC", "reputation": 12},
        {"symbol": "VOID", "reputation": 7},
    ]


# ---------------------------------------------------------------------------
# 2. 1-Contract Limit & Concurrent Negotiation Race
# ---------------------------------------------------------------------------


async def test_one_contract_limit_and_concurrent_negotiate_occ(
    surreal_db: AsyncSurreal,
) -> None:
    """Enforce max 1 active/unfulfilled/non-expired contract per agent, including concurrent asyncio.gather races."""
    t0 = datetime(2026, 12, 11, 11, 0, 0, tzinfo=UTC)
    ctx = await _seed_m5_world(surreal_db, now=t0, agent_symbol="LIMITA", ship_count=4)
    dest_wp: Waypoint = ctx["dest_wp"]
    contract_repo = ContractRepository(surreal_db)

    # 4 concurrent negotiation attempts at t0 -> exactly 1 succeeds, 3 fail with CONTRACT_LIMIT_REACHED
    candidates = [
        _make_contract(
            contract_id=f"ctr-race-{idx}",
            destination_symbol=dest_wp.symbol,
            now=t0,
            accept_hours=2,
            deadline_hours=10,
        )
        for idx in range(1, 5)
    ]
    outcomes = await asyncio.gather(
        *(
            contract_repo.create_negotiated_contract_occ(
                "LIMITA",
                candidates[i],
                ship_symbol=f"LIMITA-{i + 1}",
                now=t0,
            )
            for i in range(4)
        ),
        return_exceptions=True,
    )
    winners = [o for o in outcomes if isinstance(o, Contract)]
    limit_errors = [
        o
        for o in outcomes
        if isinstance(o, AppError) and o.code == ErrorCode.CONTRACT_LIMIT_REACHED
    ]
    assert len(winners) == 1, f"Expected 1 winner, got {outcomes!r}"
    assert len(limit_errors) == 3

    # While unaccepted and before deadlineToAccept (t0 + 1h < t0 + 2h), negotiating another fails
    with pytest.raises(AppError) as active_offer_exc:
        await contract_repo.create_negotiated_contract_occ(
            "LIMITA",
            _make_contract(
                contract_id="ctr-blocked-offer",
                destination_symbol=dest_wp.symbol,
                now=t0 + timedelta(hours=1),
            ),
            now=t0 + timedelta(hours=1),
        )
    assert active_offer_exc.value.code == ErrorCode.CONTRACT_LIMIT_REACHED

    # After deadlineToAccept passes without acceptance (t0 + 3h > t0 + 2h):
    # 1) Accepting the expired offer fails with CONTRACT_EXPIRED
    with pytest.raises(AppError) as exp_accept_exc:
        await contract_repo.execute_accept_occ(
            "LIMITA",
            winners[0].id,
            now=t0 + timedelta(hours=3),
        )
    assert exp_accept_exc.value.code == ErrorCode.CONTRACT_EXPIRED

    # 2) Negotiating a fresh contract now succeeds!
    t_fresh = t0 + timedelta(hours=3)
    fresh = await contract_repo.create_negotiated_contract_occ(
        "LIMITA",
        _make_contract(
            contract_id="ctr-after-offer-expiry",
            destination_symbol=dest_wp.symbol,
            now=t_fresh,
            accept_hours=2,
            deadline_hours=6,
        ),
        now=t_fresh,
    )
    assert fresh.id == "ctr-after-offer-expiry"

    # Accept fresh contract -> while accepted & terms.deadline > now, negotiating a 3rd fails
    await contract_repo.execute_accept_occ("LIMITA", fresh.id, now=t_fresh + timedelta(minutes=5))
    with pytest.raises(AppError) as active_accepted_exc:
        await contract_repo.create_negotiated_contract_occ(
            "LIMITA",
            _make_contract(
                contract_id="ctr-blocked-accepted",
                destination_symbol=dest_wp.symbol,
                now=t_fresh + timedelta(hours=1),
            ),
            now=t_fresh + timedelta(hours=1),
        )
    assert active_accepted_exc.value.code == ErrorCode.CONTRACT_LIMIT_REACHED


# ---------------------------------------------------------------------------
# 3. Expired Contract Clawback Allowing Negative Credits
# ---------------------------------------------------------------------------


async def test_expired_contract_clawback_allows_negative_credits_and_is_idempotent(
    surreal_db: AsyncSurreal,
) -> None:
    """Reclaim payment.onAccepted on expired accepted unfulfilled contracts, allowing negative credits."""
    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    ctx = await _seed_m5_world(
        surreal_db,
        now=t0,
        agent_symbol="DEBTOR",
        ship_count=2,
        starting_credits=5_000,
        initial_reputation=3,
    )
    dest_wp: Waypoint = ctx["dest_wp"]
    contract_repo = ContractRepository(surreal_db)

    ctr = _make_contract(
        contract_id="ctr-debtor-01",
        faction_symbol="COSMIC",
        destination_symbol=dest_wp.symbol,
        now=t0,
        on_accepted=25_000,
        on_fulfilled=60_000,
        iron_required=20,
        accept_hours=2,
        deadline_hours=4,
    )
    await contract_repo.create_negotiated_contract_occ("DEBTOR", ctr, now=t0)
    _, agent_after_accept = await contract_repo.execute_accept_occ(
        "DEBTOR",
        "ctr-debtor-01",
        now=t0 + timedelta(minutes=10),
    )
    assert agent_after_accept.credits == 30_000

    # Agent spends 26_000 credits elsewhere (e.g. buying modules/fuel), leaving only 4_000 credits
    await surreal_db.query(
        "UPDATE $agent_id SET credits = 4000, version += 1;",
        {"agent_id": record_id("agent", "DEBTOR")},
    )

    # Calling reclaim BEFORE deadline (t0 + 2h < t0 + 4h) is a no-op
    _, agent_before_exp = await contract_repo.reclaim_expired_contract_occ(
        "DEBTOR",
        "ctr-debtor-01",
        reputation_penalty=6,
        now=t0 + timedelta(hours=2),
    )
    assert agent_before_exp.credits == 4_000
    assert await contract_repo.get_faction_reputation("DEBTOR", "COSMIC") == 3

    # Advance past terms.deadline (t0 + 5h > t0 + 4h) and run 4 concurrent reclaim calls!
    # Exactly ONE clawback must happen: 4_000 - 25_000 = -21_000 credits, reputation 3 - 6 = -3!
    t_expired = t0 + timedelta(hours=5)
    reclaim_results = await asyncio.gather(
        *(
            contract_repo.reclaim_expired_contract_occ(
                "DEBTOR",
                "ctr-debtor-01",
                reputation_penalty=6,
                now=t_expired,
            )
            for _ in range(4)
        )
    )
    for _, ag in reclaim_results:
        assert ag.credits == -21_000

    persisted_agent = await AgentRepository(surreal_db).get_agent("DEBTOR")
    assert persisted_agent is not None
    assert persisted_agent.credits == -21_000
    assert await contract_repo.get_faction_reputation("DEBTOR", "COSMIC") == -3

    rec = await contract_repo.get_agent_contract_record("DEBTOR", "ctr-debtor-01")
    assert rec is not None and rec.revoked is True

    # Delivering or fulfilling the expired/revoked contract must fail with CONTRACT_EXPIRED
    cargo = add_cargo_item(ShipCargo(capacity=80, units=0, inventory=[]), IRON_ORE_GOOD, 20)
    await _set_ship_state(surreal_db, "DEBTOR-1", cargo=cargo)
    with pytest.raises(AppError) as deliv_exp_exc:
        await contract_repo.execute_deliver_occ(
            "DEBTOR",
            "ctr-debtor-01",
            ship_symbol="DEBTOR-1",
            trade_symbol=TradeSymbol.IRON_ORE,
            units=20,
            now=t_expired,
        )
    assert deliv_exp_exc.value.code == ErrorCode.CONTRACT_EXPIRED

    with pytest.raises(AppError) as fulf_exp_exc:
        await contract_repo.execute_fulfill_occ(
            "DEBTOR",
            "ctr-debtor-01",
            new_reputation=5,
            now=t_expired,
        )
    assert fulf_exp_exc.value.code == ErrorCode.CONTRACT_EXPIRED

    # Negotiating a new contract after expiry/clawback succeeds
    replacement = await contract_repo.create_negotiated_contract_occ(
        "DEBTOR",
        _make_contract(
            contract_id="ctr-debtor-02",
            destination_symbol=dest_wp.symbol,
            now=t_expired,
        ),
        now=t_expired,
    )
    assert replacement.id == "ctr-debtor-02"


# ---------------------------------------------------------------------------
# 4. Concurrent Contract Deliveries (`asyncio.gather` OCC)
# ---------------------------------------------------------------------------


async def test_concurrent_contract_deliver_occ_caps_and_prevents_double_spend(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify multi-ship concurrent contract delivery caps at unitsRequired and conserves exact ship cargo."""
    t0 = datetime(2026, 12, 11, 13, 0, 0, tzinfo=UTC)
    ctx = await _seed_m5_world(surreal_db, now=t0, agent_symbol="FLEETD", ship_count=5)
    dest_wp: Waypoint = ctx["dest_wp"]
    contract_repo = ContractRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # Contract requires 70 IRON_ORE; 5 ships each hold 25 IRON_ORE and race to deliver 25 concurrently!
    ctr = _make_contract(
        contract_id="ctr-concurrent-deliver",
        destination_symbol=dest_wp.symbol,
        now=t0,
        iron_required=70,
    )
    await contract_repo.create_negotiated_contract_occ("FLEETD", ctr, now=t0)
    await contract_repo.execute_accept_occ("FLEETD", ctr.id, now=t0 + timedelta(seconds=1))

    for idx in range(1, 6):
        c = add_cargo_item(ShipCargo(capacity=80, units=0, inventory=[]), IRON_ORE_GOOD, 25)
        await _set_ship_state(surreal_db, f"FLEETD-{idx}", cargo=c)

    t_deliver = t0 + timedelta(seconds=10)
    outcomes = await asyncio.gather(
        *(
            contract_repo.execute_deliver_occ(
                "FLEETD",
                ctr.id,
                ship_symbol=f"FLEETD-{idx}",
                trade_symbol=TradeSymbol.IRON_ORE,
                units=25,
                now=t_deliver,
            )
            for idx in range(1, 6)
        ),
        return_exceptions=True,
    )

    successes = [o for o in outcomes if isinstance(o, tuple)]
    already_fulfilled_errors = [
        o for o in outcomes if isinstance(o, AppError) and o.code == ErrorCode.VALIDATION_ERROR
    ]
    # 25 + 25 + 20 = 70 across 3 ships; remaining 2 ships see 70/70 fulfilled and fail cleanly
    assert len(successes) == 3, f"Expected 3 delivery winners (25+25+20=70), got {outcomes!r}"
    assert len(already_fulfilled_errors) == 2

    final_ctr = await contract_repo.get_agent_contract("FLEETD", ctr.id)
    assert final_ctr is not None and final_ctr.terms.deliver is not None
    assert final_ctr.terms.deliver[0].unitsFulfilled == 70

    # Verify exact conservation of cargo across all 5 ships (initial 5 * 25 = 125 -> remaining 55)
    remaining_by_ship: dict[str, int] = {}
    for idx in range(1, 6):
        sym = f"FLEETD-{idx}"
        ship = await ship_repo.get_ship(sym, now=t_deliver)
        assert ship is not None
        remaining_by_ship[sym] = ship.cargo.units
    assert sorted(remaining_by_ship.values()) == [0, 0, 5, 25, 25]
    assert sum(remaining_by_ship.values()) == 55

    # Also test same-ship concurrent delivery double-spend protection on a second contract
    untouched_ship = next(sym for sym, units in remaining_by_ship.items() if units == 25)
    await contract_repo.execute_fulfill_occ(
        "FLEETD",
        ctr.id,
        new_reputation=5,
        now=t_deliver + timedelta(seconds=1),
    )
    ctr2 = _make_contract(
        contract_id="ctr-sameship-race",
        destination_symbol=dest_wp.symbol,
        now=t_deliver + timedelta(seconds=2),
        iron_required=100,
    )
    await contract_repo.create_negotiated_contract_occ(
        "FLEETD",
        ctr2,
        now=t_deliver + timedelta(seconds=2),
    )
    await contract_repo.execute_accept_occ(
        "FLEETD",
        ctr2.id,
        now=t_deliver + timedelta(seconds=3),
    )
    # `untouched_ship` has 25 IRON_ORE; fire 3 concurrent requests to deliver 20 IRON_ORE from it
    same_ship_outcomes = await asyncio.gather(
        *(
            contract_repo.execute_deliver_occ(
                "FLEETD",
                ctr2.id,
                ship_symbol=untouched_ship,
                trade_symbol=TradeSymbol.IRON_ORE,
                units=20,
                now=t_deliver + timedelta(seconds=5),
            )
            for _ in range(3)
        ),
        return_exceptions=True,
    )
    same_ship_wins = [o for o in same_ship_outcomes if isinstance(o, tuple)]
    missing_cargo_errs = [
        o
        for o in same_ship_outcomes
        if isinstance(o, AppError) and o.code == ErrorCode.SHIP_CARGO_MISSING
    ]
    assert len(same_ship_wins) == 1
    assert len(missing_cargo_errs) == 2
    final_untouched = await ship_repo.get_ship(untouched_ship, now=t_deliver + timedelta(seconds=5))
    assert final_untouched is not None and final_untouched.cargo.units == 5


# ---------------------------------------------------------------------------
# 5. Concurrent Construction Supply OCC & JUMP_GATE Unlock
# ---------------------------------------------------------------------------


async def test_concurrent_construction_supply_occ_and_jump_gate_unlock(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify atomic concurrent construction/supply OCC, capping, UNDER_CONSTRUCTION trait removal, and JUMP_GATE unlock."""
    t0 = datetime(2026, 12, 11, 14, 0, 0, tzinfo=UTC)
    ctx = await _seed_m5_world(
        surreal_db,
        now=t0,
        agent_symbol="BUILDR",
        ship_count=6,
        starting_credits=250_000,
    )
    gate_wp: Waypoint = ctx["gate_under_cons_wp"]
    ready_gate_wp: Waypoint = ctx["gate_ready_wp"]
    hq_wp: Waypoint = ctx["hq_wp"]

    universe_repo = UniverseRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # Set deterministic smaller construction thresholds on gate_wp (100 FAB_MATS, 30 QUANTUM_STABILIZERS)
    await surreal_db.query(
        """
        UPDATE $cid SET
            materials = $materials,
            is_complete = false,
            version = 1;
        """,
        {
            "cid": record_id("construction", gate_wp.symbol),
            "materials": [
                ConstructionMaterial(
                    tradeSymbol=TradeSymbol.FAB_MATS,
                    required=100,
                    fulfilled=0,
                ).model_dump(mode="json"),
                ConstructionMaterial(
                    tradeSymbol=TradeSymbol.QUANTUM_STABILIZERS,
                    required=30,
                    fulfilled=0,
                ).model_dump(mode="json"),
            ],
        },
    )

    # Position all 6 ships at gate_wp in orbit, and verify jumping BEFORE completion fails with JUMP_GATE_UNDER_CONSTRUCTION
    for idx in range(1, 7):
        await _set_ship_state(
            surreal_db,
            f"BUILDR-{idx}",
            waypoint=gate_wp,
            status=ShipNavStatus.IN_ORBIT,
        )

    nav_service = FleetNavService(
        surreal_db,
        navigation=DefaultNavigationSimulator(),
        market=DefaultMarketSimulator(),
    )
    with pytest.raises(AppError) as locked_jump_exc:
        await nav_service.jump_ship("BUILDR", "BUILDR-1", ready_gate_wp.symbol, now=t0)
    assert locked_jump_exc.value.code == ErrorCode.JUMP_GATE_UNDER_CONSTRUCTION

    # Precondition checks: wrong waypoint & IN_TRANSIT
    c_fab = add_cargo_item(ShipCargo(capacity=80, units=0, inventory=[]), FAB_MATS_GOOD, 40)
    await _set_ship_state(
        surreal_db,
        "BUILDR-1",
        waypoint=hq_wp,
        status=ShipNavStatus.DOCKED,
        cargo=c_fab,
    )
    with pytest.raises(AppError) as wrong_wp_exc:
        await universe_repo.execute_construction_supply_occ(
            gate_wp.symbol,
            ship_symbol="BUILDR-1",
            trade_symbol=TradeSymbol.FAB_MATS,
            units=10,
            agent_symbol="BUILDR",
        )
    assert wrong_wp_exc.value.code == ErrorCode.NAVIGATE_INVALID_DESTINATION

    await _set_ship_state(
        surreal_db,
        "BUILDR-1",
        waypoint=gate_wp,
        status=ShipNavStatus.IN_TRANSIT,
    )
    with pytest.raises(AppError) as transit_exc:
        await universe_repo.execute_construction_supply_occ(
            gate_wp.symbol,
            ship_symbol="BUILDR-1",
            trade_symbol=TradeSymbol.FAB_MATS,
            units=10,
            agent_symbol="BUILDR",
        )
    assert transit_exc.value.code == ErrorCode.SHIP_IN_TRANSIT

    # Phase 1: 5 ships (BUILDR-1..5) at gate_wp each carry 35 FAB_MATS and race to supply 35 concurrently!
    # Required is 100 -> 3 ships succeed (35 + 35 + 30 = 100), 2 ships get VALIDATION_ERROR and keep all 35 cargo!
    for idx in range(1, 6):
        cargo_i = add_cargo_item(ShipCargo(capacity=80, units=0, inventory=[]), FAB_MATS_GOOD, 35)
        await _set_ship_state(
            surreal_db,
            f"BUILDR-{idx}",
            waypoint=gate_wp,
            status=ShipNavStatus.DOCKED if idx % 2 == 0 else ShipNavStatus.IN_ORBIT,
            cargo=cargo_i,
        )

    fab_outcomes = await asyncio.gather(
        *(
            universe_repo.execute_construction_supply_occ(
                gate_wp.symbol,
                ship_symbol=f"BUILDR-{idx}",
                trade_symbol=TradeSymbol.FAB_MATS,
                units=35,
                agent_symbol="BUILDR",
            )
            for idx in range(1, 6)
        ),
        return_exceptions=True,
    )
    fab_wins = [o for o in fab_outcomes if isinstance(o, tuple)]
    fab_errs = [
        o for o in fab_outcomes if isinstance(o, AppError) and o.code == ErrorCode.VALIDATION_ERROR
    ]
    assert len(fab_wins) == 3, f"Expected 3 FAB_MATS supply winners, got {fab_outcomes!r}"
    assert len(fab_errs) == 2

    mid_cons = await universe_repo.get_construction(gate_wp.symbol)
    mid_wp = await universe_repo.get_waypoint_raw(gate_wp.symbol)
    assert mid_cons is not None and mid_cons.isComplete is False
    assert mid_cons.materials[0].fulfilled == 100
    assert mid_cons.materials[1].fulfilled == 0
    assert mid_wp is not None and mid_wp.isUnderConstruction is True
    assert WaypointTraitSymbol.UNDER_CONSTRUCTION in {t.symbol for t in mid_wp.traits}

    fab_remaining = []
    for idx in range(1, 6):
        s = await ship_repo.get_ship(f"BUILDR-{idx}", now=t0)
        assert s is not None
        fab_remaining.append(s.cargo.units)
    assert sorted(fab_remaining) == [0, 0, 5, 35, 35]
    assert sum(fab_remaining) == 75  # 5 * 35 - 100 == 75 conserved!

    # Phase 2: 3 ships (BUILDR-4..6) each carry 20 QUANTUM_STABILIZERS and race to supply 20 concurrently!
    # Required is 30 -> 2 ships succeed (20 + 10 = 30), completing the construction and unlocking the JUMP_GATE!
    for idx in range(4, 7):
        q_cargo = add_cargo_item(
            ShipCargo(capacity=80, units=0, inventory=[]),
            QUANTUM_STABILIZERS_GOOD,
            20,
        )
        await _set_ship_state(
            surreal_db,
            f"BUILDR-{idx}",
            waypoint=gate_wp,
            status=ShipNavStatus.IN_ORBIT,
            cargo=q_cargo,
        )

    qs_outcomes = await asyncio.gather(
        *(
            universe_repo.execute_construction_supply_occ(
                gate_wp.symbol,
                ship_symbol=f"BUILDR-{idx}",
                trade_symbol=TradeSymbol.QUANTUM_STABILIZERS,
                units=20,
                agent_symbol="BUILDR",
            )
            for idx in range(4, 7)
        ),
        return_exceptions=True,
    )
    qs_wins = [o for o in qs_outcomes if isinstance(o, tuple)]
    qs_errs = [
        o for o in qs_outcomes if isinstance(o, AppError) and o.code == ErrorCode.VALIDATION_ERROR
    ]
    assert len(qs_wins) == 2, f"Expected 2 QUANTUM_STABILIZERS supply winners, got {qs_outcomes!r}"
    assert len(qs_errs) == 1

    # Verify construction is complete and waypoint is unlocked with UNDER_CONSTRUCTION removed!
    done_cons = await universe_repo.get_construction(gate_wp.symbol)
    done_wp = await universe_repo.get_waypoint_raw(gate_wp.symbol)
    assert done_cons is not None
    assert done_cons.isComplete is True
    assert [m.fulfilled for m in done_cons.materials] == [100, 30]

    assert done_wp is not None
    assert done_wp.isUnderConstruction is False
    trait_symbols = {t.symbol for t in done_wp.traits}
    assert WaypointTraitSymbol.UNDER_CONSTRUCTION not in trait_symbols
    assert WaypointTraitSymbol.MARKETPLACE in trait_symbols

    qs_remaining = []
    for idx in range(4, 7):
        s = await ship_repo.get_ship(f"BUILDR-{idx}", now=t0)
        assert s is not None
        qs_remaining.append(s.cargo.units)
    assert sorted(qs_remaining) == [0, 10, 20]
    assert sum(qs_remaining) == 30  # 3 * 20 - 30 == 30 conserved!

    # Now jumping from the newly completed JUMP_GATE succeeds!
    jump_res = await nav_service.jump_ship(
        "BUILDR",
        "BUILDR-6",
        ready_gate_wp.symbol,
        now=t0 + timedelta(seconds=30),
    )
    assert jump_res.nav.waypointSymbol == ready_gate_wp.symbol
    assert jump_res.nav.status == ShipNavStatus.IN_ORBIT


# ---------------------------------------------------------------------------
# 6. Layer Dependency Boundary Verification
# ---------------------------------------------------------------------------


def test_m5_repositories_respect_db_layer_boundaries() -> None:
    """Ensure `contract_repo.py` and `universe_repo.py` do not import forbidden upper/sim layers."""
    repo_root = Path(__file__).resolve().parents[1] / "src" / "forktraders" / "db" / "repositories"
    forbidden = ("fastapi", "forktraders.api", "forktraders.services", "forktraders.sim")

    for filename in ("contract_repo.py", "universe_repo.py"):
        target = repo_root / filename
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for mod in modules:
                for prefix in forbidden:
                    assert not (mod == prefix or mod.startswith(f"{prefix}.")), (
                        f"Forbidden import {mod!r} in {filename}"
                    )
