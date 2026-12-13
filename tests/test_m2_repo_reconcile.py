"""Tests for M2 Block B: ShipRepository OCC mutations and lazy reconciliation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from surrealdb import AsyncSurreal

from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories import (
    AccountRepository,
    AgentRepository,
    JumpAntimatterPurchase,
    OCCConflictError,
    ShipRepository,
    UniverseRepository,
    all_rows,
)
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import Agent
from forktraders.schemas.enums import (
    ActivityLevel,
    FactionSymbol,
    MarketTradeType,
    MarketTransactionType,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    ShipType,
    SupplyLevel,
    TradeSymbol,
    WaypointType,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipFuelConsumed,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
)
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import MarketTradeGood
from forktraders.services.reconciliation import (
    active_cooldown_or_none,
    compute_cooldown,
    reconcile_ship_arrival,
    reconcile_ships_arrival,
    refresh_cooldown,
)
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.onboarding import DefaultOnboardingSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator


async def _seed_world_and_agent(
    db: AsyncSurreal,
    *,
    agent_symbol: str = "PILOT",
    now: datetime,
) -> dict[str, Any]:
    """Bootstrap a small deterministic default universe and register an agent."""
    settings = DefaultSimSettings(seed=42, system_count=3)
    universe = await DefaultUniverseGenerator(settings).generate(
        reset_id="reset-m2-test",
        now=now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m2-test",
        reset_date="2026-12-01",
        next_reset="2026-12-15T00:00:00Z",
        now=now,
        apply_ddl=False,
    )

    account_repo = AccountRepository(db)
    agent_repo = AgentRepository(db)
    universe_repo = UniverseRepository(db)

    account = await account_repo.create_account(email=f"{agent_symbol.lower()}@example.com", now=now)
    faction = await universe_repo.get_faction(FactionSymbol.COSMIC.value)
    assert faction is not None
    faction_wps = await universe_repo.list_faction_waypoints(FactionSymbol.COSMIC.value)

    onboarding = DefaultOnboardingSimulator(settings)
    plan = await onboarding.plan_agent_onboarding(
        agent_symbol=agent_symbol,
        faction=faction,
        faction_waypoints=faction_wps,
        ship_templates=universe.ship_templates,
        now=now,
    )

    hq_wp = await universe_repo.get_waypoint_raw(plan.headquarters_waypoint_symbol)
    assert hq_wp is not None
    route_wp = ShipNavRouteWaypoint(
        symbol=hq_wp.symbol,
        type=hq_wp.type,
        systemSymbol=hq_wp.systemSymbol,
        x=hq_wp.x,
        y=hq_wp.y,
    )

    ships: list[Ship] = []
    for idx, spec in enumerate(plan.starting_ships, start=1):
        tmpl = spec.template
        ship_symbol = f"{agent_symbol}-{idx}"
        ships.append(
            Ship(
                symbol=ship_symbol,
                registration={
                    "name": ship_symbol,
                    "factionSymbol": faction.symbol.value,
                    "role": spec.role,
                },
                nav=ShipNav(
                    systemSymbol=hq_wp.systemSymbol,
                    waypointSymbol=hq_wp.symbol,
                    route=ShipNavRoute(
                        destination=route_wp,
                        origin=route_wp,
                        departureTime=now,
                        arrival=now,
                    ),
                    status=ShipNavStatus.DOCKED,
                    flightMode=ShipNavFlightMode.CRUISE,
                ),
                crew={
                    "current": tmpl.crew.required,
                    "required": tmpl.crew.required,
                    "capacity": tmpl.crew.capacity,
                    "rotation": "STRICT",
                    "morale": 100,
                    "wages": 0,
                },
                frame=tmpl.frame,
                reactor=tmpl.reactor,
                engine=tmpl.engine,
                modules=tmpl.modules,
                mounts=tmpl.mounts,
                cargo={"capacity": 40, "units": 0, "inventory": []},
                fuel={"current": tmpl.frame.fuelCapacity, "capacity": tmpl.frame.fuelCapacity},
                cooldown=Cooldown(
                    shipSymbol=ship_symbol,
                    totalSeconds=0,
                    remainingSeconds=0,
                    expiration=None,
                ),
            )
        )

    agent = Agent(
        accountId=account["id"],
        symbol=agent_symbol,
        headquarters=hq_wp.symbol,
        credits=plan.starting_credits,
        startingFaction=faction.symbol.value,
        shipCount=len(ships),
    )

    await agent_repo.create_registered_agent(
        account_id=account["id"],
        agent=agent,
        reset_id="reset-m2-test",
        ships=ships,
        contract=None,
        initial_faction_reputation=plan.initial_faction_reputation,
        visited_systems=[hq_wp.systemSymbol],
        now=now,
    )

    return {
        "universe": universe,
        "agent": agent,
        "ships": ships,
        "hq_wp": hq_wp,
    }


async def test_list_and_get_agent_ships_pagination(surreal_db: AsyncSurreal) -> None:
    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_world_and_agent(surreal_db, agent_symbol="ALPHA", now=now)
    ship_repo = ShipRepository(surreal_db)

    page1, total1 = await ship_repo.list_agent_ships("ALPHA", page=1, limit=1, now=now)
    page2, total2 = await ship_repo.list_agent_ships("ALPHA", page=2, limit=1, now=now)

    assert total1 == len(seeded["ships"])
    assert total2 == len(seeded["ships"])
    assert len(page1) == 1
    assert page1[0].symbol == "ALPHA-1"
    if total1 >= 2:
        assert len(page2) == 1
        assert page2[0].symbol == "ALPHA-2"

    fetched = await ship_repo.get_ship("ALPHA-1", now=now)
    assert fetched is not None
    assert fetched.symbol == "ALPHA-1"

    owned = await ship_repo.get_agent_ship("ALPHA", "ALPHA-1", now=now)
    assert owned is not None
    assert await ship_repo.get_agent_ship("OTHER", "ALPHA-1", now=now) is None


async def test_update_nav_transit_and_flight_mode_occ_conflicts(
    surreal_db: AsyncSurreal,
) -> None:
    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_world_and_agent(surreal_db, agent_symbol="NAVIGATOR", now=now)
    ship_repo = ShipRepository(surreal_db)
    universe_repo = UniverseRepository(surreal_db)

    rec = await ship_repo.get_agent_ship_record("NAVIGATOR", "NAVIGATOR-1", now=now)
    assert rec is not None
    assert rec.version == 1
    assert rec.ship.nav.status == ShipNavStatus.DOCKED

    # 1. Dock -> Orbit with OCC
    orbit_nav = rec.ship.nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT})
    rec2 = await ship_repo.update_ship_nav_occ(
        "NAVIGATOR-1",
        expected_version=rec.version,
        new_nav=orbit_nav,
        expected_status=ShipNavStatus.DOCKED,
        now=now,
    )
    assert rec2.version == 2
    assert rec2.ship.nav.status == ShipNavStatus.IN_ORBIT

    # Stale version must raise OCCConflictError
    with pytest.raises(OCCConflictError):
        await ship_repo.update_ship_nav_occ(
            "NAVIGATOR-1",
            expected_version=1,
            new_nav=orbit_nav,
            now=now,
        )

    # 2. Concurrent apply_transit_occ: exactly 1 succeeds, 1 raises OCCConflictError
    wps = await universe_repo.list_system_waypoints_raw(seeded["hq_wp"].systemSymbol)
    dest_wp = next(w for w in wps if w.symbol != seeded["hq_wp"].symbol)
    arrival = now + timedelta(seconds=120)
    transit_nav = ShipNav(
        systemSymbol=dest_wp.systemSymbol,
        waypointSymbol=dest_wp.symbol,
        route=ShipNavRoute(
            origin=rec2.ship.nav.route.destination,
            destination=ShipNavRouteWaypoint(
                symbol=dest_wp.symbol,
                type=dest_wp.type,
                systemSymbol=dest_wp.systemSymbol,
                x=dest_wp.x,
                y=dest_wp.y,
            ),
            departureTime=now,
            arrival=arrival,
        ),
        status=ShipNavStatus.IN_TRANSIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    new_fuel = rec2.ship.fuel.model_copy(
        update={
            "current": rec2.ship.fuel.current - 25,
            "consumed": ShipFuelConsumed(amount=25, timestamp=now),
        }
    )

    results = await asyncio.gather(
        ship_repo.apply_transit_occ(
            "NAVIGATOR-1",
            expected_version=rec2.version,
            new_nav=transit_nav,
            new_fuel=new_fuel,
            fuel_consumed=25,
            now=now,
        ),
        ship_repo.apply_transit_occ(
            "NAVIGATOR-1",
            expected_version=rec2.version,
            new_nav=transit_nav,
            new_fuel=new_fuel,
            fuel_consumed=25,
            now=now,
        ),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, BaseException)]
    conflicts = [r for r in results if isinstance(r, OCCConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    in_transit = successes[0]
    assert in_transit.version == 3
    assert in_transit.ship.nav.status == ShipNavStatus.IN_TRANSIT
    assert in_transit.ship.fuel.current == rec2.ship.fuel.current - 25

    # 3. Mid-transit flight mode update (CRUISE -> BURN) with additional fuel
    faster_arrival = now + timedelta(seconds=60)
    burn_nav = in_transit.ship.nav.model_copy(
        update={
            "flightMode": ShipNavFlightMode.BURN,
            "route": in_transit.ship.nav.route.model_copy(update={"arrival": faster_arrival}),
        }
    )
    burn_fuel = in_transit.ship.fuel.model_copy(
        update={
            "current": in_transit.ship.fuel.current - 10,
            "consumed": ShipFuelConsumed(amount=10, timestamp=now + timedelta(seconds=5)),
        }
    )
    updated_mode = await ship_repo.update_flight_mode_occ(
        "NAVIGATOR-1",
        expected_version=in_transit.version,
        new_nav=burn_nav,
        new_fuel=burn_fuel,
        additional_fuel_consumed=10,
        expected_status=ShipNavStatus.IN_TRANSIT,
        now=now + timedelta(seconds=5),
    )
    assert updated_mode.version == 4
    assert updated_mode.ship.nav.flightMode == ShipNavFlightMode.BURN
    assert updated_mode.ship.nav.route.arrival == faster_arrival
    assert updated_mode.ship.fuel.current == in_transit.ship.fuel.current - 10


async def test_lazy_arrival_reconciliation_and_visited_system_edge(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_world_and_agent(surreal_db, agent_symbol="EXPLORER", now=t0)
    ship_repo = ShipRepository(surreal_db)
    universe_repo = UniverseRepository(surreal_db)

    # Pick a waypoint in a DIFFERENT, unvisited system
    origin_sys = seeded["hq_wp"].systemSymbol
    other_system = next(s for s in seeded["universe"].systems if s.symbol != origin_sys)
    dest_wps = await universe_repo.list_system_waypoints_raw(other_system.symbol)
    dest_wp = dest_wps[0]

    rec = await ship_repo.get_agent_ship_record("EXPLORER", "EXPLORER-1", now=t0)
    assert rec is not None

    # Move ship into IN_TRANSIT towards other_system arriving at t0 + 90s
    arrival_ts = t0 + timedelta(seconds=90)
    orbit_rec = await ship_repo.update_ship_nav_occ(
        "EXPLORER-1",
        expected_version=rec.version,
        new_nav=rec.ship.nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT}),
        now=t0,
    )
    transit_nav = ShipNav(
        systemSymbol=origin_sys,
        waypointSymbol=seeded["hq_wp"].symbol,
        route=ShipNavRoute(
            origin=orbit_rec.ship.nav.route.destination,
            destination=ShipNavRouteWaypoint(
                symbol=dest_wp.symbol,
                type=dest_wp.type,
                systemSymbol=dest_wp.systemSymbol,
                x=dest_wp.x,
                y=dest_wp.y,
            ),
            departureTime=t0,
            arrival=arrival_ts,
        ),
        status=ShipNavStatus.IN_TRANSIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    transit_rec = await ship_repo.apply_transit_occ(
        "EXPLORER-1",
        expected_version=orbit_rec.version,
        new_nav=transit_nav,
        new_fuel=orbit_rec.ship.fuel,
        fuel_consumed=0,
        now=t0,
    )

    # Before arrival (t0 + 45s): stays IN_TRANSIT, no visited_system edge
    before_rec = await reconcile_ship_arrival(
        ship_repo, transit_rec, now=t0 + timedelta(seconds=45)
    )
    assert before_rec.ship.nav.status == ShipNavStatus.IN_TRANSIT
    assert before_rec.version == transit_rec.version
    assert not await universe_repo.has_agent_visited_or_arrived_in_system(
        "EXPLORER", other_system.symbol, now=t0 + timedelta(seconds=45)
    )

    # At exact arrival timestamp (t0 + 90s): concurrent calls both converge cleanly
    r1, r2 = await asyncio.gather(
        reconcile_ship_arrival(ship_repo, transit_rec, now=arrival_ts),
        reconcile_ship_arrival(ship_repo, transit_rec, now=arrival_ts),
    )
    for arrived in (r1, r2):
        assert arrived.ship.nav.status == ShipNavStatus.IN_ORBIT
        assert arrived.ship.nav.waypointSymbol == dest_wp.symbol
        assert arrived.ship.nav.systemSymbol == other_system.symbol
        assert arrived.ship.nav.route.arrival == arrival_ts
        assert arrived.version == transit_rec.version + 1

    # Verify exactly 1 visited_system edge was created for (EXPLORER -> other_system)
    edge_res = await surreal_db.query(
        "SELECT * FROM visited_system WHERE in = $agent_id AND out = $sys_id;",
        {
            "agent_id": record_id("agent", "EXPLORER"),
            "sys_id": record_id("system", other_system.symbol),
        },
    )
    edges = all_rows(edge_res, 0)
    assert len(edges) == 1

    # Idempotent batch reconciliation after arrival does not bump version
    batch = await reconcile_ships_arrival(
        ship_repo, [r1], now=arrival_ts + timedelta(seconds=30)
    )
    assert batch[0].version == r1.version
    assert batch[0].ship.nav.status == ShipNavStatus.IN_ORBIT


async def test_jump_connected_and_apply_jump_occ_with_antimatter_atomicity(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_world_and_agent(surreal_db, agent_symbol="JUMPER", now=t0)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)
    universe = seeded["universe"]

    assert len(universe.jump_gate_links) >= 1
    gate_a, gate_b = universe.jump_gate_links[0]
    gate_b_wp = next(w for w in universe.waypoints if w.symbol == gate_b)
    gate_a_wp = next(w for w in universe.waypoints if w.symbol == gate_a)

    assert await ship_repo.is_jump_connected(gate_a, gate_b) is True
    assert await ship_repo.is_jump_connected(gate_a, gate_a) is False

    # Position JUMPER-1 in orbit at gate_a
    rec = await ship_repo.get_agent_ship_record("JUMPER", "JUMPER-1", now=t0)
    assert rec is not None
    at_gate_a_wp = ShipNavRouteWaypoint(
        symbol=gate_a_wp.symbol,
        type=gate_a_wp.type,
        systemSymbol=gate_a_wp.systemSymbol,
        x=gate_a_wp.x,
        y=gate_a_wp.y,
    )
    at_gate_a_nav = ShipNav(
        systemSymbol=gate_a_wp.systemSymbol,
        waypointSymbol=gate_a_wp.symbol,
        route=ShipNavRoute(
            origin=at_gate_a_wp,
            destination=at_gate_a_wp,
            departureTime=t0,
            arrival=t0,
        ),
        status=ShipNavStatus.IN_ORBIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    rec = await ship_repo.update_ship_nav_occ(
        "JUMPER-1",
        expected_version=rec.version,
        new_nav=at_gate_a_nav,
        now=t0,
    )

    # Seed a local market at gate_a trading ANTIMATTER
    antimatter_good = MarketTradeGood(
        symbol=TradeSymbol.ANTIMATTER,
        type=MarketTradeType.EXCHANGE,
        tradeVolume=10,
        supply=SupplyLevel.MODERATE,
        activity=ActivityLevel.GROWING,
        purchasePrice=10_000,
        sellPrice=9_000,
    )
    await surreal_db.query(
        """
        UPSERT $mid CONTENT {
            waypoint: $wid,
            symbol: $sym,
            system_symbol: $sys_sym,
            exports: [],
            imports: [],
            exchange: [],
            trade_goods: $goods,
            last_updated_at: $now_iso,
            version: 1
        };
        """,
        {
            "mid": record_id("market", gate_a),
            "wid": record_id("waypoint", gate_a),
            "sym": gate_a,
            "sys_sym": gate_a_wp.systemSymbol,
            "goods": [antimatter_good.model_dump(mode="json")],
            "now_iso": t0.isoformat(),
        },
    )

    at_gate_b_wp = ShipNavRouteWaypoint(
        symbol=gate_b_wp.symbol,
        type=gate_b_wp.type,
        systemSymbol=gate_b_wp.systemSymbol,
        x=gate_b_wp.x,
        y=gate_b_wp.y,
    )
    jump_nav = ShipNav(
        systemSymbol=gate_b_wp.systemSymbol,
        waypointSymbol=gate_b_wp.symbol,
        route=ShipNavRoute(
            origin=at_gate_a_wp,
            destination=at_gate_b_wp,
            departureTime=t0,
            arrival=t0,
        ),
        status=ShipNavStatus.IN_ORBIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    cooldown_exp = t0 + timedelta(seconds=60)
    jump_cooldown = Cooldown(
        shipSymbol="JUMPER-1",
        totalSeconds=60,
        remainingSeconds=60,
        expiration=cooldown_exp,
    )

    # require_antimatter=True without purchase payload raises AppError
    with pytest.raises(AppError) as exc_info:
        await ship_repo.apply_jump_occ(
            "JUMPER-1",
            agent_symbol="JUMPER",
            expected_version=rec.version,
            origin_waypoint=gate_a,
            destination_waypoint=gate_b,
            destination_system=gate_b_wp.systemSymbol,
            new_nav=jump_nav,
            new_cooldown=jump_cooldown,
            antimatter_purchase=None,
            require_antimatter=True,
            now=t0,
        )
    assert exc_info.value.code == ErrorCode.MARKET_TRADE_GOOD_NOT_FOUND

    agent_row_before = await agent_repo.get_agent_row("JUMPER")
    assert agent_row_before is not None
    credits_before = int(agent_row_before["credits"])

    # Stale market version must abort entire transaction (ship & credits untouched!)
    stale_purchase = JumpAntimatterPurchase(
        market_waypoint=gate_a,
        market_version=99,
        agent_version=int(agent_row_before["version"]),
        new_trade_goods=[antimatter_good],
        transaction=MarketTransaction(
            waypointSymbol=gate_a,
            shipSymbol="JUMPER-1",
            tradeSymbol=TradeSymbol.ANTIMATTER.value,
            type=MarketTransactionType.PURCHASE,
            units=1,
            pricePerUnit=10_000,
            totalPrice=10_000,
            timestamp=t0,
        ),
    )
    with pytest.raises(OCCConflictError) as conflict_exc:
        await ship_repo.apply_jump_occ(
            "JUMPER-1",
            agent_symbol="JUMPER",
            expected_version=rec.version,
            origin_waypoint=gate_a,
            destination_waypoint=gate_b,
            destination_system=gate_b_wp.systemSymbol,
            new_nav=jump_nav,
            new_cooldown=jump_cooldown,
            antimatter_purchase=stale_purchase,
            require_antimatter=True,
            now=t0,
        )
    assert "MARKET" in conflict_exc.value.reason

    # Verify rollback: ship is still at gate_a and agent credits unchanged
    after_rollback_ship = await ship_repo.get_ship_record("JUMPER-1", now=t0)
    assert after_rollback_ship is not None
    assert after_rollback_ship.ship.nav.waypointSymbol == gate_a
    assert after_rollback_ship.version == rec.version
    after_rollback_agent = await agent_repo.get_agent_row("JUMPER")
    assert after_rollback_agent is not None
    assert int(after_rollback_agent["credits"]) == credits_before

    # Valid atomic jump with 1 ANTIMATTER purchase
    updated_good = antimatter_good.model_copy(update={"purchasePrice": 10_200})
    valid_purchase = JumpAntimatterPurchase(
        market_waypoint=gate_a,
        market_version=1,
        agent_version=int(agent_row_before["version"]),
        new_trade_goods=[updated_good],
        transaction=MarketTransaction(
            waypointSymbol=gate_a,
            shipSymbol="JUMPER-1",
            tradeSymbol=TradeSymbol.ANTIMATTER.value,
            type=MarketTransactionType.PURCHASE,
            units=1,
            pricePerUnit=10_000,
            totalPrice=10_000,
            timestamp=t0,
        ),
    )
    jumped = await ship_repo.apply_jump_occ(
        "JUMPER-1",
        agent_symbol="JUMPER",
        expected_version=rec.version,
        origin_waypoint=gate_a,
        destination_waypoint=gate_b,
        destination_system=gate_b_wp.systemSymbol,
        new_nav=jump_nav,
        new_cooldown=jump_cooldown,
        antimatter_purchase=valid_purchase,
        require_antimatter=True,
        now=t0,
    )
    assert jumped.ship.nav.waypointSymbol == gate_b
    assert jumped.ship.nav.systemSymbol == gate_b_wp.systemSymbol
    assert jumped.ship.cooldown.totalSeconds == 60
    assert jumped.ship.cooldown.remainingSeconds == 60
    assert jumped.version == rec.version + 1

    # Verify agent credits deducted, market version bumped, market_transaction created, visited_system linked
    agent_after = await agent_repo.get_agent_row("JUMPER")
    assert agent_after is not None
    assert int(agent_after["credits"]) == credits_before - 10_000
    assert int(agent_after["version"]) == int(agent_row_before["version"]) + 1

    market_after = await ship_repo.get_market_row(gate_a)
    assert market_after is not None
    assert int(market_after["version"]) == 2
    assert market_after["trade_goods"][0]["purchasePrice"] == 10_200

    tx_res = await surreal_db.query(
        "SELECT * FROM market_transaction WHERE waypoint_symbol = $wp AND ship_symbol = $ship;",
        {"wp": gate_a, "ship": "JUMPER-1"},
    )
    txs = all_rows(tx_res, 0)
    assert len(txs) == 1
    assert txs[0]["trade_symbol"] == TradeSymbol.ANTIMATTER.value
    assert int(txs[0]["units"]) == 1
    assert int(txs[0]["total_price"]) == 10_000

    # Dynamic cooldown recomputed without DB writes at t0 + 25s and t0 + 61s
    mid_cd = await ship_repo.get_ship("JUMPER-1", now=t0 + timedelta(seconds=25))
    assert mid_cd is not None
    assert mid_cd.cooldown.remainingSeconds == 35
    expired_cd = await ship_repo.get_ship("JUMPER-1", now=t0 + timedelta(seconds=61))
    assert expired_cd is not None
    assert expired_cd.cooldown.remainingSeconds == 0


async def test_apply_jump_occ_unconnected_no_antimatter_and_optional_market(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_world_and_agent(surreal_db, agent_symbol="GATER", now=t0)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)
    universe = seeded["universe"]

    gate_a, gate_b = universe.jump_gate_links[0]
    gate_a_wp = next(w for w in universe.waypoints if w.symbol == gate_a)
    gate_b_wp = next(w for w in universe.waypoints if w.symbol == gate_b)
    unconnected_wp = next(
        w for w in universe.waypoints if w.symbol not in (gate_a, gate_b)
    )

    rec = await ship_repo.get_agent_ship_record("GATER", "GATER-1", now=t0)
    assert rec is not None
    at_a = ShipNavRouteWaypoint(
        symbol=gate_a_wp.symbol,
        type=gate_a_wp.type,
        systemSymbol=gate_a_wp.systemSymbol,
        x=gate_a_wp.x,
        y=gate_a_wp.y,
    )
    at_b = ShipNavRouteWaypoint(
        symbol=gate_b_wp.symbol,
        type=gate_b_wp.type,
        systemSymbol=gate_b_wp.systemSymbol,
        x=gate_b_wp.x,
        y=gate_b_wp.y,
    )
    rec = await ship_repo.update_ship_nav_occ(
        "GATER-1",
        expected_version=rec.version,
        new_nav=ShipNav(
            systemSymbol=gate_a_wp.systemSymbol,
            waypointSymbol=gate_a_wp.symbol,
            route=ShipNavRoute(origin=at_a, destination=at_a, departureTime=t0, arrival=t0),
            status=ShipNavStatus.IN_ORBIT,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        now=t0,
    )

    jump_nav = ShipNav(
        systemSymbol=gate_b_wp.systemSymbol,
        waypointSymbol=gate_b_wp.symbol,
        route=ShipNavRoute(origin=at_a, destination=at_b, departureTime=t0, arrival=t0),
        status=ShipNavStatus.IN_ORBIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    jump_cd = Cooldown(
        shipSymbol="GATER-1",
        totalSeconds=30,
        remainingSeconds=30,
        expiration=t0 + timedelta(seconds=30),
    )

    # 1. Unconnected destination fails with JUMP_GATE_NOT_CONNECTED
    with pytest.raises(OCCConflictError) as unconn_exc:
        await ship_repo.apply_jump_occ(
            "GATER-1",
            agent_symbol="GATER",
            expected_version=rec.version,
            origin_waypoint=gate_a,
            destination_waypoint=unconnected_wp.symbol,
            destination_system=unconnected_wp.systemSymbol,
            new_nav=jump_nav,
            new_cooldown=jump_cd,
            now=t0,
        )
    assert "JUMP_GATE_NOT_CONNECTED" in unconn_exc.value.reason

    # 2. Local market without ANTIMATTER fails with CONFLICT:MARKET
    fuel_good = MarketTradeGood(
        symbol=TradeSymbol.FUEL,
        type=MarketTradeType.EXCHANGE,
        tradeVolume=100,
        supply=SupplyLevel.MODERATE,
        activity=ActivityLevel.GROWING,
        purchasePrice=100,
        sellPrice=80,
    )
    await surreal_db.query(
        """
        UPSERT $mid CONTENT {
            waypoint: $wid,
            symbol: $sym,
            system_symbol: $sys_sym,
            exports: [],
            imports: [],
            exchange: [],
            trade_goods: $goods,
            last_updated_at: $now_iso,
            version: 1
        };
        """,
        {
            "mid": record_id("market", gate_a),
            "wid": record_id("waypoint", gate_a),
            "sym": gate_a,
            "sys_sym": gate_a_wp.systemSymbol,
            "goods": [fuel_good.model_dump(mode="json")],
            "now_iso": t0.isoformat(),
        },
    )
    agent_row = await agent_repo.get_agent_row("GATER")
    assert agent_row is not None
    missing_am_purchase = JumpAntimatterPurchase(
        market_waypoint=gate_a,
        market_version=1,
        agent_version=int(agent_row["version"]),
        new_trade_goods=[fuel_good],
        transaction=MarketTransaction(
            waypointSymbol=gate_a,
            shipSymbol="GATER-1",
            tradeSymbol=TradeSymbol.ANTIMATTER.value,
            type=MarketTransactionType.PURCHASE,
            units=1,
            pricePerUnit=5_000,
            totalPrice=5_000,
            timestamp=t0,
        ),
    )
    with pytest.raises(OCCConflictError) as no_am_exc:
        await ship_repo.apply_jump_occ(
            "GATER-1",
            agent_symbol="GATER",
            expected_version=rec.version,
            origin_waypoint=gate_a,
            destination_waypoint=gate_b,
            destination_system=gate_b_wp.systemSymbol,
            new_nav=jump_nav,
            new_cooldown=jump_cd,
            antimatter_purchase=missing_am_purchase,
            require_antimatter=True,
            now=t0,
        )
    assert "MARKET" in no_am_exc.value.reason

    # 3. Optional market (require_antimatter=False, antimatter_purchase=None) succeeds and links visited_system
    jumped = await ship_repo.apply_jump_occ(
        "GATER-1",
        agent_symbol="GATER",
        expected_version=rec.version,
        origin_waypoint=gate_a,
        destination_waypoint=gate_b,
        destination_system=gate_b_wp.systemSymbol,
        new_nav=jump_nav,
        new_cooldown=jump_cd,
        antimatter_purchase=None,
        require_antimatter=False,
        now=t0,
    )
    assert jumped.ship.nav.waypointSymbol == gate_b
    assert jumped.version == rec.version + 1


def test_compute_cooldown_dynamic_remaining_seconds() -> None:
    t0 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    exp = t0 + timedelta(seconds=60)

    # Full remaining time
    cd_start = compute_cooldown("SHIP-1", 60, exp, now=t0)
    assert cd_start.totalSeconds == 60
    assert cd_start.remainingSeconds == 60
    assert cd_start.expiration == exp
    assert active_cooldown_or_none(cd_start, now=t0) is not None

    # Fractional second rounds up via ceil
    cd_frac = compute_cooldown("SHIP-1", 60, "2026-12-04T12:01:00Z", now=exp - timedelta(milliseconds=250))
    assert cd_frac.remainingSeconds == 1

    # Exact expiration -> 0 remaining, inactive (204)
    cd_exact = refresh_cooldown(cd_start, now=exp)
    assert cd_exact.remainingSeconds == 0
    assert active_cooldown_or_none(cd_start, now=exp) is None

    # Past expiration -> clamped to 0
    cd_past = compute_cooldown("SHIP-1", 60, exp, now=exp + timedelta(seconds=30))
    assert cd_past.remainingSeconds == 0
    assert active_cooldown_or_none(cd_past, now=exp + timedelta(seconds=30)) is None

    # No expiration -> 0 remaining, inactive
    cd_none = compute_cooldown("SHIP-1", 0, None, now=t0)
    assert cd_none.remainingSeconds == 0
    assert cd_none.expiration is None
    assert active_cooldown_or_none(cd_none, now=t0) is None
