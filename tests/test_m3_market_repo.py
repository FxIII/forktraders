"""Tests for M3 Block B: MarketRepository atomic SurrealQL transactions and OCC."""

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
from forktraders.db.repositories.base import OCCConflictError, run_occ_transaction
from forktraders.db.repositories.market_repo import (
    MarketRepository,
    add_cargo_item,
    remove_cargo_item,
)
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import Agent
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ActivityLevel,
    FactionSymbol,
    MarketTradeType,
    MarketTransactionType,
    ShipNavFlightMode,
    ShipNavStatus,
    ShipRole,
    SupplyLevel,
    TradeSymbol,
    WaypointTraitSymbol,
)
from forktraders.schemas.fleet import (
    Cooldown,
    Ship,
    ShipCargo,
    ShipCargoItem,
    ShipFuel,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
)
from forktraders.schemas.transactions import MarketTransaction
from forktraders.schemas.world import MarketTradeGood, Waypoint
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.onboarding import DefaultOnboardingSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator

IRON_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.IRON_ORE,
    name="Iron Ore",
    description="Raw iron ore extracted from asteroids.",
)
COPPER_ORE_GOOD = TradeGood(
    symbol=TradeSymbol.COPPER_ORE,
    name="Copper Ore",
    description="Raw copper ore extracted from asteroids.",
)
FUEL_GOOD = TradeGood(
    symbol=TradeSymbol.FUEL,
    name="Fuel",
    description="Refined starship fuel barrels.",
)


def _route_wp(wp: Waypoint) -> ShipNavRouteWaypoint:
    return ShipNavRouteWaypoint(
        symbol=wp.symbol,
        type=wp.type,
        systemSymbol=wp.systemSymbol,
        x=wp.x,
        y=wp.y,
    )


async def _seed_market_world(
    db: AsyncSurreal,
    *,
    now: datetime,
    agent_symbol: str = "TRADER",
    starting_credits: int = 10_000,
    ship_count: int = 2,
    cargo_capacity: int = 40,
) -> dict[str, Any]:
    """Seed a deterministic universe, guaranteed market & non-market waypoints, and an agent fleet."""
    settings = DefaultSimSettings(seed=101, system_count=2)
    universe = await DefaultUniverseGenerator(settings).generate(
        reset_id="reset-m3-market-test",
        now=now,
    )
    await bootstrap_universe(
        db,
        universe,
        reset_id="reset-m3-market-test",
        reset_date="2026-12-10",
        next_reset="2026-12-24T00:00:00Z",
        now=now,
        apply_ddl=False,
    )

    account_repo = AccountRepository(db)
    agent_repo = AgentRepository(db)
    universe_repo = UniverseRepository(db)

    # Pick a waypoint with a seeded market and one without a market (or create an explicit outpost)
    market_wp_symbol = universe.markets[0].waypoint_symbol
    market_wp = await universe_repo.get_waypoint_raw(market_wp_symbol)
    assert market_wp is not None

    # Ensure deterministic trade goods (IRON_ORE, COPPER_ORE, FUEL) exist on market_wp
    deterministic_goods = [
        MarketTradeGood(
            symbol=TradeSymbol.IRON_ORE,
            type=MarketTradeType.EXPORT,
            tradeVolume=20,
            supply=SupplyLevel.HIGH,
            activity=ActivityLevel.STRONG,
            purchasePrice=50,
            sellPrice=35,
        ),
        MarketTradeGood(
            symbol=TradeSymbol.COPPER_ORE,
            type=MarketTradeType.IMPORT,
            tradeVolume=20,
            supply=SupplyLevel.MODERATE,
            activity=ActivityLevel.GROWING,
            purchasePrice=80,
            sellPrice=60,
        ),
        MarketTradeGood(
            symbol=TradeSymbol.FUEL,
            type=MarketTradeType.EXCHANGE,
            tradeVolume=20,
            supply=SupplyLevel.ABUNDANT,
            activity=ActivityLevel.STRONG,
            purchasePrice=100,
            sellPrice=70,
        ),
    ]
    await db.query(
        """
        UPDATE $mid SET
            exports = $exports,
            imports = $imports,
            exchange = $exchange,
            trade_goods = $trade_goods,
            last_updated_at = $now_iso,
            version = 1;
        """,
        {
            "mid": record_id("market", market_wp.symbol),
            "exports": [IRON_ORE_GOOD.model_dump(mode="json")],
            "imports": [COPPER_ORE_GOOD.model_dump(mode="json")],
            "exchange": [FUEL_GOOD.model_dump(mode="json")],
            "trade_goods": [g.model_dump(mode="json") for g in deterministic_goods],
            "now_iso": now.isoformat(),
        },
    )

    # Find or create a barren waypoint in the same system WITHOUT a market record
    sys_wps = await universe_repo.list_system_waypoints_raw(market_wp.systemSymbol)
    market_symbols = {m.waypoint_symbol for m in universe.markets}
    barren_wp = next((w for w in sys_wps if w.symbol not in market_symbols), None)
    if barren_wp is None:
        barren_sym = f"{market_wp.systemSymbol}-BARREN1"
        await db.query(
            """
            CREATE $wid CONTENT {
                symbol: $sym,
                system: $sid,
                system_symbol: $sys_sym,
                type: 'ASTEROID',
                x: 42,
                y: -17,
                orbits: NONE,
                orbitals: [],
                faction: NONE,
                traits: [{ symbol: 'BARREN', name: 'Barren', description: 'Barren rock' }],
                modifiers: [],
                chart: NONE,
                is_under_construction: false,
                version: 1
            };
            """,
            {
                "wid": record_id("waypoint", barren_sym),
                "sid": record_id("system", market_wp.systemSymbol),
                "sym": barren_sym,
                "sys_sym": market_wp.systemSymbol,
            },
        )
        barren_wp = await universe_repo.get_waypoint_raw(barren_sym)
    else:
        # Ensure no MARKETPLACE trait or market record on barren_wp
        assert WaypointTraitSymbol.MARKETPLACE not in {t.symbol for t in barren_wp.traits}
    assert barren_wp is not None

    account = await account_repo.create_account(
        email=f"{agent_symbol.lower()}@example.com",
        now=now,
    )
    faction = await universe_repo.get_faction(FactionSymbol.COSMIC.value)
    assert faction is not None
    faction_wps = await universe_repo.list_faction_waypoints(FactionSymbol.COSMIC.value)
    plan = await DefaultOnboardingSimulator(settings).plan_agent_onboarding(
        agent_symbol=agent_symbol,
        faction=faction,
        faction_waypoints=faction_wps,
        ship_templates=universe.ship_templates,
        now=now,
    )
    tmpl = plan.starting_ships[0].template
    r_wp = _route_wp(market_wp)

    ships: list[Ship] = []
    for idx in range(1, ship_count + 1):
        ship_sym = f"{agent_symbol}-{idx}"
        ships.append(
            Ship(
                symbol=ship_sym,
                registration={
                    "name": ship_sym,
                    "factionSymbol": faction.symbol.value,
                    "role": ShipRole.COMMAND if idx == 1 else ShipRole.HAULER,
                },
                nav=ShipNav(
                    systemSymbol=market_wp.systemSymbol,
                    waypointSymbol=market_wp.symbol,
                    route=ShipNavRoute(
                        destination=r_wp,
                        origin=r_wp,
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
                cargo=ShipCargo(capacity=cargo_capacity, units=0, inventory=[]),
                fuel=ShipFuel(current=400, capacity=400),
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
        headquarters=market_wp.symbol,
        credits=starting_credits,
        startingFaction=faction.symbol.value,
        shipCount=len(ships),
    )
    await agent_repo.create_registered_agent(
        account_id=account["id"],
        agent=agent,
        reset_id="reset-m3-market-test",
        ships=ships,
        contract=None,
        initial_faction_reputation=0,
        visited_systems=[market_wp.systemSymbol],
        now=now,
    )

    return {
        "universe": universe,
        "agent": agent,
        "ships": ships,
        "market_wp": market_wp,
        "barren_wp": barren_wp,
    }


def test_market_repo_layer_boundaries() -> None:
    """Ensure `market_repo.py` strictly obeys `db/` layer dependency boundaries."""
    repo_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "forktraders"
        / "db"
        / "repositories"
        / "market_repo.py"
    )
    tree = ast.parse(repo_path.read_text(encoding="utf-8"))
    forbidden_prefixes = (
        "fastapi",
        "forktraders.api",
        "forktraders.services",
        "forktraders.sim",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_prefixes), (
                    f"Forbidden import {alias.name} in market_repo.py"
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden_prefixes), (
                f"Forbidden import {node.module} in market_repo.py"
            )


async def test_get_market_supply_chain_and_lazy_ship_presence(surreal_db: AsyncSurreal) -> None:
    """Verify `get_market_record`, `get_supply_chain`, and lazy `has_agent_ship_present` fog-of-war."""
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    ctx = await _seed_market_world(surreal_db, now=t0, ship_count=1)
    market_wp: Waypoint = ctx["market_wp"]
    barren_wp: Waypoint = ctx["barren_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # Missing market returns None
    assert await market_repo.get_market_record(barren_wp.symbol) is None
    assert await market_repo.get_market(barren_wp.symbol) is None

    # Record includes last_updated_at and version
    rec = await market_repo.get_market_record(market_wp.symbol)
    assert rec is not None
    assert rec.symbol == market_wp.symbol
    assert rec.system_symbol == market_wp.systemSymbol
    assert rec.version == 1
    assert rec.last_updated_at == t0
    assert len(rec.trade_goods) == 3

    # Supply chain loaded from supply_chain:active
    supply_chain = await market_repo.get_supply_chain()
    assert isinstance(supply_chain, dict)
    assert len(supply_chain) > 0
    for k, vals in supply_chain.items():
        assert isinstance(k, str)
        assert isinstance(vals, list)

    # 1) DOCKED at market_wp -> present, details visible
    assert await market_repo.has_agent_ship_present("TRADER", market_wp.symbol, now=t0) is True
    full_market = await market_repo.get_market(market_wp.symbol, agent_symbol="TRADER", now=t0)
    assert full_market is not None
    assert full_market.tradeGoods is not None
    assert len(full_market.tradeGoods) == 3
    assert full_market.transactions == []

    # Different agent without ships -> not present, fog-of-war hides tradeGoods & transactions
    assert await market_repo.has_agent_ship_present("STRANGER", market_wp.symbol, now=t0) is False
    fog_market = await market_repo.get_market(market_wp.symbol, agent_symbol="STRANGER", now=t0)
    assert fog_market is not None
    assert len(fog_market.exports) == 1
    assert len(fog_market.imports) == 1
    assert len(fog_market.exchange) == 1
    assert fog_market.tradeGoods is None
    assert fog_market.transactions is None

    # 2) Move TRADER-1 into IN_TRANSIT departing market_wp -> barren_wp: NOT present at market_wp!
    ship_rec = await ship_repo.get_ship_record("TRADER-1", now=t0)
    assert ship_rec is not None
    transit_away = ShipNav(
        systemSymbol=market_wp.systemSymbol,
        waypointSymbol=barren_wp.symbol,
        route=ShipNavRoute(
            origin=_route_wp(market_wp),
            destination=_route_wp(barren_wp),
            departureTime=t0,
            arrival=t0 + timedelta(seconds=60),
        ),
        status=ShipNavStatus.IN_TRANSIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    ship_rec = await ship_repo.update_ship_nav_occ(
        "TRADER-1",
        expected_version=ship_rec.version,
        new_nav=transit_away,
        now=t0,
    )
    assert await market_repo.has_agent_ship_present("TRADER", market_wp.symbol, now=t0) is False

    # 3) Move TRADER-1 into IN_TRANSIT returning barren_wp -> market_wp arriving at t0 + 120s
    arrival_time = t0 + timedelta(seconds=120)
    transit_to_market = ShipNav(
        systemSymbol=market_wp.systemSymbol,
        waypointSymbol=market_wp.symbol,
        route=ShipNavRoute(
            origin=_route_wp(barren_wp),
            destination=_route_wp(market_wp),
            departureTime=t0 + timedelta(seconds=60),
            arrival=arrival_time,
        ),
        status=ShipNavStatus.IN_TRANSIT,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    await ship_repo.update_ship_nav_occ(
        "TRADER-1",
        expected_version=ship_rec.version,
        new_nav=transit_to_market,
        now=t0 + timedelta(seconds=60),
    )

    # Before arrival (t0 + 119s): NOT present -> fog-of-war hides tradeGoods
    before_arrival = arrival_time - timedelta(seconds=1)
    assert (
        await market_repo.has_agent_ship_present("TRADER", market_wp.symbol, now=before_arrival)
        is False
    )
    hidden = await market_repo.get_market(
        market_wp.symbol,
        agent_symbol="TRADER",
        now=before_arrival,
    )
    assert hidden is not None and hidden.tradeGoods is None and hidden.transactions is None

    # At exact arrival (t0 + 120s) WITHOUT reconciling ship first: lazily visible!
    assert (
        await market_repo.has_agent_ship_present("TRADER", market_wp.symbol, now=arrival_time)
        is True
    )
    visible = await market_repo.get_market(
        market_wp.symbol,
        agent_symbol="TRADER",
        now=arrival_time,
    )
    assert visible is not None
    assert visible.tradeGoods is not None and len(visible.tradeGoods) == 3
    assert visible.transactions == []


async def test_update_market_evolution_occ(surreal_db: AsyncSurreal) -> None:
    """Verify `update_market_evolution_occ` updates goods/timestamp/version and guards OCC."""
    t0 = datetime(2026, 12, 10, 13, 0, 0, tzinfo=UTC)
    ctx = await _seed_market_world(surreal_db, now=t0, ship_count=1)
    market_wp: Waypoint = ctx["market_wp"]

    market_repo = MarketRepository(surreal_db)
    rec = await market_repo.get_market_record(market_wp.symbol)
    assert rec is not None

    evolved_goods = [
        g.model_copy(update={"purchasePrice": g.purchasePrice + 15, "sellPrice": g.sellPrice + 10})
        for g in rec.trade_goods
    ]
    t1 = t0 + timedelta(minutes=15)
    updated = await market_repo.update_market_evolution_occ(
        market_wp.symbol,
        expected_version=rec.version,
        expected_last_updated_at=rec.last_updated_at,
        new_trade_goods=evolved_goods,
        now=t1,
    )
    assert updated.version == 2
    assert updated.last_updated_at == t1
    assert updated.trade_goods[0].purchasePrice == rec.trade_goods[0].purchasePrice + 15

    # Stale version fails with OCCConflictError("MARKET")
    with pytest.raises(OCCConflictError) as exc_info:
        await market_repo.update_market_evolution_occ(
            market_wp.symbol,
            expected_version=1,
            new_trade_goods=rec.trade_goods,
            now=t1 + timedelta(minutes=5),
        )
    assert exc_info.value.reason == "MARKET"

    # Correct version but stale expected_last_updated_at also fails with OCCConflictError("MARKET")
    with pytest.raises(OCCConflictError) as exc_info2:
        await market_repo.update_market_evolution_occ(
            market_wp.symbol,
            expected_version=2,
            expected_last_updated_at=t0,
            new_trade_goods=rec.trade_goods,
            now=t1 + timedelta(minutes=5),
        )
    assert exc_info2.value.reason == "MARKET"


async def test_execute_purchase_and_sell_occ_with_transactions_and_rollbacks(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify atomic purchase, sell, transaction pagination, and full rollback on OCC/precondition failure."""
    t0 = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
    ctx = await _seed_market_world(
        surreal_db,
        now=t0,
        starting_credits=1_000,
        ship_count=1,
        cargo_capacity=25,
    )
    market_wp: Waypoint = ctx["market_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)

    ship_rec = await ship_repo.get_ship_record("TRADER-1", now=t0)
    market_rec = await market_repo.get_market_record(market_wp.symbol)
    agent_row = await agent_repo.get_agent_row("TRADER")
    assert ship_rec is not None and market_rec is not None and agent_row is not None

    # 1) Purchase 10 IRON_ORE at 50/unit = 500 credits
    new_cargo = add_cargo_item(ship_rec.ship.cargo, IRON_ORE_GOOD, 10)
    updated_goods = [
        g.model_copy(update={"purchasePrice": 55}) if g.symbol == TradeSymbol.IRON_ORE else g
        for g in market_rec.trade_goods
    ]
    purchase_tx = MarketTransaction(
        waypointSymbol=market_wp.symbol,
        shipSymbol="TRADER-1",
        tradeSymbol=TradeSymbol.IRON_ORE.value,
        type=MarketTransactionType.PURCHASE,
        units=10,
        pricePerUnit=50,
        totalPrice=500,
        timestamp=t0 + timedelta(seconds=10),
    )
    p_res = await market_repo.execute_purchase_occ(
        agent_symbol="TRADER",
        agent_version=int(agent_row["version"]),
        ship_symbol="TRADER-1",
        ship_version=ship_rec.version,
        waypoint_symbol=market_wp.symbol,
        market_version=market_rec.version,
        new_cargo=new_cargo,
        new_trade_goods=updated_goods,
        transaction=purchase_tx,
        now=t0 + timedelta(seconds=10),
    )
    assert p_res.agent.credits == 500
    assert p_res.agent_version == 2
    assert p_res.ship_record.version == 2
    assert p_res.cargo.units == 10
    assert p_res.cargo.inventory[0].symbol == TradeSymbol.IRON_ORE
    assert p_res.cargo.inventory[0].units == 10
    assert p_res.market_record.version == 2
    assert p_res.market_record.trade_goods[0].purchasePrice == 55

    # 2) Attempt purchase with insufficient credits (600 > 500 remaining): MUST rollback ship & market!
    over_budget_cargo = add_cargo_item(p_res.cargo, IRON_ORE_GOOD, 12)
    over_budget_tx = MarketTransaction(
        waypointSymbol=market_wp.symbol,
        shipSymbol="TRADER-1",
        tradeSymbol=TradeSymbol.IRON_ORE.value,
        type=MarketTransactionType.PURCHASE,
        units=12,
        pricePerUnit=50,
        totalPrice=600,
        timestamp=t0 + timedelta(seconds=20),
    )
    with pytest.raises(OCCConflictError) as exc_agent:
        await market_repo.execute_purchase_occ(
            agent_symbol="TRADER",
            agent_version=p_res.agent_version,
            ship_symbol="TRADER-1",
            ship_version=p_res.ship_record.version,
            waypoint_symbol=market_wp.symbol,
            market_version=p_res.market_record.version,
            new_cargo=over_budget_cargo,
            new_trade_goods=updated_goods,
            transaction=over_budget_tx,
            now=t0 + timedelta(seconds=20),
        )
    assert exc_agent.value.reason == "AGENT"

    # Verify ship cargo, versions, and transaction log were rolled back untouched
    after_fail_ship = await ship_repo.get_ship_record("TRADER-1", now=t0)
    after_fail_mkt = await market_repo.get_market_record(market_wp.symbol)
    assert after_fail_ship is not None and after_fail_ship.version == 2
    assert after_fail_ship.ship.cargo.units == 10
    assert after_fail_mkt is not None and after_fail_mkt.version == 2
    txs_after_fail = await market_repo.get_recent_transactions(market_wp.symbol)
    assert len(txs_after_fail) == 1

    # 3) Attempt purchase exceeding cargo capacity raises SHIP_CARGO_EXCEEDS_LIMIT
    with pytest.raises(AppError) as exc_cap:
        add_cargo_item(p_res.cargo, IRON_ORE_GOOD, 20)
    assert exc_cap.value.code == ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT

    # 4) Attempt purchase with stale market_version: MUST rollback ship & agent credits!
    small_cargo = add_cargo_item(p_res.cargo, IRON_ORE_GOOD, 2)
    small_tx = MarketTransaction(
        waypointSymbol=market_wp.symbol,
        shipSymbol="TRADER-1",
        tradeSymbol=TradeSymbol.IRON_ORE.value,
        type=MarketTransactionType.PURCHASE,
        units=2,
        pricePerUnit=55,
        totalPrice=110,
        timestamp=t0 + timedelta(seconds=25),
    )
    with pytest.raises(OCCConflictError) as exc_mkt:
        await market_repo.execute_purchase_occ(
            agent_symbol="TRADER",
            agent_version=p_res.agent_version,
            ship_symbol="TRADER-1",
            ship_version=p_res.ship_record.version,
            waypoint_symbol=market_wp.symbol,
            market_version=1,  # stale!
            new_cargo=small_cargo,
            new_trade_goods=updated_goods,
            transaction=small_tx,
            now=t0 + timedelta(seconds=25),
        )
    assert exc_mkt.value.reason == "MARKET"
    agent_after_mkt_fail = await agent_repo.get_agent("TRADER")
    assert agent_after_mkt_fail is not None and agent_after_mkt_fail.credits == 500

    # 5) Sell 6 IRON_ORE at 40/unit = +240 credits (4 IRON_ORE remain)
    cargo_after_partial_sell = remove_cargo_item(p_res.cargo, TradeSymbol.IRON_ORE, 6)
    sell_goods = [
        g.model_copy(update={"sellPrice": 38}) if g.symbol == TradeSymbol.IRON_ORE else g
        for g in p_res.market_record.trade_goods
    ]
    sell_tx_1 = MarketTransaction(
        waypointSymbol=market_wp.symbol,
        shipSymbol="TRADER-1",
        tradeSymbol=TradeSymbol.IRON_ORE.value,
        type=MarketTransactionType.SELL,
        units=6,
        pricePerUnit=40,
        totalPrice=240,
        timestamp=t0 + timedelta(seconds=30),
    )
    s_res1 = await market_repo.execute_sell_occ(
        agent_symbol="TRADER",
        agent_version=p_res.agent_version,
        ship_symbol="TRADER-1",
        ship_version=p_res.ship_record.version,
        waypoint_symbol=market_wp.symbol,
        market_version=p_res.market_record.version,
        new_cargo=cargo_after_partial_sell,
        new_trade_goods=sell_goods,
        transaction=sell_tx_1,
        now=t0 + timedelta(seconds=30),
    )
    assert s_res1.agent.credits == 740
    assert s_res1.cargo.units == 4
    assert s_res1.cargo.inventory[0].units == 4

    # 6) Sell remaining 4 IRON_ORE -> inventory becomes empty []
    cargo_empty = remove_cargo_item(s_res1.cargo, TradeSymbol.IRON_ORE, 4)
    sell_tx_2 = MarketTransaction(
        waypointSymbol=market_wp.symbol,
        shipSymbol="TRADER-1",
        tradeSymbol=TradeSymbol.IRON_ORE.value,
        type=MarketTransactionType.SELL,
        units=4,
        pricePerUnit=38,
        totalPrice=152,
        timestamp=t0 + timedelta(seconds=40),
    )
    s_res2 = await market_repo.execute_sell_occ(
        agent_symbol="TRADER",
        agent_version=s_res1.agent_version,
        ship_symbol="TRADER-1",
        ship_version=s_res1.ship_record.version,
        waypoint_symbol=market_wp.symbol,
        market_version=s_res1.market_record.version,
        new_cargo=cargo_empty,
        new_trade_goods=sell_goods,
        transaction=sell_tx_2,
        now=t0 + timedelta(seconds=40),
    )
    assert s_res2.agent.credits == 892
    assert s_res2.cargo.units == 0
    assert s_res2.cargo.inventory == []

    # 7) Verify recent & paginated market transactions (ordered timestamp DESC)
    recent = await market_repo.get_recent_transactions(market_wp.symbol, limit=10)
    assert [tx.units for tx in recent] == [4, 6, 10]
    assert [tx.type for tx in recent] == [
        MarketTransactionType.SELL,
        MarketTransactionType.SELL,
        MarketTransactionType.PURCHASE,
    ]

    since_filtered = await market_repo.get_recent_transactions(
        market_wp.symbol,
        since=t0 + timedelta(seconds=30),
    )
    assert [tx.units for tx in since_filtered] == [4, 6]

    page1, total = await market_repo.list_market_transactions(market_wp.symbol, page=1, limit=2)
    page2, total2 = await market_repo.list_market_transactions(market_wp.symbol, page=2, limit=2)
    assert total == 3 and total2 == 3
    assert [tx.units for tx in page1] == [4, 6]
    assert [tx.units for tx in page2] == [10]


async def test_execute_refuel_occ_market_and_from_cargo_without_marketplace(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify both `MARKETPLACE` refuel and `from_cargo=True` refuel at a waypoint without `MARKETPLACE`."""
    t0 = datetime(2026, 12, 10, 15, 0, 0, tzinfo=UTC)
    ctx = await _seed_market_world(surreal_db, now=t0, starting_credits=1_000, ship_count=1)
    market_wp: Waypoint = ctx["market_wp"]
    barren_wp: Waypoint = ctx["barren_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)

    # Drain ship fuel to 150/400 and buy 2 FUEL barrels into cargo first
    await surreal_db.query(
        """
        UPDATE $sid SET
            fuel = { current: 150, capacity: 400 },
            cargo = $cargo;
        """,
        {
            "sid": record_id("ship", "TRADER-1"),
            "cargo": ShipCargo(
                capacity=40,
                units=3,
                inventory=[
                    ShipCargoItem(
                        symbol=TradeSymbol.FUEL,
                        name=FUEL_GOOD.name,
                        description=FUEL_GOOD.description,
                        units=3,
                    )
                ],
            ).model_dump(mode="json"),
        },
    )

    # Part A: Market refuel (`from_cargo=False`) at market_wp (1 barrel = +100 fuel -> 250/400, cost 100)
    ship_rec = await ship_repo.get_ship_record("TRADER-1", now=t0)
    market_rec = await market_repo.get_market_record(market_wp.symbol)
    agent_row = await agent_repo.get_agent_row("TRADER")
    assert ship_rec is not None and market_rec is not None and agent_row is not None

    refuel_tx = MarketTransaction(
        waypointSymbol=market_wp.symbol,
        shipSymbol="TRADER-1",
        tradeSymbol=TradeSymbol.FUEL.value,
        type=MarketTransactionType.PURCHASE,
        units=1,
        pricePerUnit=100,
        totalPrice=100,
        timestamp=t0 + timedelta(seconds=5),
    )
    mkt_refuel = await market_repo.execute_refuel_occ(
        agent_symbol="TRADER",
        agent_version=int(agent_row["version"]),
        ship_symbol="TRADER-1",
        ship_version=ship_rec.version,
        waypoint_symbol=market_wp.symbol,
        market_version=market_rec.version,
        new_fuel=ShipFuel(current=250, capacity=400),
        fuel_cargo_units=1,
        from_cargo=False,
        new_trade_goods=market_rec.trade_goods,
        transaction=refuel_tx,
        now=t0 + timedelta(seconds=5),
    )
    assert mkt_refuel.agent.credits == 900
    assert mkt_refuel.fuel.current == 250
    assert mkt_refuel.cargo.units == 3  # ship cargo untouched by market refuel
    assert mkt_refuel.market_record is not None and mkt_refuel.market_record.version == 2
    assert mkt_refuel.transaction.totalPrice == 100

    # Part B: Move TRADER-1 DOCKED at barren_wp (which has NO `market:<barren_wp>` record!)
    assert await market_repo.get_market_record(barren_wp.symbol) is None
    docked_barren_nav = ShipNav(
        systemSymbol=barren_wp.systemSymbol,
        waypointSymbol=barren_wp.symbol,
        route=ShipNavRoute(
            origin=_route_wp(market_wp),
            destination=_route_wp(barren_wp),
            departureTime=t0 + timedelta(seconds=10),
            arrival=t0 + timedelta(seconds=20),
        ),
        status=ShipNavStatus.DOCKED,
        flightMode=ShipNavFlightMode.CRUISE,
    )
    moved_ship = await ship_repo.update_ship_nav_occ(
        "TRADER-1",
        expected_version=mkt_refuel.ship_record.version,
        new_nav=docked_barren_nav,
        now=t0 + timedelta(seconds=20),
    )

    # Refuel `from_cargo=True` consuming 2 FUEL barrels (+200 fuel, capped at 400/400) at cost 0!
    cargo_after_refuel = remove_cargo_item(moved_ship.ship.cargo, TradeSymbol.FUEL, 2)
    cargo_refuel = await market_repo.execute_refuel_occ(
        agent_symbol="TRADER",
        ship_symbol="TRADER-1",
        ship_version=moved_ship.version,
        waypoint_symbol=barren_wp.symbol,
        new_fuel=ShipFuel(current=400, capacity=400),
        fuel_cargo_units=2,
        from_cargo=True,
        new_cargo=cargo_after_refuel,
        now=t0 + timedelta(seconds=25),
    )
    assert cargo_refuel.agent.credits == 900  # 0 cost
    assert cargo_refuel.fuel.current == 400
    assert cargo_refuel.cargo.units == 1
    assert cargo_refuel.cargo.inventory[0].units == 1
    assert cargo_refuel.market_record is None
    assert cargo_refuel.transaction.waypointSymbol == barren_wp.symbol
    assert cargo_refuel.transaction.shipSymbol == "TRADER-1"
    assert cargo_refuel.transaction.tradeSymbol == TradeSymbol.FUEL.value
    assert cargo_refuel.transaction.type == MarketTransactionType.PURCHASE
    assert cargo_refuel.transaction.units == 2
    assert cargo_refuel.transaction.pricePerUnit == 0
    assert cargo_refuel.transaction.totalPrice == 0

    # Confirm 0-cost MarketTransaction was persisted in SurrealDB at barren_wp
    barren_txs = await market_repo.get_recent_transactions(barren_wp.symbol)
    assert len(barren_txs) == 1
    assert barren_txs[0].totalPrice == 0
    assert barren_txs[0].pricePerUnit == 0
    assert barren_txs[0].units == 2

    # Part C: Refuel while IN_ORBIT fails with OCCConflictError("SHIP")
    orbit_nav = docked_barren_nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT})
    orbit_ship = await ship_repo.update_ship_nav_occ(
        "TRADER-1",
        expected_version=cargo_refuel.ship_record.version,
        new_nav=orbit_nav,
        now=t0 + timedelta(seconds=30),
    )
    with pytest.raises(OCCConflictError) as exc_orbit:
        await market_repo.execute_refuel_occ(
            agent_symbol="TRADER",
            ship_symbol="TRADER-1",
            ship_version=orbit_ship.version,
            waypoint_symbol=barren_wp.symbol,
            new_fuel=ShipFuel(current=400, capacity=400),
            fuel_cargo_units=1,
            from_cargo=True,
            new_cargo=remove_cargo_item(orbit_ship.ship.cargo, TradeSymbol.FUEL, 1),
            now=t0 + timedelta(seconds=35),
        )
    assert exc_orbit.value.reason == "SHIP"


async def test_execute_jettison_and_transfer_occ_with_dual_ship_rollback(
    surreal_db: AsyncSurreal,
) -> None:
    """Verify `execute_jettison_occ` and 2-ship `execute_transfer_occ` including atomic rollback on `ship_to` conflict."""
    t0 = datetime(2026, 12, 10, 16, 0, 0, tzinfo=UTC)
    ctx = await _seed_market_world(
        surreal_db,
        now=t0,
        ship_count=2,
        cargo_capacity=20,
    )
    market_wp: Waypoint = ctx["market_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    # Seed TRADER-1 with 15 IRON_ORE and TRADER-2 with 5 COPPER_ORE
    await surreal_db.query(
        """
        UPDATE $s1 SET cargo = $c1;
        UPDATE $s2 SET cargo = $c2;
        """,
        {
            "s1": record_id("ship", "TRADER-1"),
            "c1": ShipCargo(
                capacity=20,
                units=15,
                inventory=[
                    ShipCargoItem(
                        symbol=TradeSymbol.IRON_ORE,
                        name=IRON_ORE_GOOD.name,
                        description=IRON_ORE_GOOD.description,
                        units=15,
                    )
                ],
            ).model_dump(mode="json"),
            "s2": record_id("ship", "TRADER-2"),
            "c2": ShipCargo(
                capacity=20,
                units=5,
                inventory=[
                    ShipCargoItem(
                        symbol=TradeSymbol.COPPER_ORE,
                        name=COPPER_ORE_GOOD.name,
                        description=COPPER_ORE_GOOD.description,
                        units=5,
                    )
                ],
            ).model_dump(mode="json"),
        },
    )

    s1 = await ship_repo.get_ship_record("TRADER-1", now=t0)
    s2 = await ship_repo.get_ship_record("TRADER-2", now=t0)
    assert s1 is not None and s2 is not None

    # 1) Jettison 3 IRON_ORE from TRADER-1 -> 12 remain
    s1_after_jettison = await market_repo.execute_jettison_occ(
        agent_symbol="TRADER",
        ship_symbol="TRADER-1",
        ship_version=s1.version,
        trade_symbol=TradeSymbol.IRON_ORE,
        units=3,
        new_cargo=remove_cargo_item(s1.ship.cargo, TradeSymbol.IRON_ORE, 3),
        now=t0,
    )
    assert s1_after_jettison.version == 2
    assert s1_after_jettison.ship.cargo.units == 12

    # 2) Attempt transfer with STALE `to_ship_version`: MUST rollback TRADER-1 (`from_ship`)!
    proposed_from = remove_cargo_item(s1_after_jettison.ship.cargo, TradeSymbol.IRON_ORE, 7)
    proposed_to = add_cargo_item(s2.ship.cargo, IRON_ORE_GOOD, 7)
    with pytest.raises(OCCConflictError) as exc_to:
        await market_repo.execute_transfer_occ(
            agent_symbol="TRADER",
            from_ship_symbol="TRADER-1",
            from_ship_version=s1_after_jettison.version,
            to_ship_symbol="TRADER-2",
            to_ship_version=99,  # stale version on ship_to!
            waypoint_symbol=market_wp.symbol,
            expected_status=ShipNavStatus.DOCKED,
            trade_symbol=TradeSymbol.IRON_ORE,
            units=7,
            new_from_cargo=proposed_from,
            new_to_cargo=proposed_to,
            now=t0,
        )
    assert exc_to.value.reason == "SHIP_TO"

    # Confirm TRADER-1 was NOT decremented or version-bumped!
    s1_check = await ship_repo.get_ship_record("TRADER-1", now=t0)
    assert s1_check is not None
    assert s1_check.version == 2
    assert s1_check.ship.cargo.units == 12

    # 3) Attempt transfer when TRADER-2 is IN_ORBIT while TRADER-1 is DOCKED -> rolls back!
    s2_orbit = await ship_repo.update_ship_nav_occ(
        "TRADER-2",
        expected_version=s2.version,
        new_nav=s2.ship.nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT}),
        now=t0,
    )
    with pytest.raises(OCCConflictError) as exc_status:
        await market_repo.execute_transfer_occ(
            agent_symbol="TRADER",
            from_ship_symbol="TRADER-1",
            from_ship_version=s1_check.version,
            to_ship_symbol="TRADER-2",
            to_ship_version=s2_orbit.version,
            waypoint_symbol=market_wp.symbol,
            expected_status=ShipNavStatus.DOCKED,
            trade_symbol=TradeSymbol.IRON_ORE,
            units=7,
            new_from_cargo=proposed_from,
            new_to_cargo=proposed_to,
            now=t0,
        )
    assert exc_status.value.reason == "SHIP_TO"
    s1_check2 = await ship_repo.get_ship_record("TRADER-1", now=t0)
    assert s1_check2 is not None and s1_check2.ship.cargo.units == 12 and s1_check2.version == 2

    # 4) Bring TRADER-1 into IN_ORBIT too and execute valid IN_ORBIT 2-ship transfer of 7 IRON_ORE
    s1_orbit = await ship_repo.update_ship_nav_occ(
        "TRADER-1",
        expected_version=s1_check2.version,
        new_nav=s1_check2.ship.nav.model_copy(update={"status": ShipNavStatus.IN_ORBIT}),
        now=t0,
    )
    xfer_res = await market_repo.execute_transfer_occ(
        agent_symbol="TRADER",
        from_ship_symbol="TRADER-1",
        from_ship_version=s1_orbit.version,
        to_ship_symbol="TRADER-2",
        to_ship_version=s2_orbit.version,
        waypoint_symbol=market_wp.symbol,
        expected_status=ShipNavStatus.IN_ORBIT,
        trade_symbol=TradeSymbol.IRON_ORE,
        units=7,
        new_from_cargo=proposed_from,
        new_to_cargo=proposed_to,
        now=t0,
    )
    assert xfer_res.from_ship_record.version == s1_orbit.version + 1
    assert xfer_res.to_ship_record.version == s2_orbit.version + 1
    assert xfer_res.cargo.units == 5
    assert xfer_res.to_ship_record.ship.cargo.units == 12
    to_by_sym = {i.symbol: i.units for i in xfer_res.to_ship_record.ship.cargo.inventory}
    assert to_by_sym == {TradeSymbol.COPPER_ORE: 5, TradeSymbol.IRON_ORE: 7}


async def test_concurrent_purchases_prevent_credit_double_spend(surreal_db: AsyncSurreal) -> None:
    """Concurrent `execute_purchase_occ` across 4 ships with limited credits must never double-spend."""
    t0 = datetime(2026, 12, 10, 17, 0, 0, tzinfo=UTC)
    # 500 credits total; each ship tries to spend 200 credits (4 units * 50) -> at most 2 can succeed!
    ctx = await _seed_market_world(
        surreal_db,
        now=t0,
        starting_credits=500,
        ship_count=4,
        cargo_capacity=40,
    )
    market_wp: Waypoint = ctx["market_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)

    async def buy_for_ship(ship_symbol: str) -> str:
        async def _attempt() -> str:
            s_rec = await ship_repo.get_ship_record(ship_symbol, now=t0)
            m_rec = await market_repo.get_market_record(market_wp.symbol)
            a_row = await agent_repo.get_agent_row("TRADER")
            assert s_rec is not None and m_rec is not None and a_row is not None

            credits = int(a_row["credits"])
            if credits < 200:
                raise AppError(
                    ErrorCode.MARKET_INSUFFICIENT_CREDITS,
                    "Insufficient credits",
                    status_code=400,
                )

            new_cargo = add_cargo_item(s_rec.ship.cargo, IRON_ORE_GOOD, 4)
            tx = MarketTransaction(
                waypointSymbol=market_wp.symbol,
                shipSymbol=ship_symbol,
                tradeSymbol=TradeSymbol.IRON_ORE.value,
                type=MarketTransactionType.PURCHASE,
                units=4,
                pricePerUnit=50,
                totalPrice=200,
                timestamp=t0,
            )
            await market_repo.execute_purchase_occ(
                agent_symbol="TRADER",
                agent_version=int(a_row["version"]),
                ship_symbol=ship_symbol,
                ship_version=s_rec.version,
                waypoint_symbol=market_wp.symbol,
                market_version=m_rec.version,
                new_cargo=new_cargo,
                new_trade_goods=m_rec.trade_goods,
                transaction=tx,
                now=t0,
            )
            return ship_symbol

        return await run_occ_transaction(_attempt, max_retries=6, base_delay=0.002)

    outcomes = await asyncio.gather(
        *(buy_for_ship(f"TRADER-{idx}") for idx in range(1, 5)),
        return_exceptions=True,
    )
    successes = [o for o in outcomes if isinstance(o, str)]
    insufficient = [
        o
        for o in outcomes
        if isinstance(o, AppError) and o.code == ErrorCode.MARKET_INSUFFICIENT_CREDITS
    ]
    assert len(successes) == 2
    assert len(insufficient) == 2

    final_agent = await agent_repo.get_agent("TRADER")
    assert final_agent is not None
    assert final_agent.credits == 100  # 500 - 2 * 200

    ships, _ = await ship_repo.list_agent_ships("TRADER", limit=10, now=t0)
    total_cargo_bought = sum(s.cargo.units for s in ships)
    assert total_cargo_bought == 8  # 2 * 4 units

    txs = await market_repo.get_recent_transactions(market_wp.symbol, limit=10)
    assert len(txs) == 2


async def test_concurrent_transfers_enforce_capacity_and_cargo_conservation(
    surreal_db: AsyncSurreal,
) -> None:
    """Two source ships concurrently transferring into one target ship must conserve cargo and respect capacity."""
    t0 = datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC)
    # 3 ships, each capacity 10. TRADER-1 has 8 IRON_ORE, TRADER-2 has 8 IRON_ORE, TRADER-3 has 0.
    # Both TRADER-1 and TRADER-2 try to transfer 6 units into TRADER-3 (capacity 10) concurrently -> only ONE fits!
    ctx = await _seed_market_world(
        surreal_db,
        now=t0,
        ship_count=3,
        cargo_capacity=10,
    )
    market_wp: Waypoint = ctx["market_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)

    seeded_cargo = ShipCargo(
        capacity=10,
        units=8,
        inventory=[
            ShipCargoItem(
                symbol=TradeSymbol.IRON_ORE,
                name=IRON_ORE_GOOD.name,
                description=IRON_ORE_GOOD.description,
                units=8,
            )
        ],
    ).model_dump(mode="json")
    await surreal_db.query(
        """
        UPDATE $s1 SET cargo = $cargo;
        UPDATE $s2 SET cargo = $cargo;
        """,
        {
            "s1": record_id("ship", "TRADER-1"),
            "s2": record_id("ship", "TRADER-2"),
            "cargo": seeded_cargo,
        },
    )

    async def transfer_six(from_sym: str) -> str:
        async def _attempt() -> str:
            src = await ship_repo.get_ship_record(from_sym, now=t0)
            dst = await ship_repo.get_ship_record("TRADER-3", now=t0)
            assert src is not None and dst is not None
            new_from = remove_cargo_item(src.ship.cargo, TradeSymbol.IRON_ORE, 6)
            new_to = add_cargo_item(dst.ship.cargo, IRON_ORE_GOOD, 6)
            await market_repo.execute_transfer_occ(
                agent_symbol="TRADER",
                from_ship_symbol=from_sym,
                from_ship_version=src.version,
                to_ship_symbol="TRADER-3",
                to_ship_version=dst.version,
                waypoint_symbol=market_wp.symbol,
                expected_status=ShipNavStatus.DOCKED,
                trade_symbol=TradeSymbol.IRON_ORE,
                units=6,
                new_from_cargo=new_from,
                new_to_cargo=new_to,
                now=t0,
            )
            return from_sym

        return await run_occ_transaction(_attempt, max_retries=5, base_delay=0.002)

    outcomes = await asyncio.gather(
        transfer_six("TRADER-1"),
        transfer_six("TRADER-2"),
        return_exceptions=True,
    )
    winners = [o for o in outcomes if isinstance(o, str)]
    cap_errors = [
        o
        for o in outcomes
        if isinstance(o, AppError) and o.code == ErrorCode.SHIP_CARGO_EXCEEDS_LIMIT
    ]
    assert len(winners) == 1
    assert len(cap_errors) == 1

    ships, _ = await ship_repo.list_agent_ships("TRADER", limit=10, now=t0)
    by_sym = {s.symbol: s.cargo.units for s in ships}
    assert by_sym["TRADER-3"] == 6
    # Total units across all 3 ships strictly conserved at 8 + 8 = 16!
    assert sum(by_sym.values()) == 16


async def test_concurrent_double_sell_and_double_jettison_prevented(
    surreal_db: AsyncSurreal,
) -> None:
    """Concurrent double-sell or double-jettison of the same stack on one ship must succeed at most once."""
    t0 = datetime(2026, 12, 10, 19, 0, 0, tzinfo=UTC)
    ctx = await _seed_market_world(
        surreal_db,
        now=t0,
        starting_credits=1_000,
        ship_count=1,
        cargo_capacity=20,
    )
    market_wp: Waypoint = ctx["market_wp"]

    market_repo = MarketRepository(surreal_db)
    ship_repo = ShipRepository(surreal_db)
    agent_repo = AgentRepository(surreal_db)

    await surreal_db.query(
        "UPDATE $s1 SET cargo = $cargo;",
        {
            "s1": record_id("ship", "TRADER-1"),
            "cargo": ShipCargo(
                capacity=20,
                units=10,
                inventory=[
                    ShipCargoItem(
                        symbol=TradeSymbol.COPPER_ORE,
                        name=COPPER_ORE_GOOD.name,
                        description=COPPER_ORE_GOOD.description,
                        units=10,
                    )
                ],
            ).model_dump(mode="json"),
        },
    )

    # 1) Three concurrent callers all try to sell 10 COPPER_ORE from TRADER-1
    async def sell_all() -> int:
        async def _attempt() -> int:
            s_rec = await ship_repo.get_ship_record("TRADER-1", now=t0)
            m_rec = await market_repo.get_market_record(market_wp.symbol)
            a_row = await agent_repo.get_agent_row("TRADER")
            assert s_rec is not None and m_rec is not None and a_row is not None
            new_cargo = remove_cargo_item(s_rec.ship.cargo, TradeSymbol.COPPER_ORE, 10)
            tx = MarketTransaction(
                waypointSymbol=market_wp.symbol,
                shipSymbol="TRADER-1",
                tradeSymbol=TradeSymbol.COPPER_ORE.value,
                type=MarketTransactionType.SELL,
                units=10,
                pricePerUnit=60,
                totalPrice=600,
                timestamp=t0,
            )
            res = await market_repo.execute_sell_occ(
                agent_symbol="TRADER",
                agent_version=int(a_row["version"]),
                ship_symbol="TRADER-1",
                ship_version=s_rec.version,
                waypoint_symbol=market_wp.symbol,
                market_version=m_rec.version,
                new_cargo=new_cargo,
                new_trade_goods=m_rec.trade_goods,
                transaction=tx,
                now=t0,
            )
            return res.agent.credits

        return await run_occ_transaction(_attempt, max_retries=4, base_delay=0.002)

    sell_results = await asyncio.gather(sell_all(), sell_all(), sell_all(), return_exceptions=True)
    sell_winners = [r for r in sell_results if isinstance(r, int)]
    sell_missing = [
        r
        for r in sell_results
        if isinstance(r, AppError) and r.code == ErrorCode.SHIP_CARGO_MISSING
    ]
    assert sell_winners == [1_600]
    assert len(sell_missing) == 2

    agent_after = await agent_repo.get_agent("TRADER")
    assert agent_after is not None and agent_after.credits == 1_600

    # 2) Seed 5 IRON_ORE and run two concurrent jettisons of 5 IRON_ORE
    s_rec = await ship_repo.get_ship_record("TRADER-1", now=t0)
    assert s_rec is not None
    await surreal_db.query(
        "UPDATE $s1 SET cargo = $cargo;",
        {
            "s1": record_id("ship", "TRADER-1"),
            "cargo": add_cargo_item(s_rec.ship.cargo, IRON_ORE_GOOD, 5).model_dump(mode="json"),
        },
    )

    async def jettison_five() -> int:
        async def _attempt() -> int:
            cur = await ship_repo.get_ship_record("TRADER-1", now=t0)
            assert cur is not None
            new_cargo = remove_cargo_item(cur.ship.cargo, TradeSymbol.IRON_ORE, 5)
            updated = await market_repo.execute_jettison_occ(
                agent_symbol="TRADER",
                ship_symbol="TRADER-1",
                ship_version=cur.version,
                trade_symbol=TradeSymbol.IRON_ORE,
                units=5,
                new_cargo=new_cargo,
                now=t0,
            )
            return updated.ship.cargo.units

        return await run_occ_transaction(_attempt, max_retries=4, base_delay=0.002)

    jet_results = await asyncio.gather(jettison_five(), jettison_five(), return_exceptions=True)
    assert [r for r in jet_results if isinstance(r, int)] == [0]
    assert len(
        [r for r in jet_results if isinstance(r, AppError) and r.code == ErrorCode.SHIP_CARGO_MISSING]
    ) == 1

