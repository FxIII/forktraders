"""M3 Block A tests: DefaultMarketSimulator, DefaultShipyardSimulator, settings, and wiring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.domain.simulation import (
    MarketSimulator,
    MarketTradeKind,
    ShipyardSimulator,
)
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ActivityLevel,
    MarketTradeType,
    MarketTransactionType,
    ShipCrewRotation,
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
    ShipCargo,
    ShipCrew,
    ShipFuel,
    ShipNav,
    ShipNavRoute,
    ShipNavRouteWaypoint,
    ShipRegistration,
)
from forktraders.schemas.transactions import MarketTransaction, ShipyardTransaction
from forktraders.schemas.world import (
    Construction,
    ConstructionMaterial,
    Market,
    MarketTradeGood,
    Shipyard,
    ShipyardShipType,
    Waypoint,
)
from forktraders.sim.default.catalog import SHIP_TEMPLATES, TRADE_GOODS_BY_SYMBOL
from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.market import DefaultMarketSimulator
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.default.shipyard import DefaultShipyardSimulator
from forktraders.sim.registry import SimulationContext


def _make_waypoint(symbol: str = "X1-A1-A1") -> Waypoint:
    return Waypoint(
        symbol=symbol,
        type=WaypointType.PLANET,
        systemSymbol="X1-A1",
        x=10,
        y=20,
        orbitals=[],
        traits=[],
        isUnderConstruction=False,
    )


def _make_good(
    symbol: TradeSymbol = TradeSymbol.IRON,
    *,
    trade_type: MarketTradeType = MarketTradeType.EXPORT,
    trade_volume: int = 20,
    supply: SupplyLevel = SupplyLevel.MODERATE,
    activity: ActivityLevel | None = ActivityLevel.WEAK,
    purchase_price: int = 120,
    sell_price: int = 108,
) -> MarketTradeGood:
    return MarketTradeGood(
        symbol=symbol,
        type=trade_type,
        tradeVolume=trade_volume,
        supply=supply,
        activity=activity,
        purchasePrice=purchase_price,
        sellPrice=sell_price,
    )


def _make_ship(
    ship_type: ShipType = ShipType.SHIP_LIGHT_HAULER,
    *,
    frame_condition: float = 1.0,
    frame_integrity: float = 1.0,
    reactor_condition: float = 1.0,
    reactor_integrity: float = 1.0,
    engine_condition: float = 1.0,
    engine_integrity: float = 1.0,
) -> Ship:
    tpl = SHIP_TEMPLATES[ship_type]
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    wp = ShipNavRouteWaypoint(
        symbol="X1-A1-A1",
        type=WaypointType.PLANET,
        systemSymbol="X1-A1",
        x=10,
        y=20,
    )
    return Ship(
        symbol="TEST-1",
        registration=ShipRegistration(
            name="TEST-1",
            factionSymbol="COSMIC",
            role=ShipRole.HAULER,
        ),
        nav=ShipNav(
            systemSymbol="X1-A1",
            waypointSymbol="X1-A1-A1",
            route=ShipNavRoute(
                destination=wp,
                origin=wp,
                departureTime=now,
                arrival=now,
            ),
            status=ShipNavStatus.DOCKED,
            flightMode=ShipNavFlightMode.CRUISE,
        ),
        crew=ShipCrew(
            current=tpl.crew.required,
            required=tpl.crew.required,
            capacity=tpl.crew.capacity,
            rotation=ShipCrewRotation.STRICT,
            morale=100,
            wages=0,
        ),
        frame=tpl.frame.model_copy(
            update={"condition": frame_condition, "integrity": frame_integrity}
        ),
        reactor=tpl.reactor.model_copy(
            update={"condition": reactor_condition, "integrity": reactor_integrity}
        ),
        engine=tpl.engine.model_copy(
            update={"condition": engine_condition, "integrity": engine_integrity}
        ),
        modules=list(tpl.modules),
        mounts=list(tpl.mounts),
        cargo=ShipCargo(capacity=tpl.frame.moduleSlots * 15, units=0, inventory=[]),
        fuel=ShipFuel(current=tpl.frame.fuelCapacity, capacity=tpl.frame.fuelCapacity),
        cooldown=Cooldown(shipSymbol="TEST-1", totalSeconds=0, remainingSeconds=0),
    )


def _make_shipyard(modifications_fee: int = 100) -> Shipyard:
    return Shipyard(
        symbol="X1-A1-A1",
        shipTypes=[ShipyardShipType(type=ShipType.SHIP_LIGHT_HAULER)],
        modificationsFee=modifications_fee,
    )


def _make_market_with_goods(goods: list[MarketTradeGood]) -> Market:
    trade_goods_meta: list[TradeGood] = [
        TRADE_GOODS_BY_SYMBOL.get(
            g.symbol,
            TradeGood(symbol=g.symbol, name=g.symbol.value, description=g.symbol.value),
        )
        for g in goods
    ]
    return Market(
        symbol="X1-A1-A1",
        exports=[],
        imports=[],
        exchange=trade_goods_meta,
        tradeGoods=goods,
    )


def test_econ_settings_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ST_SIM_DEFAULT__MARKET_SPREAD_RATIO", "0.20")
    monkeypatch.setenv("ST_SIM_DEFAULT__SHIPYARD_REPAIR_BASE_COST", "3500")
    settings = DefaultSimSettings(_env_file=None)
    assert settings.market_spread_ratio == pytest.approx(0.20)
    assert settings.shipyard_repair_base_cost == pytest.approx(3500.0)


@pytest.mark.asyncio
async def test_profile_wires_default_market_and_shipyard() -> None:
    registry = create_default_registry()
    db = AsyncSurreal("mem://")
    bundle = registry.build(AppSettings(), SimulationContext(db=db))
    assert isinstance(bundle.market, MarketSimulator)
    assert isinstance(bundle.market, DefaultMarketSimulator)
    assert isinstance(bundle.shipyard, ShipyardSimulator)
    assert isinstance(bundle.shipyard, DefaultShipyardSimulator)


@pytest.mark.asyncio
async def test_market_quote_trade_purchase_and_sell_impact() -> None:
    sim = DefaultMarketSimulator()
    wp = _make_waypoint()
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    good = _make_good(
        TradeSymbol.IRON,
        trade_volume=20,
        supply=SupplyLevel.MODERATE,
        activity=ActivityLevel.WEAK,
        purchase_price=120,
        sell_price=108,
    )

    buy_quote = await sim.quote_trade(wp, good, MarketTradeKind.PURCHASE, 20, now)
    assert buy_quote.price_per_unit == 120
    assert buy_quote.total_price == 2400
    assert buy_quote.updated_good.supply == SupplyLevel.LIMITED
    assert buy_quote.updated_good.activity == ActivityLevel.GROWING
    assert buy_quote.updated_good.purchasePrice > good.purchasePrice
    assert buy_quote.updated_good.sellPrice <= buy_quote.updated_good.purchasePrice

    sell_quote = await sim.quote_trade(
        wp, buy_quote.updated_good, MarketTradeKind.SELL, 20, now
    )
    assert sell_quote.price_per_unit == buy_quote.updated_good.sellPrice
    assert sell_quote.total_price == buy_quote.updated_good.sellPrice * 20
    assert sell_quote.updated_good.supply == SupplyLevel.MODERATE
    assert sell_quote.updated_good.activity == ActivityLevel.STRONG
    assert sell_quote.updated_good.purchasePrice < buy_quote.updated_good.purchasePrice

    # EXCHANGE goods with activity=None preserve None
    exchange_good = _make_good(
        TradeSymbol.FUEL,
        trade_type=MarketTradeType.EXCHANGE,
        activity=None,
        purchase_price=70,
        sell_price=63,
    )
    ex_quote = await sim.quote_trade(wp, exchange_good, MarketTradeKind.PURCHASE, 10, now)
    assert ex_quote.updated_good.activity is None

    # Zero and negative units handling
    zero_quote = await sim.quote_trade(wp, good, MarketTradeKind.PURCHASE, 0, now)
    assert zero_quote.total_price == 0
    with pytest.raises(ValueError):
        await sim.quote_trade(wp, good, MarketTradeKind.PURCHASE, -1, now)


@pytest.mark.asyncio
async def test_market_evolve_supply_chain_transactions_and_construction() -> None:
    sim = DefaultMarketSimulator()
    wp = _make_waypoint()
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=15)

    iron_ore_abundant = _make_good(
        TradeSymbol.IRON_ORE,
        trade_type=MarketTradeType.IMPORT,
        supply=SupplyLevel.ABUNDANT,
        activity=ActivityLevel.STRONG,
        purchase_price=40,
        sell_price=36,
    )
    iron_ore_scarce = _make_good(
        TradeSymbol.IRON_ORE,
        trade_type=MarketTradeType.IMPORT,
        supply=SupplyLevel.SCARCE,
        activity=ActivityLevel.WEAK,
        purchase_price=80,
        sell_price=72,
    )
    iron_export = _make_good(
        TradeSymbol.IRON,
        trade_type=MarketTradeType.EXPORT,
        supply=SupplyLevel.MODERATE,
        activity=ActivityLevel.WEAK,
        purchase_price=120,
        sell_price=108,
    )
    fab_mats = _make_good(
        TradeSymbol.FAB_MATS,
        trade_type=MarketTradeType.IMPORT,
        supply=SupplyLevel.HIGH,
        activity=ActivityLevel.WEAK,
        purchase_price=420,
        sell_price=378,
    )

    evolved_abundant = await sim.evolve_market(
        wp, [iron_ore_abundant, iron_export], [], None, t0, t1
    )
    evolved_scarce = await sim.evolve_market(
        wp, [iron_ore_scarce, iron_export], [], None, t0, t1
    )
    iron_from_abundant = next(g for g in evolved_abundant if g.symbol == TradeSymbol.IRON)
    iron_from_scarce = next(g for g in evolved_scarce if g.symbol == TradeSymbol.IRON)
    assert iron_from_abundant.purchasePrice < iron_from_scarce.purchasePrice

    # Construction pressure drives up price and drains supply of unfulfilled materials
    construction = Construction(
        symbol=wp.symbol,
        materials=[
            ConstructionMaterial(
                tradeSymbol=TradeSymbol.FAB_MATS, required=1000, fulfilled=100
            )
        ],
        isComplete=False,
    )
    txs = [
        MarketTransaction(
            waypointSymbol=wp.symbol,
            shipSymbol="TEST-1",
            tradeSymbol=TradeSymbol.FAB_MATS.value,
            type=MarketTransactionType.PURCHASE,
            units=25,
            pricePerUnit=420,
            totalPrice=10500,
            timestamp=t0 + timedelta(minutes=5),
        )
    ]
    evolved_const = await sim.evolve_market(wp, [fab_mats], txs, construction, t0, t1)
    fab_after = evolved_const[0]
    assert fab_after.purchasePrice > fab_mats.purchasePrice
    assert fab_after.supply in (SupplyLevel.LIMITED, SupplyLevel.SCARCE)
    assert fab_after.activity in (ActivityLevel.STRONG, ActivityLevel.RESTRICTED)


@pytest.mark.asyncio
async def test_shipyard_quote_ship_purchase() -> None:
    sim = DefaultShipyardSimulator()
    wp = _make_waypoint()
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    listing = SHIP_TEMPLATES[ShipType.SHIP_LIGHT_HAULER].model_copy(
        update={"supply": SupplyLevel.MODERATE, "activity": ActivityLevel.GROWING}
    )

    quote = await sim.quote_ship_purchase(wp, listing, now)
    assert quote.purchase_price == listing.purchasePrice
    assert quote.updated_supply == SupplyLevel.LIMITED
    assert quote.updated_activity == ActivityLevel.STRONG


@pytest.mark.asyncio
async def test_shipyard_quote_repair_integrity_tradeoff_and_local_market() -> None:
    sim = DefaultShipyardSimulator()
    wp = _make_waypoint()
    shipyard = _make_shipyard(modifications_fee=100)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    healthy_ship = _make_ship()
    zero_quote = await sim.quote_repair(healthy_ship, wp, shipyard, None, now)
    assert zero_quote.total_price == 0
    assert zero_quote.frame.condition == 1.0
    assert zero_quote.frame.integrity == 1.0

    damaged_ship = _make_ship(
        frame_condition=0.5,
        frame_integrity=0.9,
        reactor_condition=0.8,
        reactor_integrity=1.0,
        engine_condition=0.6,
        engine_integrity=0.95,
    )
    abundant_market = _make_market_with_goods(
        [
            _make_good(TradeSymbol.SHIP_PARTS, supply=SupplyLevel.ABUNDANT),
            _make_good(TradeSymbol.SHIP_PLATING, supply=SupplyLevel.ABUNDANT),
        ]
    )
    scarce_market = _make_market_with_goods(
        [
            _make_good(TradeSymbol.SHIP_PARTS, supply=SupplyLevel.SCARCE),
            _make_good(TradeSymbol.SHIP_PLATING, supply=SupplyLevel.SCARCE),
        ]
    )

    quote_abundant = await sim.quote_repair(
        damaged_ship, wp, shipyard, abundant_market, now
    )
    quote_scarce = await sim.quote_repair(
        damaged_ship, wp, shipyard, scarce_market, now
    )
    quote_no_market = await sim.quote_repair(damaged_ship, wp, shipyard, None, now)

    assert 0 < quote_abundant.total_price < quote_no_market.total_price < quote_scarce.total_price
    assert quote_abundant.frame.condition == 1.0
    assert quote_abundant.reactor.condition == 1.0
    assert quote_abundant.engine.condition == 1.0
    # Permanent integrity trade-off
    assert quote_abundant.frame.integrity < 0.9
    assert quote_abundant.reactor.integrity < 1.0
    assert quote_abundant.engine.integrity < 0.95


@pytest.mark.asyncio
async def test_shipyard_quote_scrap_health_and_local_market() -> None:
    sim = DefaultShipyardSimulator()
    wp = _make_waypoint()
    shipyard = _make_shipyard()
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    healthy_ship = _make_ship()
    damaged_ship = _make_ship(
        frame_condition=0.2,
        frame_integrity=0.3,
        reactor_condition=0.2,
        reactor_integrity=0.3,
        engine_condition=0.2,
        engine_integrity=0.3,
    )

    scarce_market = _make_market_with_goods(
        [_make_good(TradeSymbol.SHIP_SALVAGE, supply=SupplyLevel.SCARCE)]
    )
    abundant_market = _make_market_with_goods(
        [_make_good(TradeSymbol.SHIP_SALVAGE, supply=SupplyLevel.ABUNDANT)]
    )

    healthy_quote = await sim.quote_scrap(healthy_ship, wp, shipyard, None, now)
    damaged_quote = await sim.quote_scrap(damaged_ship, wp, shipyard, None, now)
    assert healthy_quote.total_price > damaged_quote.total_price >= 500

    scarce_quote = await sim.quote_scrap(healthy_ship, wp, shipyard, scarce_market, now)
    abundant_quote = await sim.quote_scrap(
        healthy_ship, wp, shipyard, abundant_market, now
    )
    assert scarce_quote.total_price > abundant_quote.total_price


@pytest.mark.asyncio
async def test_shipyard_evolve_shipyard() -> None:
    sim = DefaultShipyardSimulator()
    wp = _make_waypoint()
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=30)

    probe = SHIP_TEMPLATES[ShipType.SHIP_PROBE].model_copy(
        update={
            "supply": SupplyLevel.SCARCE,
            "activity": ActivityLevel.STRONG,
            "purchasePrice": 40_000,
        }
    )
    hauler = SHIP_TEMPLATES[ShipType.SHIP_LIGHT_HAULER].model_copy(
        update={
            "supply": SupplyLevel.MODERATE,
            "activity": ActivityLevel.WEAK,
        }
    )
    txs = [
        ShipyardTransaction(
            waypointSymbol=wp.symbol,
            shipSymbol=ShipType.SHIP_LIGHT_HAULER.value,
            shipType=ShipType.SHIP_LIGHT_HAULER.value,
            price=hauler.purchasePrice,
            agentSymbol="AGENT-1",
            timestamp=t0 + timedelta(minutes=5),
        )
    ]

    evolved = await sim.evolve_shipyard(wp, [probe, hauler], txs, t0, t1)
    probe_after = next(s for s in evolved if s.type == ShipType.SHIP_PROBE)
    hauler_after = next(s for s in evolved if s.type == ShipType.SHIP_LIGHT_HAULER)

    # Idle probe recovers supply toward HIGH and lowers price toward target
    assert probe_after.supply in (SupplyLevel.HIGH, SupplyLevel.ABUNDANT)
    assert probe_after.activity == ActivityLevel.GROWING
    assert probe_after.purchasePrice < probe.purchasePrice

    # Purchased hauler increases activity
    assert hauler_after.activity == ActivityLevel.GROWING
