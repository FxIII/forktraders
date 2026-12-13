"""Default UniverseGenerator implementation for ForkTraders."""

from __future__ import annotations

import hashlib
import random
from datetime import datetime

from forktraders.domain.simulation import GeneratedUniverse, MarketSeed, ShipyardSeed
from forktraders.schemas.common import TradeGood
from forktraders.schemas.enums import (
    ActivityLevel,
    FactionSymbol,
    MarketTradeType,
    ShipType,
    SupplyLevel,
    SystemType,
    TradeSymbol,
    WaypointTraitSymbol,
    WaypointType,
)
from forktraders.schemas.world import (
    Chart,
    Construction,
    ConstructionMaterial,
    MarketTradeGood,
    ShipyardShip,
    System,
    SystemFaction,
    SystemWaypoint,
    Waypoint,
    WaypointFaction,
    WaypointOrbital,
)
from forktraders.sim.default.catalog import (
    BASE_TRADE_PRICES,
    DEFAULT_ANNOUNCEMENTS,
    DEFAULT_LINKS,
    MODULES,
    MOUNTS,
    RECRUITING_FACTIONS,
    SHIP_TEMPLATES,
    SUPPLY_CHAIN,
    TRADE_GOODS,
    TRADE_GOODS_BY_SYMBOL,
    build_factions,
    make_waypoint_trait,
)
from forktraders.sim.default.config import DefaultSimSettings

_SYSTEM_TYPES: tuple[SystemType, ...] = (
    SystemType.ORANGE_STAR,
    SystemType.RED_STAR,
    SystemType.BLUE_STAR,
    SystemType.YOUNG_STAR,
    SystemType.WHITE_DWARF,
    SystemType.NEUTRON_STAR,
)

_STARTER_SHIPYARD_TYPES: tuple[ShipType, ...] = (
    ShipType.SHIP_PROBE,
    ShipType.SHIP_MINING_DRONE,
    ShipType.SHIP_SIPHON_DRONE,
    ShipType.SHIP_LIGHT_SHUTTLE,
    ShipType.SHIP_LIGHT_HAULER,
    ShipType.SHIP_ORE_HOUND,
    ShipType.SHIP_SURVEYOR,
)

_ADVANCED_SHIPYARD_TYPES: tuple[ShipType, ...] = (
    ShipType.SHIP_PROBE,
    ShipType.SHIP_LIGHT_HAULER,
    ShipType.SHIP_COMMAND_FRIGATE,
    ShipType.SHIP_EXPLORER,
    ShipType.SHIP_INTERCEPTOR,
    ShipType.SHIP_HEAVY_FREIGHTER,
    ShipType.SHIP_REFINING_FREIGHTER,
    ShipType.SHIP_BULK_FREIGHTER,
)


def _seeded_rng(reset_id: str) -> random.Random:
    digest = hashlib.sha256(reset_id.encode("utf-8")).digest()
    seed = int.from_bytes(digest[:8], "big")
    return random.Random(seed)


def _build_market_seed(
    waypoint_symbol: str,
    exports: tuple[TradeSymbol, ...],
    imports: tuple[TradeSymbol, ...],
    exchange: tuple[TradeSymbol, ...],
    rng: random.Random,
) -> MarketSeed:
    export_goods: list[TradeGood] = []
    import_goods: list[TradeGood] = []
    exchange_goods: list[TradeGood] = []
    market_trade_goods: list[MarketTradeGood] = []

    def _add(
        symbols: tuple[TradeSymbol, ...],
        bucket: list[TradeGood],
        trade_type: MarketTradeType,
        supply: SupplyLevel,
        activity: ActivityLevel | None,
        buy_mult: float,
        sell_mult: float,
    ) -> None:
        for sym in symbols:
            good = TRADE_GOODS_BY_SYMBOL[sym]
            bucket.append(good)
            base = BASE_TRADE_PRICES[sym]
            jitter = rng.uniform(0.95, 1.05)
            purchase_price = max(1, int(round(base * buy_mult * jitter)))
            sell_price = max(1, min(purchase_price, int(round(base * sell_mult * jitter))))
            market_trade_goods.append(
                MarketTradeGood(
                    symbol=sym,
                    type=trade_type,
                    tradeVolume=60 if sym == TradeSymbol.FUEL else 20,
                    supply=supply,
                    activity=activity,
                    purchasePrice=purchase_price,
                    sellPrice=sell_price,
                )
            )

    _add(exports, export_goods, MarketTradeType.EXPORT, SupplyLevel.HIGH, ActivityLevel.STRONG, 0.95, 0.85)
    _add(imports, import_goods, MarketTradeType.IMPORT, SupplyLevel.MODERATE, ActivityLevel.GROWING, 1.15, 1.05)
    _add(exchange, exchange_goods, MarketTradeType.EXCHANGE, SupplyLevel.MODERATE, None, 1.05, 0.95)

    return MarketSeed(
        waypoint_symbol=waypoint_symbol,
        exports=tuple(export_goods),
        imports=tuple(import_goods),
        exchange=tuple(exchange_goods),
        trade_goods=tuple(market_trade_goods),
    )


def _build_shipyard_seed(
    waypoint_symbol: str,
    ship_types: tuple[ShipType, ...],
    templates: dict[ShipType, ShipyardShip],
    modifications_fee: int,
) -> ShipyardSeed:
    ships = tuple(templates[st].model_copy(deep=True) for st in ship_types)
    return ShipyardSeed(
        waypoint_symbol=waypoint_symbol,
        ship_types=ship_types,
        ships=ships,
        modifications_fee=modifications_fee,
    )


class DefaultUniverseGenerator:
    """Generates a compact, coherent SpaceTraders galaxy for a server reset."""

    def __init__(self, settings: DefaultSimSettings | None = None) -> None:
        self._settings = settings or DefaultSimSettings()

    async def generate(self, reset_id: str, now: datetime) -> GeneratedUniverse:
        rng = _seeded_rng(reset_id)
        sector = self._settings.sector_symbol
        starter_count = self._settings.starter_system_count
        uncharted_count = self._settings.uncharted_system_count
        mod_fee = self._settings.default_modifications_fee

        templates = {st: ship.model_copy(deep=True) for st, ship in SHIP_TEMPLATES.items()}

        systems: list[System] = []
        all_waypoints: list[Waypoint] = []
        markets: list[MarketSeed] = []
        shipyards: list[ShipyardSeed] = []
        constructions: list[Construction] = []
        jump_gates: list[str] = []
        headquarters_by_faction: dict[FactionSymbol, str | None] = {}

        # Distribute all recruiting factions across starter system HQ slots
        # (each starter system has 3 faction-capable charted waypoints: A1, A2, B1).
        faction_queue = list(RECRUITING_FACTIONS)

        def _next_faction(fallback: FactionSymbol) -> FactionSymbol:
            return faction_queue.pop(0) if faction_queue else fallback

        for idx in range(starter_count):
            sys_symbol = f"{sector}-S{idx + 1:02d}"
            sys_x = (idx - starter_count // 2) * 120 + rng.randint(-15, 15)
            sys_y = (idx % 3 - 1) * 110 + rng.randint(-15, 15)
            sys_type = _SYSTEM_TYPES[idx % len(_SYSTEM_TYPES)]

            primary_faction = _next_faction(RECRUITING_FACTIONS[idx % len(RECRUITING_FACTIONS)])
            secondary_faction = _next_faction(primary_faction)
            tertiary_faction = _next_faction(primary_faction)

            wp_a1_sym = f"{sys_symbol}-A1"
            wp_a2_sym = f"{sys_symbol}-A2"
            wp_b1_sym = f"{sys_symbol}-B1"
            wp_c1_sym = f"{sys_symbol}-C1"
            wp_d1_sym = f"{sys_symbol}-D1"
            wp_e1_sym = f"{sys_symbol}-E1"
            wp_f1_sym = f"{sys_symbol}-F1"
            wp_j1_sym = f"{sys_symbol}-J1"

            headquarters_by_faction.setdefault(primary_faction, wp_a1_sym)
            headquarters_by_faction.setdefault(secondary_faction, wp_a2_sym)
            headquarters_by_faction.setdefault(tertiary_faction, wp_b1_sym)

            # A1: HQ Planet (charted, MARKETPLACE, SHIPYARD, orbital A2)
            wp_a1 = Waypoint(
                symbol=wp_a1_sym,
                type=WaypointType.PLANET,
                systemSymbol=sys_symbol,
                x=0,
                y=0,
                orbitals=[WaypointOrbital(symbol=wp_a2_sym)],
                orbits=None,
                faction=WaypointFaction(symbol=primary_faction),
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.MARKETPLACE),
                    make_waypoint_trait(WaypointTraitSymbol.SHIPYARD),
                    make_waypoint_trait(WaypointTraitSymbol.SPRAWLING_CITIES),
                    make_waypoint_trait(WaypointTraitSymbol.TEMPERATE),
                    make_waypoint_trait(WaypointTraitSymbol.BREATHABLE_ATMOSPHERE),
                ],
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_a1_sym,
                    submittedBy=primary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=False,
            )

            # A2: Orbital Station orbiting A1 (charted, MARKETPLACE, SHIPYARD)
            wp_a2 = Waypoint(
                symbol=wp_a2_sym,
                type=WaypointType.ORBITAL_STATION,
                systemSymbol=sys_symbol,
                x=0,
                y=0,
                orbitals=[],
                orbits=wp_a1_sym,
                faction=WaypointFaction(symbol=secondary_faction),
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.MARKETPLACE),
                    make_waypoint_trait(WaypointTraitSymbol.SHIPYARD),
                    make_waypoint_trait(WaypointTraitSymbol.TRADING_HUB),
                    make_waypoint_trait(WaypointTraitSymbol.HIGH_TECH),
                ],
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_a2_sym,
                    submittedBy=secondary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=False,
            )

            # B1: Moon Outpost (charted, MARKETPLACE)
            wp_b1 = Waypoint(
                symbol=wp_b1_sym,
                type=WaypointType.MOON,
                systemSymbol=sys_symbol,
                x=22,
                y=-14,
                orbitals=[],
                orbits=None,
                faction=WaypointFaction(symbol=tertiary_faction),
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.MARKETPLACE),
                    make_waypoint_trait(WaypointTraitSymbol.OUTPOST),
                    make_waypoint_trait(WaypointTraitSymbol.ROCKY),
                ],
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_b1_sym,
                    submittedBy=tertiary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=False,
            )

            # C1: Engineered Asteroid (charted, mining + MARKETPLACE)
            wp_c1 = Waypoint(
                symbol=wp_c1_sym,
                type=WaypointType.ENGINEERED_ASTEROID,
                systemSymbol=sys_symbol,
                x=-30,
                y=18,
                orbitals=[],
                orbits=None,
                faction=WaypointFaction(symbol=primary_faction),
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.MARKETPLACE),
                    make_waypoint_trait(WaypointTraitSymbol.COMMON_METAL_DEPOSITS),
                    make_waypoint_trait(WaypointTraitSymbol.MINERAL_DEPOSITS),
                ],
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_c1_sym,
                    submittedBy=primary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=False,
            )

            # D1: Uncharted Asteroid (chart=None, real traits preserved in DB)
            wp_d1 = Waypoint(
                symbol=wp_d1_sym,
                type=WaypointType.ASTEROID,
                systemSymbol=sys_symbol,
                x=-45,
                y=-28,
                orbitals=[],
                orbits=None,
                faction=None,
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS),
                    make_waypoint_trait(WaypointTraitSymbol.MINERAL_DEPOSITS),
                    make_waypoint_trait(WaypointTraitSymbol.ROCKY),
                ],
                modifiers=[],
                chart=None,
                isUnderConstruction=False,
            )

            # E1: Gas Giant (charted, siphon target)
            wp_e1 = Waypoint(
                symbol=wp_e1_sym,
                type=WaypointType.GAS_GIANT,
                systemSymbol=sys_symbol,
                x=55,
                y=40,
                orbitals=[],
                orbits=None,
                faction=None,
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.JOVIAN),
                    make_waypoint_trait(WaypointTraitSymbol.EXPLOSIVE_GASES),
                ],
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_e1_sym,
                    submittedBy=primary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=False,
            )

            # F1: Fuel Station (charted, MARKETPLACE)
            wp_f1 = Waypoint(
                symbol=wp_f1_sym,
                type=WaypointType.FUEL_STATION,
                systemSymbol=sys_symbol,
                x=18,
                y=32,
                orbitals=[],
                orbits=None,
                faction=WaypointFaction(symbol=primary_faction),
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.MARKETPLACE),
                    make_waypoint_trait(WaypointTraitSymbol.OUTPOST),
                ],
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_f1_sym,
                    submittedBy=primary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=False,
            )

            # J1: Jump Gate (last starter system's jump gate is under construction)
            under_construction = idx == starter_count - 1
            j1_traits = [make_waypoint_trait(WaypointTraitSymbol.MARKETPLACE)]
            if under_construction:
                j1_traits.append(make_waypoint_trait(WaypointTraitSymbol.UNDER_CONSTRUCTION))

            wp_j1 = Waypoint(
                symbol=wp_j1_sym,
                type=WaypointType.JUMP_GATE,
                systemSymbol=sys_symbol,
                x=70,
                y=-60,
                orbitals=[],
                orbits=None,
                faction=WaypointFaction(symbol=primary_faction),
                traits=j1_traits,
                modifiers=[],
                chart=Chart(
                    waypointSymbol=wp_j1_sym,
                    submittedBy=primary_faction.value,
                    submittedOn=now,
                ),
                isUnderConstruction=under_construction,
            )

            if under_construction:
                constructions.append(
                    Construction(
                        symbol=wp_j1_sym,
                        materials=[
                            ConstructionMaterial(
                                tradeSymbol=TradeSymbol.FAB_MATS,
                                required=4_000,
                                fulfilled=0,
                            ),
                            ConstructionMaterial(
                                tradeSymbol=TradeSymbol.QUANTUM_STABILIZERS,
                                required=100,
                                fulfilled=0,
                            ),
                        ],
                        isComplete=False,
                    )
                )

            jump_gates.append(wp_j1_sym)

            sys_waypoints = [wp_a1, wp_a2, wp_b1, wp_c1, wp_d1, wp_e1, wp_f1, wp_j1]
            all_waypoints.extend(sys_waypoints)

            # Markets for every MARKETPLACE waypoint in this system
            markets.append(
                _build_market_seed(
                    wp_a1_sym,
                    exports=(TradeSymbol.FOOD, TradeSymbol.CLOTHING, TradeSymbol.EQUIPMENT),
                    imports=(TradeSymbol.IRON_ORE, TradeSymbol.COPPER_ORE, TradeSymbol.IRON),
                    exchange=(TradeSymbol.FUEL, TradeSymbol.SHIP_PARTS, TradeSymbol.SHIP_PLATING),
                    rng=rng,
                )
            )
            markets.append(
                _build_market_seed(
                    wp_a2_sym,
                    exports=(TradeSymbol.ELECTRONICS, TradeSymbol.FAB_MATS, TradeSymbol.QUANTUM_STABILIZERS),
                    imports=(TradeSymbol.SILICON_CRYSTALS, TradeSymbol.ALUMINUM, TradeSymbol.COPPER),
                    exchange=(TradeSymbol.FUEL, TradeSymbol.ANTIMATTER, TradeSymbol.SHIP_PARTS),
                    rng=rng,
                )
            )
            markets.append(
                _build_market_seed(
                    wp_b1_sym,
                    exports=(TradeSymbol.MACHINERY, TradeSymbol.SHIP_PLATING),
                    imports=(TradeSymbol.IRON, TradeSymbol.PLASTICS),
                    exchange=(TradeSymbol.FUEL,),
                    rng=rng,
                )
            )
            markets.append(
                _build_market_seed(
                    wp_c1_sym,
                    exports=(TradeSymbol.IRON_ORE, TradeSymbol.COPPER_ORE, TradeSymbol.ALUMINUM_ORE),
                    imports=(TradeSymbol.EQUIPMENT, TradeSymbol.FOOD),
                    exchange=(TradeSymbol.FUEL,),
                    rng=rng,
                )
            )
            markets.append(
                _build_market_seed(
                    wp_f1_sym,
                    exports=(TradeSymbol.FUEL,),
                    imports=(TradeSymbol.HYDROCARBON,),
                    exchange=(TradeSymbol.ICE_WATER,),
                    rng=rng,
                )
            )
            markets.append(
                _build_market_seed(
                    wp_j1_sym,
                    exports=(TradeSymbol.ANTIMATTER,),
                    imports=(TradeSymbol.EXOTIC_MATTER,),
                    exchange=(TradeSymbol.FUEL,),
                    rng=rng,
                )
            )

            # Shipyards for A1 and A2
            shipyards.append(
                _build_shipyard_seed(wp_a1_sym, _STARTER_SHIPYARD_TYPES, templates, mod_fee)
            )
            shipyards.append(
                _build_shipyard_seed(wp_a2_sym, _ADVANCED_SHIPYARD_TYPES, templates, mod_fee)
            )

            seen_factions: list[FactionSymbol] = []
            for wp in sys_waypoints:
                if wp.faction is not None and wp.faction.symbol not in seen_factions:
                    seen_factions.append(wp.faction.symbol)

            systems.append(
                System(
                    symbol=sys_symbol,
                    sectorSymbol=sector,
                    constellation=f"Core-{idx + 1}",
                    name=f"Starter System {idx + 1}",
                    type=sys_type,
                    x=sys_x,
                    y=sys_y,
                    waypoints=[
                        SystemWaypoint(
                            symbol=wp.symbol,
                            type=wp.type,
                            x=wp.x,
                            y=wp.y,
                            orbitals=wp.orbitals,
                            orbits=wp.orbits,
                        )
                        for wp in sys_waypoints
                    ],
                    factions=[SystemFaction(symbol=fs) for fs in seen_factions],
                )
            )

        # Uncharted frontier systems (zero charted waypoints -> tests system fog-of-war)
        for u_idx in range(uncharted_count):
            sys_symbol = f"{sector}-U{u_idx + 1:02d}"
            sys_x = 420 + u_idx * 150
            sys_y = 260 + u_idx * 90

            u_a1 = Waypoint(
                symbol=f"{sys_symbol}-A1",
                type=WaypointType.PLANET,
                systemSymbol=sys_symbol,
                x=0,
                y=0,
                orbitals=[],
                orbits=None,
                faction=None,
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.TEMPERATE),
                    make_waypoint_trait(WaypointTraitSymbol.BREATHABLE_ATMOSPHERE),
                ],
                modifiers=[],
                chart=None,
                isUnderConstruction=False,
            )
            u_b1 = Waypoint(
                symbol=f"{sys_symbol}-B1",
                type=WaypointType.ASTEROID,
                systemSymbol=sys_symbol,
                x=-35,
                y=24,
                orbitals=[],
                orbits=None,
                faction=None,
                traits=[
                    make_waypoint_trait(WaypointTraitSymbol.RARE_METAL_DEPOSITS),
                    make_waypoint_trait(WaypointTraitSymbol.MINERAL_DEPOSITS),
                ],
                modifiers=[],
                chart=None,
                isUnderConstruction=False,
            )
            u_j1 = Waypoint(
                symbol=f"{sys_symbol}-J1",
                type=WaypointType.JUMP_GATE,
                systemSymbol=sys_symbol,
                x=60,
                y=-40,
                orbitals=[],
                orbits=None,
                faction=None,
                traits=[make_waypoint_trait(WaypointTraitSymbol.BARREN)],
                modifiers=[],
                chart=None,
                isUnderConstruction=False,
            )

            u_waypoints = [u_a1, u_b1, u_j1]
            all_waypoints.extend(u_waypoints)
            jump_gates.append(u_j1.symbol)

            systems.append(
                System(
                    symbol=sys_symbol,
                    sectorSymbol=sector,
                    constellation=f"Frontier-{u_idx + 1}",
                    name=f"Uncharted Frontier {u_idx + 1}",
                    type=SystemType.NEBULA,
                    x=sys_x,
                    y=sys_y,
                    waypoints=[
                        SystemWaypoint(
                            symbol=wp.symbol,
                            type=wp.type,
                            x=wp.x,
                            y=wp.y,
                            orbitals=wp.orbitals,
                            orbits=wp.orbits,
                        )
                        for wp in u_waypoints
                    ],
                    factions=[],
                )
            )

        # Build symmetric ring of jump gate links across all systems
        jump_gate_links: list[tuple[str, str]] = []
        if len(jump_gates) >= 2:
            for i in range(len(jump_gates)):
                a = jump_gates[i]
                b = jump_gates[(i + 1) % len(jump_gates)]
                jump_gate_links.append((a, b))
                jump_gate_links.append((b, a))

        factions = build_factions(headquarters_by_faction)

        return GeneratedUniverse(
            factions=factions,
            systems=tuple(systems),
            waypoints=tuple(all_waypoints),
            jump_gate_links=tuple(jump_gate_links),
            constructions=tuple(constructions),
            markets=tuple(markets),
            shipyards=tuple(shipyards),
            supply_chain=dict(SUPPLY_CHAIN),
            ship_templates=templates,
            trade_goods=TRADE_GOODS,
            modules=dict(MODULES),
            mounts=dict(MOUNTS),
            announcements=DEFAULT_ANNOUNCEMENTS,
            links=DEFAULT_LINKS,
        )
