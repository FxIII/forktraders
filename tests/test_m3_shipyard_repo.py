"""Tests for M3 Block C: ShipyardRepository atomic SurrealQL transactions and OCC."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from surrealdb import AsyncSurreal

from forktraders.db.bootstrap import bootstrap_universe
from forktraders.db.client import record_id
from forktraders.db.repositories.account_repo import AccountRepository
from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.base import OCCConflictError, run_occ_transaction
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.shipyard_repo import ShipyardRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ComponentHealth, RepairQuote, ScrapQuote
from forktraders.schemas.agent import Agent
from forktraders.schemas.enums import (
    ActivityLevel,
    FactionSymbol,
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipType,
    SupplyLevel,
    TradeSymbol,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipCargoItem,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
)
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.onboarding import DefaultOnboardingSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator


async def _seed_shipyard_world(
    db: AsyncSurreal,
    *,
    agent_symbol: str = "CAPTAIN",
    starting_credits: int = 500_000,
    now: datetime,
) -> dict[str, Any]:
    """Bootstrap a deterministic default universe and register an agent docked at a shipyard."""
    settings = DefaultSimSettings(seed=42, system_count=3)
    universe = await DefaultUniverseGenerator(settings).generate(
        reset_id="reset-m3-shipyard",
        now=now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m3-shipyard",
        reset_date="2026-12-10",
        next_reset="2026-12-24T00:00:00Z",
        now=now,
        apply_ddl=False,
    )

    assert len(universe.shipyards) >= 1
    shipyard_seed = universe.shipyards[0]
    shipyard_wp_sym = shipyard_seed.waypoint_symbol

    account_repo = AccountRepository(db)
    agent_repo = AgentRepository(db)
    universe_repo = UniverseRepository(db)

    account = await account_repo.create_account(
        email=f"{agent_symbol.lower()}@example.com",
        now=now,
    )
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

    sy_wp = await universe_repo.get_waypoint_raw(shipyard_wp_sym)
    assert sy_wp is not None
    route_wp = ShipNavRouteWaypoint(
        symbol=sy_wp.symbol,
        type=sy_wp.type,
        systemSymbol=sy_wp.systemSymbol,
        x=sy_wp.x,
        y=sy_wp.y,
    )

    ships: list[Ship] = []
    for idx, spec in enumerate(plan.starting_ships, start=1):
        tmpl = spec.template
        ship_sym = f"{agent_symbol}-{idx}"
        cargo_cap = sum(
            int(mod.capacity or 0)
            for mod in tmpl.modules
            if "CARGO_HOLD" in mod.symbol.value
        )
        ships.append(
            Ship(
                symbol=ship_sym,
                registration={
                    "name": ship_sym,
                    "factionSymbol": faction.symbol.value,
                    "role": spec.role,
                },
                nav=ShipNav(
                    systemSymbol=sy_wp.systemSymbol,
                    waypointSymbol=sy_wp.symbol,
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
                    "current": min(tmpl.crew.capacity, max(0, tmpl.crew.required)),
                    "required": tmpl.crew.required,
                    "capacity": tmpl.crew.capacity,
                    "rotation": "STRICT",
                    "morale": 100,
                    "wages": 0,
                },
                frame=tmpl.frame.model_copy(deep=True),
                reactor=tmpl.reactor.model_copy(deep=True),
                engine=tmpl.engine.model_copy(deep=True),
                modules=[m.model_copy(deep=True) for m in tmpl.modules],
                mounts=[m.model_copy(deep=True) for m in tmpl.mounts],
                cargo={"capacity": cargo_cap, "units": 0, "inventory": []},
                fuel={
                    "current": tmpl.frame.fuelCapacity,
                    "capacity": tmpl.frame.fuelCapacity,
                },
                cooldown=Cooldown(
                    shipSymbol=ship_sym,
                    totalSeconds=0,
                    remainingSeconds=0,
                    expiration=None,
                ),
            )
        )

    agent = Agent(
        accountId=account["id"],
        symbol=agent_symbol,
        headquarters=sy_wp.symbol,
        credits=starting_credits,
        startingFaction=faction.symbol.value,
        shipCount=len(ships),
    )

    await agent_repo.create_registered_agent(
        account_id=account["id"],
        agent=agent,
        reset_id="reset-m3-shipyard",
        ships=ships,
        contract=None,
        initial_faction_reputation=plan.initial_faction_reputation,
        visited_systems=[sy_wp.systemSymbol],
        now=now,
    )

    return {
        "universe": universe,
        "agent": agent,
        "ships": ships,
        "shipyard_wp": sy_wp,
        "shipyard_seed": shipyard_seed,
    }


async def test_shipyard_visibility_fog_of_war_and_lazy_arrival_z_suffix(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(surreal_db, agent_symbol="SCOUT", now=t0)
    sy_repo = ShipyardRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    universe_repo = UniverseRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    assert await sy_repo.get_shipyard("X1-NONEXISTENT-99", now=t0) is None
    assert await sy_repo.get_shipyard_record("X1-NONEXISTENT-99", now=t0) is None

    # 1. Anonymous view omits ships & transactions
    anon_view = await sy_repo.get_shipyard(sy_wp.symbol, now=t0)
    assert anon_view is not None
    assert len(anon_view.shipTypes) >= 1
    assert anon_view.modificationsFee > 0
    assert anon_view.ships is None
    assert anon_view.transactions is None

    # 2. Agent with DOCKED ship at shipyard gets full ships & transactions
    present_view = await sy_repo.get_shipyard(sy_wp.symbol, agent_symbol="SCOUT", now=t0)
    assert present_view is not None
    assert present_view.ships is not None and len(present_view.ships) >= 1
    assert present_view.transactions == []

    rec = await sy_repo.get_shipyard_record(sy_wp.symbol, agent_symbol="SCOUT", now=t0)
    assert rec is not None
    assert rec.version == 1
    assert rec.last_updated_at == t0
    assert rec.has_agent_ship_present is True
    assert rec.system_symbol == sy_wp.systemSymbol

    # 3. Move ALL SCOUT ships away; put SCOUT-1 IN_TRANSIT towards sy_wp arriving at t0 + 60s
    #    using an explicit 'Z'-suffixed ISO arrival string to verify `<datetime>` comparison!
    other_wp = next(
        w for w in seeded["universe"].waypoints if w.symbol != sy_wp.symbol
    )
    other_route_wp = ShipNavRouteWaypoint(
        symbol=other_wp.symbol,
        type=other_wp.type,
        systemSymbol=other_wp.systemSymbol,
        x=other_wp.x,
        y=other_wp.y,
    )
    sy_route_wp = ShipNavRouteWaypoint(
        symbol=sy_wp.symbol,
        type=sy_wp.type,
        systemSymbol=sy_wp.systemSymbol,
        x=sy_wp.x,
        y=sy_wp.y,
    )

    for s in seeded["ships"]:
        s_rec = await ship_repo.get_ship_record(s.symbol, now=t0)
        assert s_rec is not None
        await ship_repo.update_ship_nav_occ(
            s.symbol,
            expected_version=s_rec.version,
            new_nav=ShipNav(
                systemSymbol=other_wp.systemSymbol,
                waypointSymbol=other_wp.symbol,
                route=ShipNavRoute(
                    origin=other_route_wp,
                    destination=other_route_wp,
                    departureTime=t0,
                    arrival=t0,
                ),
                status=ShipNavStatus.IN_ORBIT,
                flightMode=ShipNavFlightMode.CRUISE,
            ),
            now=t0,
        )

    assert await sy_repo.has_agent_ship_present("SCOUT", sy_wp.symbol, now=t0) is False
    absent_view = await sy_repo.get_shipyard(sy_wp.symbol, agent_symbol="SCOUT", now=t0)
    assert absent_view is not None
    assert absent_view.ships is None
    assert absent_view.transactions is None

    # Set SCOUT-1 IN_TRANSIT -> sy_wp with Z-formatted arrival timestamp "2026-12-10T12:01:00Z"
    await surreal_db.query(
        """
        UPDATE $ship_id SET
            nav = {
                systemSymbol: $orig_sys,
                waypointSymbol: $orig_wp,
                status: 'IN_TRANSIT',
                flightMode: 'CRUISE',
                route: {
                    origin: $orig_route_wp,
                    destination: $dest_route_wp,
                    departureTime: '2026-12-10T12:00:00Z',
                    arrival: '2026-12-10T12:01:00Z'
                }
            },
            version += 1;
        """,
        {
            "ship_id": record_id("ship", "SCOUT-1"),
            "orig_sys": other_wp.systemSymbol,
            "orig_wp": other_wp.symbol,
            "orig_route_wp": other_route_wp.model_dump(mode="json"),
            "dest_route_wp": sy_route_wp.model_dump(mode="json"),
        },
    )

    # At t0 + 30s (before arrival): NOT present
    t_mid = t0 + timedelta(seconds=30)
    assert await sy_repo.has_agent_ship_present("SCOUT", sy_wp.symbol, now=t_mid) is False
    mid_view = await sy_repo.get_shipyard(sy_wp.symbol, agent_symbol="SCOUT", now=t_mid)
    assert mid_view is not None and mid_view.ships is None

    # At t0 + 60s (exact arrival, without prior ship reconciliation!): lazily present!
    t_arr = t0 + timedelta(seconds=60)
    assert await sy_repo.has_agent_ship_present("SCOUT", sy_wp.symbol, now=t_arr) is True
    lazy_view = await sy_repo.get_shipyard(sy_wp.symbol, agent_symbol="SCOUT", now=t_arr)
    assert lazy_view is not None
    assert lazy_view.ships is not None and len(lazy_view.ships) >= 1
    assert lazy_view.transactions == []
    assert universe_repo is not None


async def test_catalog_item_lookups_and_shipyard_evolution_occ(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(surreal_db, agent_symbol="TECH", now=t0)
    sy_repo = ShipyardRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    # Catalog lookups
    raw_mod = await sy_repo.get_catalog_item("module_cargo_hold_ii")
    assert raw_mod is not None
    assert raw_mod["kind"] == "MODULE"
    assert raw_mod["symbol"] == "MODULE_CARGO_HOLD_II"

    mod = await sy_repo.get_catalog_module(ShipModuleSymbol.MODULE_CARGO_HOLD_II)
    assert mod is not None and mod.capacity == 40
    assert await sy_repo.get_catalog_mount("MODULE_CARGO_HOLD_II") is None

    mnt = await sy_repo.get_catalog_mount(ShipMountSymbol.MOUNT_LASER_CANNON_I)
    assert mnt is not None and mnt.symbol == ShipMountSymbol.MOUNT_LASER_CANNON_I
    assert await sy_repo.get_catalog_module("MOUNT_LASER_CANNON_I") is None

    good = await sy_repo.get_catalog_good(TradeSymbol.IRON_ORE)
    assert good is not None and good.symbol == TradeSymbol.IRON_ORE
    assert await sy_repo.get_catalog_item("NON_EXISTENT_ITEM") is None

    # Shipyard evolution OCC + contention
    rec = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)
    assert rec is not None and rec.version == 1
    assert rec.shipyard.ships is not None

    t1 = t0 + timedelta(minutes=15)
    evolved_ships = [
        s.model_copy(
            update={
                "purchasePrice": s.purchasePrice + 1_250,
                "supply": SupplyLevel.LIMITED,
                "activity": ActivityLevel.GROWING,
            }
        )
        for s in rec.shipyard.ships
    ]

    results = await asyncio.gather(
        sy_repo.update_shipyard_evolution_occ(
            sy_wp.symbol,
            expected_version=rec.version,
            expected_last_updated_at=rec.last_updated_at,
            new_ships=evolved_ships,
            now=t1,
        ),
        sy_repo.update_shipyard_evolution_occ(
            sy_wp.symbol,
            expected_version=rec.version,
            expected_last_updated_at=rec.last_updated_at,
            new_ships=evolved_ships,
            now=t1,
        ),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, BaseException)]
    conflicts = [r for r in results if isinstance(r, OCCConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert (
        conflicts[0].reason == "SHIPYARD"
        or "conflict" in conflicts[0].reason.lower()
    )

    updated = successes[0]
    assert updated.version == 2
    assert updated.last_updated_at == t1
    assert updated.shipyard.ships[0].purchasePrice == rec.shipyard.ships[0].purchasePrice + 1_250

    # Stale expected_version=1 deterministically raises OCCConflictError("SHIPYARD")
    with pytest.raises(OCCConflictError) as ver_conflict:
        await sy_repo.update_shipyard_evolution_occ(
            sy_wp.symbol,
            expected_version=1,
            new_ships=evolved_ships,
            now=t1 + timedelta(minutes=5),
        )
    assert ver_conflict.value.reason == "SHIPYARD"

    # Stale last_updated_at with matching version=2 must also conflict
    with pytest.raises(OCCConflictError) as ts_conflict:
        await sy_repo.update_shipyard_evolution_occ(
            sy_wp.symbol,
            expected_version=2,
            expected_last_updated_at=t0,
            new_ships=evolved_ships,
            now=t1 + timedelta(minutes=5),
        )
    assert ts_conflict.value.reason == "SHIPYARD"


async def test_purchase_ship_occ_openapi_quirk_rollbacks_and_concurrency(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(
        surreal_db,
        agent_symbol="BUYER",
        starting_credits=200_000,
        now=t0,
    )
    sy_repo = ShipyardRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    sy_rec = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)
    assert sy_rec is not None and sy_rec.shipyard.ships is not None
    listing = sy_rec.shipyard.ships[0]
    price = 60_000
    updated_ships = [
        (
            s.model_copy(update={"purchasePrice": price + 2_000, "supply": SupplyLevel.MODERATE})
            if s.type == listing.type
            else s
        )
        for s in sy_rec.shipyard.ships
    ]

    agent_row = await agent_repo.get_agent_row("BUYER")
    assert agent_row is not None

    # 1. Stale shipyard version rolls back completely (no ship created, credits unchanged)
    with pytest.raises(OCCConflictError) as sy_err:
        await sy_repo.execute_purchase_ship_occ(
            waypoint_symbol=sy_wp.symbol,
            agent_symbol="BUYER",
            expected_agent_version=int(agent_row["version"]),
            expected_shipyard_version=99,
            ship_type=listing.type,
            purchase_price=price,
            new_shipyard_ships=updated_ships,
            ship_listing=listing,
            waypoint=sy_wp,
            now=t0,
        )
    assert sy_err.value.reason == "SHIPYARD"
    assert await ship_repo.get_ship("BUYER-3", now=t0) is None
    assert (await agent_repo.get_agent("BUYER")).credits == 200_000  # type: ignore[union-attr]
    assert await sy_repo.get_recent_transactions(sy_wp.symbol) == []

    # 2. Insufficient credits rolls back shipyard update & ship creation
    with pytest.raises(OCCConflictError) as cred_err:
        await sy_repo.execute_purchase_ship_occ(
            waypoint_symbol=sy_wp.symbol,
            agent_symbol="BUYER",
            expected_agent_version=int(agent_row["version"]),
            expected_shipyard_version=sy_rec.version,
            ship_type=listing.type,
            purchase_price=999_999,
            new_shipyard_ships=updated_ships,
            ship_listing=listing,
            waypoint=sy_wp,
            now=t0,
        )
    assert cred_err.value.reason == "AGENT"
    assert (await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)).version == 1  # type: ignore[union-attr]
    assert await ship_repo.get_ship("BUYER-3", now=t0) is None

    # 3. Valid purchase creates BUYER-3 and records ShipyardTransaction with shipSymbol == shipType
    res = await sy_repo.execute_purchase_ship_occ(
        waypoint_symbol=sy_wp.symbol,
        agent_symbol="BUYER",
        expected_agent_version=int(agent_row["version"]),
        expected_shipyard_version=sy_rec.version,
        ship_type=listing.type,
        purchase_price=price,
        new_shipyard_ships=updated_ships,
        ship_listing=listing,
        waypoint=sy_wp,
        now=t0,
    )
    assert res.ship.symbol == "BUYER-3"
    assert res.ship.nav.status == ShipNavStatus.DOCKED
    assert res.ship.nav.waypointSymbol == sy_wp.symbol
    assert res.agent.credits == 200_000 - price
    assert res.agent.shipCount == 3
    # OpenAPI v2.3.0 quirk: ShipyardTransaction.shipSymbol == shipType
    assert res.transaction.shipSymbol == listing.type.value
    assert res.transaction.shipType == listing.type.value
    assert res.transaction.price == price
    assert res.transaction.agentSymbol == "BUYER"

    recent_txs = await sy_repo.get_recent_transactions(sy_wp.symbol, since=t0)
    assert len(recent_txs) == 1
    assert recent_txs[0].shipSymbol == listing.type.value
    assert recent_txs[0].shipType == listing.type.value

    # 4. Concurrent double-purchase contention: remaining credits = 140_000, price = 90_000 each
    #    Only 1 of 2 concurrent `run_occ_transaction` buyers can succeed (no double-spend!)
    async def _attempt_concurrent_buy() -> Any:
        async def _op() -> Any:
            a_r = await agent_repo.get_agent_row("BUYER")
            s_r = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)
            assert a_r is not None and s_r is not None and s_r.shipyard.ships is not None
            if int(a_r["credits"]) < 90_000:
                raise AppError(
                    ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                    "Insufficient credits for ship purchase.",
                    status_code=400,
                )
            return await sy_repo.execute_purchase_ship_occ(
                waypoint_symbol=sy_wp.symbol,
                agent_symbol="BUYER",
                expected_agent_version=int(a_r["version"]),
                expected_shipyard_version=s_r.version,
                ship_type=listing.type,
                purchase_price=90_000,
                new_shipyard_ships=s_r.shipyard.ships,
                ship_listing=listing,
                waypoint=sy_wp,
                now=t0 + timedelta(seconds=10),
            )

        return await run_occ_transaction(_op)

    buy_outcomes = await asyncio.gather(
        _attempt_concurrent_buy(),
        _attempt_concurrent_buy(),
        return_exceptions=True,
    )
    buy_ok = [r for r in buy_outcomes if not isinstance(r, BaseException)]
    buy_err = [
        r
        for r in buy_outcomes
        if isinstance(r, AppError) and r.code == ErrorCode.MARKET_INSUFFICIENT_CREDITS
    ]
    assert len(buy_ok) == 1
    assert len(buy_err) == 1
    assert buy_ok[0].ship.symbol == "BUYER-4"

    final_agent = await agent_repo.get_agent("BUYER")
    assert final_agent is not None
    assert final_agent.credits == 140_000 - 90_000 == 50_000
    assert final_agent.shipCount == 4
    assert len(await sy_repo.get_recent_transactions(sy_wp.symbol)) == 2


async def test_repair_and_scrap_occ_and_post_scrap_symbol_sequence(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(
        surreal_db,
        agent_symbol="MECHANIC",
        starting_credits=100_000,
        now=t0,
    )
    sy_repo = ShipyardRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    # Damage MECHANIC-1 components
    await surreal_db.query(
        """
        UPDATE $sid SET
            frame.condition = 0.45,
            frame.integrity = 0.90,
            reactor.condition = 0.60,
            reactor.integrity = 0.95,
            engine.condition = 0.30,
            engine.integrity = 0.85;
        """,
        {"sid": record_id("ship", "MECHANIC-1")},
    )

    ship_rec = await ship_repo.get_ship_record("MECHANIC-1", now=t0)
    agent_row = await agent_repo.get_agent_row("MECHANIC")
    assert ship_rec is not None and agent_row is not None

    repair_quote = RepairQuote(
        total_price=12_500,
        frame=ComponentHealth(condition=1.0, integrity=0.88),
        reactor=ComponentHealth(condition=1.0, integrity=0.94),
        engine=ComponentHealth(condition=1.0, integrity=0.82),
    )

    # Concurrent repair contention: 1 succeeds, 1 raises OCCConflictError
    rep_outcomes = await asyncio.gather(
        sy_repo.execute_repair_occ(
            ship_symbol="MECHANIC-1",
            agent_symbol="MECHANIC",
            waypoint_symbol=sy_wp.symbol,
            expected_ship_version=ship_rec.version,
            expected_agent_version=int(agent_row["version"]),
            quote=repair_quote,
            now=t0,
        ),
        sy_repo.execute_repair_occ(
            ship_symbol="MECHANIC-1",
            agent_symbol="MECHANIC",
            waypoint_symbol=sy_wp.symbol,
            expected_ship_version=ship_rec.version,
            expected_agent_version=int(agent_row["version"]),
            quote=repair_quote,
            now=t0,
        ),
        return_exceptions=True,
    )
    rep_ok = [r for r in rep_outcomes if not isinstance(r, BaseException)]
    rep_err = [r for r in rep_outcomes if isinstance(r, OCCConflictError)]
    assert len(rep_ok) == 1
    assert len(rep_err) == 1

    repaired = rep_ok[0]
    assert repaired.agent.credits == 100_000 - 12_500
    assert repaired.ship.frame.condition == 1.0
    assert repaired.ship.frame.integrity == pytest.approx(0.88)
    assert repaired.ship.reactor.condition == 1.0
    assert repaired.ship.reactor.integrity == pytest.approx(0.94)
    assert repaired.ship.engine.condition == 1.0
    assert repaired.ship.engine.integrity == pytest.approx(0.82)
    assert repaired.transaction.totalPrice == 12_500

    repair_events = await sy_repo.list_ship_ledger_events(
        sy_wp.symbol, ship_symbol="MECHANIC-1", kind="REPAIR"
    )
    assert len(repair_events) == 1
    assert int(repair_events[0]["total_price"]) == 12_500

    # Scrap MECHANIC-1 concurrently (note MECHANIC-2 still exists!)
    scrap_quote = ScrapQuote(total_price=35_000)
    scrap_outcomes = await asyncio.gather(
        sy_repo.execute_scrap_occ(
            ship_symbol="MECHANIC-1",
            agent_symbol="MECHANIC",
            waypoint_symbol=sy_wp.symbol,
            expected_ship_version=repaired.ship_version,
            expected_agent_version=repaired.agent_version,
            quote=scrap_quote,
            now=t0 + timedelta(seconds=5),
        ),
        sy_repo.execute_scrap_occ(
            ship_symbol="MECHANIC-1",
            agent_symbol="MECHANIC",
            waypoint_symbol=sy_wp.symbol,
            expected_ship_version=repaired.ship_version,
            expected_agent_version=repaired.agent_version,
            quote=scrap_quote,
            now=t0 + timedelta(seconds=5),
        ),
        return_exceptions=True,
    )
    scrap_ok = [r for r in scrap_outcomes if not isinstance(r, BaseException)]
    scrap_err = [r for r in scrap_outcomes if isinstance(r, OCCConflictError)]
    assert len(scrap_ok) == 1
    assert len(scrap_err) == 1

    scrapped = scrap_ok[0]
    assert scrapped.agent.credits == 87_500 + 35_000 == 122_500
    assert scrapped.agent.shipCount == 1
    assert scrapped.transaction.shipSymbol == "MECHANIC-1"
    assert scrapped.transaction.totalPrice == 35_000
    assert await ship_repo.get_ship("MECHANIC-1", now=t0) is None
    assert await ship_repo.get_ship("MECHANIC-2", now=t0) is not None

    scrap_events = await sy_repo.list_ship_ledger_events(
        sy_wp.symbol, ship_symbol="MECHANIC-1", kind="SCRAP"
    )
    assert len(scrap_events) == 1

    # Purchasing a new ship after scrapping MECHANIC-1 must allocate MECHANIC-3 (not collide with MECHANIC-2!)
    sy_rec = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)
    assert sy_rec is not None and sy_rec.shipyard.ships is not None
    probe_listing = next(
        (s for s in sy_rec.shipyard.ships if s.type == ShipType.SHIP_PROBE),
        sy_rec.shipyard.ships[0],
    )
    post_scrap_buy = await sy_repo.execute_purchase_ship_occ(
        waypoint_symbol=sy_wp.symbol,
        agent_symbol="MECHANIC",
        expected_agent_version=scrapped.agent_version,
        expected_shipyard_version=sy_rec.version,
        ship_type=probe_listing.type,
        purchase_price=20_000,
        new_shipyard_ships=sy_rec.shipyard.ships,
        ship_listing=probe_listing,
        waypoint=sy_wp,
        now=t0 + timedelta(seconds=10),
    )
    assert post_scrap_buy.ship.symbol == "MECHANIC-3"
    assert post_scrap_buy.agent.shipCount == 2


async def test_module_and_mount_install_remove_preconditions_fees_and_occ(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(
        surreal_db,
        agent_symbol="FITTER",
        starting_credits=50_000,
        now=t0,
    )
    sy_repo = ShipyardRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    sy_rec = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)
    assert sy_rec is not None
    mod_fee = sy_rec.shipyard.modificationsFee

    # FITTER-1 is a SHIP_COMMAND_FRIGATE:
    # frame.moduleSlots=8 (used=6 -> 2 free), frame.mountingPoints=5 (used=3 -> 2 free),
    # reactor.powerOutput=31 (used=26 -> 5 free), crew=50/80, cargo.capacity=40 (CARGO_HOLD_II).
    # Put 1 MODULE_CARGO_HOLD_II (slots=2, power=2, crew=2, cap=40),
    # 1 MODULE_ORE_REFINERY_I (slots=3, power=9, crew=15),
    # and 1 MOUNT_LASER_CANNON_I (power=2, crew=1) into FITTER-1's cargo.
    initial_cargo = ShipCargo(
        capacity=40,
        units=3,
        inventory=[
            ShipCargoItem(
                symbol=TradeSymbol.MODULE_CARGO_HOLD_II,
                name="Cargo Hold II",
                description="Expanded cargo bay",
                units=1,
            ),
            ShipCargoItem(
                symbol=TradeSymbol.MODULE_ORE_REFINERY_I,
                name="Ore Refinery I",
                description="Heavy refinery",
                units=1,
            ),
            ShipCargoItem(
                symbol=TradeSymbol.MOUNT_LASER_CANNON_I,
                name="Laser Cannon I",
                description="Directed-energy mount",
                units=1,
            ),
        ],
    )
    await surreal_db.query(
        "UPDATE $sid SET cargo = $cargo;",
        {
            "sid": record_id("ship", "FITTER-1"),
            "cargo": initial_cargo.model_dump(mode="json"),
        },
    )

    # 1. Missing item from cargo -> SHIP_CARGO_MISSING
    with pytest.raises(AppError) as missing_cargo_exc:
        await sy_repo.execute_module_install_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_SHIELD_GENERATOR_I,
            now=t0,
        )
    assert missing_cargo_exc.value.code == ErrorCode.SHIP_CARGO_MISSING

    # 2. MODULE_ORE_REFINERY_I needs 3 slots (6 + 3 = 9 > 8) -> VALIDATION_ERROR
    with pytest.raises(AppError) as slots_exc:
        await sy_repo.execute_module_install_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_ORE_REFINERY_I,
            now=t0,
        )
    assert slots_exc.value.code == ErrorCode.VALIDATION_ERROR

    # 3. Concurrent install of MODULE_CARGO_HOLD_II (only 1 unit in cargo):
    #    1 succeeds (per-slot fee = mod_fee * 2, capacity 40 -> 80, units 3 -> 2), 1 conflicts!
    inst_outcomes = await asyncio.gather(
        sy_repo.execute_module_install_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_II,
            now=t0,
        ),
        sy_repo.execute_module_install_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_II,
            now=t0,
        ),
        return_exceptions=True,
    )
    inst_ok = [r for r in inst_outcomes if not isinstance(r, BaseException)]
    inst_conflict = [r for r in inst_outcomes if isinstance(r, OCCConflictError)]
    assert len(inst_ok) == 1
    assert len(inst_conflict) == 1

    mod_installed = inst_ok[0]
    expected_mod_fee = mod_fee * 2  # Cargo Hold II takes 2 slots
    assert mod_installed.transaction.totalPrice == expected_mod_fee
    assert mod_installed.transaction.tradeSymbol == "MODULE_CARGO_HOLD_II"
    assert mod_installed.agent.credits == 50_000 - expected_mod_fee
    assert mod_installed.cargo.capacity == 80
    assert mod_installed.cargo.units == 2
    assert sum(1 for m in mod_installed.modules if m.symbol == ShipModuleSymbol.MODULE_CARGO_HOLD_II) == 2

    # 4. Install MOUNT_LASER_CANNON_I: flat modificationsFee (not per-slot!)
    mnt_installed = await sy_repo.execute_mount_install_occ(
        ship_symbol="FITTER-1",
        agent_symbol="FITTER",
        waypoint_symbol=sy_wp.symbol,
        mount_symbol=ShipMountSymbol.MOUNT_LASER_CANNON_I,
        expected_ship_version=mod_installed.ship_version,
        expected_agent_version=mod_installed.agent_version,
        now=t0,
    )
    assert mnt_installed.transaction.totalPrice == mod_fee
    assert mnt_installed.agent.credits == 50_000 - expected_mod_fee - mod_fee
    assert mnt_installed.cargo.units == 1
    assert any(m.symbol == ShipMountSymbol.MOUNT_LASER_CANNON_I for m in mnt_installed.mounts)

    # 5. Reactor power limit check: used power is now 26 + 2 (Cargo Hold II) + 2 (Laser Cannon I) = 30 / 31.
    #    Put another MOUNT_LASER_CANNON_I (power=2) in cargo -> 30 + 2 = 32 > 31 -> VALIDATION_ERROR!
    await surreal_db.query(
        """
        UPDATE $sid SET cargo = {
            capacity: 80,
            units: 50,
            inventory: [
                {symbol: 'MOUNT_LASER_CANNON_I', name: 'Laser Cannon I', description: 'Laser', units: 1},
                {symbol: 'IRON_ORE', name: 'Iron Ore', description: 'Ore', units: 49}
            ]
        };
        """,
        {"sid": record_id("ship", "FITTER-1")},
    )
    with pytest.raises(AppError) as power_exc:
        await sy_repo.execute_mount_install_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            mount_symbol=ShipMountSymbol.MOUNT_LASER_CANNON_I,
            now=t0,
        )
    assert power_exc.value.code == ErrorCode.VALIDATION_ERROR
    assert "power" in power_exc.value.message.lower()

    # 6. Removing MODULE_CARGO_HOLD_II when cargo has 50 units (new capacity 80 - 40 = 40 < 51)
    #    must fail with SHIP_CARGO_EXCEEDS_LIMIT!
    with pytest.raises(AppError) as shrink_exc:
        await sy_repo.execute_module_remove_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_II,
            now=t0,
        )
    assert shrink_exc.value.code == ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT

    # 7. Removing MODULE_CREW_QUARTERS_I (capacity=40) when crew capacity 80 -> 40 < required crew (53)
    #    must fail with VALIDATION_ERROR!
    with pytest.raises(AppError) as crew_exc:
        await sy_repo.execute_module_remove_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_CREW_QUARTERS_I,
            now=t0,
        )
    assert crew_exc.value.code == ErrorCode.VALIDATION_ERROR
    assert "crew" in crew_exc.value.message.lower()

    # 8. Reduce cargo to 30 units so removing one MODULE_CARGO_HOLD_II succeeds (capacity 80 -> 40, units 30 -> 31 <= 40),
    #    and remove MOUNT_LASER_CANNON_I (stacking onto the 1 unit already in cargo -> units=2!)
    await surreal_db.query(
        """
        UPDATE $sid SET cargo = {
            capacity: 80,
            units: 30,
            inventory: [
                {symbol: 'MOUNT_LASER_CANNON_I', name: 'Laser Cannon I', description: 'Laser', units: 1},
                {symbol: 'IRON_ORE', name: 'Iron Ore', description: 'Ore', units: 29}
            ]
        };
        """,
        {"sid": record_id("ship", "FITTER-1")},
    )
    mod_removed = await sy_repo.execute_module_remove_occ(
        ship_symbol="FITTER-1",
        agent_symbol="FITTER",
        waypoint_symbol=sy_wp.symbol,
        module_symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_II,
        now=t0,
    )
    assert mod_removed.cargo.capacity == 40
    assert mod_removed.cargo.units == 31
    assert any(
        i.symbol == TradeSymbol.MODULE_CARGO_HOLD_II and i.units == 1
        for i in mod_removed.cargo.inventory
    )
    assert sum(1 for m in mod_removed.modules if m.symbol == ShipModuleSymbol.MODULE_CARGO_HOLD_II) == 1

    mnt_removed = await sy_repo.execute_mount_remove_occ(
        ship_symbol="FITTER-1",
        agent_symbol="FITTER",
        waypoint_symbol=sy_wp.symbol,
        mount_symbol=ShipMountSymbol.MOUNT_LASER_CANNON_I,
        expected_ship_version=mod_removed.ship_version,
        expected_agent_version=mod_removed.agent_version,
        now=t0,
    )
    assert mnt_removed.cargo.units == 32
    assert any(
        i.symbol == TradeSymbol.MOUNT_LASER_CANNON_I and i.units == 2
        for i in mnt_removed.cargo.inventory
    )
    assert not any(m.symbol == ShipMountSymbol.MOUNT_LASER_CANNON_I for m in mnt_removed.mounts)

    # Removing MOUNT_LASER_CANNON_I again now raises SHIP_MISSING_MOUNT
    with pytest.raises(AppError) as missing_mnt_exc:
        await sy_repo.execute_mount_remove_occ(
            ship_symbol="FITTER-1",
            agent_symbol="FITTER",
            waypoint_symbol=sy_wp.symbol,
            mount_symbol=ShipMountSymbol.MOUNT_LASER_CANNON_I,
            now=t0,
        )
    assert missing_mnt_exc.value.code == ErrorCode.SHIP_MISSING_MOUNT

    # Verify unified ledger recorded all 4 successful modifications
    mod_events = await sy_repo.list_ship_ledger_events(
        sy_wp.symbol, ship_symbol="FITTER-1", kind="MODIFICATION"
    )
    assert len(mod_events) == 4
    assert ship_repo is not None


async def test_modifications_require_docked_status_and_sufficient_credits(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(
        surreal_db,
        agent_symbol="BROKE",
        starting_credits=10,
        now=t0,
    )
    sy_repo = ShipyardRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    # Insufficient credits for module removal
    with pytest.raises(AppError) as broke_exc:
        await sy_repo.execute_module_remove_occ(
            ship_symbol="BROKE-1",
            agent_symbol="BROKE",
            waypoint_symbol=sy_wp.symbol,
            module_symbol=ShipModuleSymbol.MODULE_WARP_DRIVE_I,
            now=t0,
        )
    assert broke_exc.value.code == ErrorCode.MARKET_INSUFFICIENT_CREDITS

    # Put BROKE-1 IN_ORBIT -> SHIP_NOT_DOCKED
    s_rec = await ship_repo.get_ship_record("BROKE-1", now=t0)
    assert s_rec is not None
    await ship_repo.update_ship_nav_occ(
        "BROKE-1",
        expected_version=s_rec.version,
        new_nav=s_rec.ship.nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT}),
        now=t0,
    )
    with pytest.raises(AppError) as orbit_exc:
        await sy_repo.execute_mount_remove_occ(
            ship_symbol="BROKE-1",
            agent_symbol="BROKE",
            waypoint_symbol=sy_wp.symbol,
            mount_symbol=ShipMountSymbol.MOUNT_SURVEYOR_I,
            now=t0,
        )
    assert orbit_exc.value.code == ErrorCode.SHIP_NOT_DOCKED


async def test_purchase_lazy_presence_guard_and_concurrent_multi_ship_convergence(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(
        surreal_db,
        agent_symbol="FLEETER",
        starting_credits=500_000,
        now=t0,
    )
    sy_repo = ShipyardRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    other_wp = next(w for w in seeded["universe"].waypoints if w.symbol != sy_wp.symbol)
    other_rwp = ShipNavRouteWaypoint(
        symbol=other_wp.symbol,
        type=other_wp.type,
        systemSymbol=other_wp.systemSymbol,
        x=other_wp.x,
        y=other_wp.y,
    )
    sy_rwp = ShipNavRouteWaypoint(
        symbol=sy_wp.symbol,
        type=sy_wp.type,
        systemSymbol=sy_wp.systemSymbol,
        x=sy_wp.x,
        y=sy_wp.y,
    )

    # Move all FLEETER ships away from shipyard -> purchase fails with NO_SHIP_PRESENT
    for s in seeded["ships"]:
        s_rec = await ship_repo.get_ship_record(s.symbol, now=t0)
        assert s_rec is not None
        await ship_repo.update_ship_nav_occ(
            s.symbol,
            expected_version=s_rec.version,
            new_nav=ShipNav(
                systemSymbol=other_wp.systemSymbol,
                waypointSymbol=other_wp.symbol,
                route=ShipNavRoute(
                    origin=other_rwp,
                    destination=other_rwp,
                    departureTime=t0,
                    arrival=t0,
                ),
                status=ShipNavStatus.IN_ORBIT,
                flightMode=ShipNavFlightMode.CRUISE,
            ),
            now=t0,
        )

    sy_rec = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t0)
    agent_row = await agent_repo.get_agent_row("FLEETER")
    assert sy_rec is not None and sy_rec.shipyard.ships is not None and agent_row is not None
    listing = sy_rec.shipyard.ships[0]

    with pytest.raises(OCCConflictError) as no_pres_exc:
        await sy_repo.execute_purchase_ship_occ(
            waypoint_symbol=sy_wp.symbol,
            agent_symbol="FLEETER",
            expected_agent_version=int(agent_row["version"]),
            expected_shipyard_version=sy_rec.version,
            ship_type=listing.type,
            purchase_price=30_000,
            new_shipyard_ships=sy_rec.shipyard.ships,
            ship_listing=listing,
            waypoint=sy_wp,
            now=t0,
        )
    assert no_pres_exc.value.reason == "NO_SHIP_PRESENT"

    # Put FLEETER-1 IN_TRANSIT towards sy_wp arriving at t0 + 30s -> purchase at t0 + 30s succeeds lazily!
    s1_rec = await ship_repo.get_ship_record("FLEETER-1", now=t0)
    assert s1_rec is not None
    await ship_repo.update_ship_nav_occ(
        "FLEETER-1",
        expected_version=s1_rec.version,
        new_nav=ShipNav(
            systemSymbol=other_wp.systemSymbol,
            waypointSymbol=other_wp.symbol,
            route=ShipNavRoute(
                origin=other_rwp,
                destination=sy_rwp,
                departureTime=t0,
                arrival=t0 + timedelta(seconds=30),
            ),
            status=ShipNavStatus.IN_TRANSIT,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        now=t0,
    )

    t_arr = t0 + timedelta(seconds=30)

    # Unlisted shipType fails with CONFLICT:SHIPYARD
    all_types = set(ShipType)
    sold_types = {st.type for st in sy_rec.shipyard.shipTypes}
    unsold_candidates = list(all_types - sold_types)
    if unsold_candidates:
        with pytest.raises(OCCConflictError) as unsold_exc:
            await sy_repo.execute_purchase_ship_occ(
                waypoint_symbol=sy_wp.symbol,
                agent_symbol="FLEETER",
                expected_agent_version=int(agent_row["version"]),
                expected_shipyard_version=sy_rec.version,
                ship_type=unsold_candidates[0],
                purchase_price=30_000,
                new_shipyard_ships=sy_rec.shipyard.ships,
                ship_listing=listing,
                waypoint=sy_wp,
                now=t_arr,
            )
        assert unsold_exc.value.reason == "SHIPYARD"

    # Two concurrent purchases when credits suffice for BOTH must converge via `run_occ_transaction`
    # into FLEETER-3 and FLEETER-4 with zero collisions and exact credit accounting!
    async def _buy_one() -> Any:
        async def _op() -> Any:
            a_r = await agent_repo.get_agent_row("FLEETER")
            s_r = await sy_repo.get_shipyard_record(sy_wp.symbol, now=t_arr)
            assert a_r is not None and s_r is not None and s_r.shipyard.ships is not None
            return await sy_repo.execute_purchase_ship_occ(
                waypoint_symbol=sy_wp.symbol,
                agent_symbol="FLEETER",
                expected_agent_version=int(a_r["version"]),
                expected_shipyard_version=s_r.version,
                ship_type=listing.type,
                purchase_price=40_000,
                new_shipyard_ships=s_r.shipyard.ships,
                ship_listing=listing,
                waypoint=sy_wp,
                now=t_arr,
            )

        return await run_occ_transaction(_op, max_retries=5)

    b1, b2 = await asyncio.gather(_buy_one(), _buy_one())
    allocated_symbols = sorted([b1.ship.symbol, b2.ship.symbol])
    assert allocated_symbols == ["FLEETER-3", "FLEETER-4"]

    final_agent = await agent_repo.get_agent("FLEETER")
    assert final_agent is not None
    assert final_agent.credits == 500_000 - 80_000 == 420_000
    assert final_agent.shipCount == 4


async def test_mounting_points_limit_and_mount_remove_full_cargo_guard(
    surreal_db: AsyncSurreal,
) -> None:
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    seeded = await _seed_shipyard_world(
        surreal_db,
        agent_symbol="GUNNER",
        starting_credits=50_000,
        now=t0,
    )
    sy_repo = ShipyardRepository(surreal_db)
    sy_wp = seeded["shipyard_wp"]

    # Shrink frame.mountingPoints to 3 (already 3 mounts installed on COMMAND_FRIGATE)
    # and fill cargo to 40/40 so both mountingPoints install check and full-cargo mount remove check trigger!
    await surreal_db.query(
        """
        UPDATE $sid SET
            frame.mountingPoints = 3,
            cargo = {
                capacity: 40,
                units: 40,
                inventory: [
                    {symbol: 'MOUNT_TURRET_I', name: 'Rotary Turret I', description: 'Turret', units: 1},
                    {symbol: 'IRON_ORE', name: 'Iron Ore', description: 'Ore', units: 39}
                ]
            };
        """,
        {"sid": record_id("ship", "GUNNER-1")},
    )

    with pytest.raises(AppError) as mnt_pts_exc:
        await sy_repo.execute_mount_install_occ(
            ship_symbol="GUNNER-1",
            agent_symbol="GUNNER",
            waypoint_symbol=sy_wp.symbol,
            mount_symbol=ShipMountSymbol.MOUNT_TURRET_I,
            now=t0,
        )
    assert mnt_pts_exc.value.code == ErrorCode.VALIDATION_ERROR
    assert "mounting points" in mnt_pts_exc.value.message.lower()

    with pytest.raises(AppError) as full_cargo_exc:
        await sy_repo.execute_mount_remove_occ(
            ship_symbol="GUNNER-1",
            agent_symbol="GUNNER",
            waypoint_symbol=sy_wp.symbol,
            mount_symbol=ShipMountSymbol.MOUNT_SURVEYOR_I,
            now=t0,
        )
    assert full_cargo_exc.value.code == ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT

