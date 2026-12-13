"""Canonical SpaceTraders v2.3.0 starter catalog for the default simulation."""

from collections.abc import Mapping

from forktraders.schemas.common import Announcement, ServerLink, TradeGood
from forktraders.schemas.enums import (
    ActivityLevel,
    FactionSymbol,
    FactionTraitSymbol,
    ShipEngineSymbol,
    ShipFrameSymbol,
    ShipModuleSymbol,
    ShipMountSymbol,
    ShipReactorSymbol,
    ShipType,
    SupplyLevel,
    TradeSymbol,
    WaypointTraitSymbol,
)
from forktraders.schemas.fleet import (
    ShipEngine,
    ShipFrame,
    ShipModule,
    ShipMount,
    ShipReactor,
    ShipRequirements,
)
from forktraders.schemas.world import (
    Faction,
    FactionTrait,
    ShipyardShip,
    ShipyardShipCrew,
    WaypointTrait,
)

# ---------------------------------------------------------------------------
# Waypoint traits metadata
# ---------------------------------------------------------------------------

_WAYPOINT_TRAIT_META: dict[WaypointTraitSymbol, tuple[str, str]] = {
    WaypointTraitSymbol.UNCHARTED: (
        "Uncharted",
        "An unexplored region with unknown features and hazards.",
    ),
    WaypointTraitSymbol.UNDER_CONSTRUCTION: (
        "Under Construction",
        "A facility currently undergoing major construction.",
    ),
    WaypointTraitSymbol.MARKETPLACE: (
        "Marketplace",
        "A thriving center of commerce where trade goods are bought and sold.",
    ),
    WaypointTraitSymbol.SHIPYARD: (
        "Shipyard",
        "A starship manufacturing and maintenance facility.",
    ),
    WaypointTraitSymbol.OUTPOST: (
        "Outpost",
        "A small settlement providing basic supplies and shelter.",
    ),
    WaypointTraitSymbol.SCATTERED_SETTLEMENTS: (
        "Scattered Settlements",
        "Independent colonies spread across the surface.",
    ),
    WaypointTraitSymbol.SPRAWLING_CITIES: (
        "Sprawling Cities",
        "Densely populated urban centers with extensive infrastructure.",
    ),
    WaypointTraitSymbol.HIGH_TECH: (
        "High Tech",
        "Advanced research and precision manufacturing hubs.",
    ),
    WaypointTraitSymbol.TRADING_HUB: (
        "Trading Hub",
        "A major interstellar logistics and commercial nexus.",
    ),
    WaypointTraitSymbol.INDUSTRIAL: (
        "Industrial",
        "Heavy manufacturing plants and refineries.",
    ),
    WaypointTraitSymbol.RESEARCH_FACILITY: (
        "Research Facility",
        "Scientific laboratories dedicated to frontier discovery.",
    ),
    WaypointTraitSymbol.MILITARY_BASE: (
        "Military Base",
        "Fortified garrison and naval staging ground.",
    ),
    WaypointTraitSymbol.MINERAL_DEPOSITS: (
        "Mineral Deposits",
        "Abundant veins of raw minerals suitable for extraction.",
    ),
    WaypointTraitSymbol.COMMON_METAL_DEPOSITS: (
        "Common Metal Deposits",
        "Rich deposits of iron, copper, and aluminum ores.",
    ),
    WaypointTraitSymbol.PRECIOUS_METAL_DEPOSITS: (
        "Precious Metal Deposits",
        "Valuable seams of silver, gold, and platinum ores.",
    ),
    WaypointTraitSymbol.RARE_METAL_DEPOSITS: (
        "Rare Metal Deposits",
        "Rare pockets of uranite and meritium ores.",
    ),
    WaypointTraitSymbol.ICE_CRYSTALS: (
        "Ice Crystals",
        "Frozen reservoirs of water and ammonia ice.",
    ),
    WaypointTraitSymbol.EXPLOSIVE_GASES: (
        "Explosive Gases",
        "Volatile atmospheric layers rich in hydrocarbons and hydrogen.",
    ),
    WaypointTraitSymbol.JOVIAN: (
        "Jovian",
        "A massive gas giant with deep atmospheric bands.",
    ),
    WaypointTraitSymbol.ROCKY: (
        "Rocky",
        "A rugged, cratered terrestrial body.",
    ),
    WaypointTraitSymbol.TEMPERATE: (
        "Temperate",
        "A mild climate capable of supporting diverse ecosystems.",
    ),
    WaypointTraitSymbol.BREATHABLE_ATMOSPHERE: (
        "Breathable Atmosphere",
        "An oxygen-nitrogen atmosphere suitable for unprotected life.",
    ),
    WaypointTraitSymbol.BARREN: (
        "Barren",
        "A lifeless surface stripped of atmosphere and vegetation.",
    ),
    WaypointTraitSymbol.FROZEN: (
        "Frozen",
        "A frigid world encased in ice and permafrost.",
    ),
    WaypointTraitSymbol.VOLCANIC: (
        "Volcanic",
        "Geologically active terrain marked by lava flows and ash.",
    ),
    WaypointTraitSymbol.DEEP_CRATERS: (
        "Deep Craters",
        "Ancient impact basins exposing subterranean strata.",
    ),
    WaypointTraitSymbol.DEBRIS_CLUSTER: (
        "Debris Cluster",
        "Dense clouds of metallic fragments and derelict hulls.",
    ),
}


def make_waypoint_trait(symbol: WaypointTraitSymbol) -> WaypointTrait:
    name, description = _WAYPOINT_TRAIT_META.get(
        symbol,
        (symbol.value.replace("_", " ").title(), f"Waypoint trait {symbol.value}."),
    )
    return WaypointTrait(symbol=symbol, name=name, description=description)


# ---------------------------------------------------------------------------
# Factions catalog (all 19 canonical SpaceTraders factions)
# ---------------------------------------------------------------------------

_FACTION_TRAIT_META: dict[FactionTraitSymbol, tuple[str, str]] = {
    FactionTraitSymbol.BUREAUCRATIC: (
        "Bureaucratic",
        "Governed by complex regulations and administrative layers.",
    ),
    FactionTraitSymbol.SECRETIVE: (
        "Secretive",
        "Operates behind layers of secrecy and compartmentalized intelligence.",
    ),
    FactionTraitSymbol.CAPITALISTIC: (
        "Capitalistic",
        "Driven by free enterprise, investment, and profit.",
    ),
    FactionTraitSymbol.INDUSTRIOUS: (
        "Industrious",
        "Focused on heavy production, mining, and logistics.",
    ),
    FactionTraitSymbol.PEACEFUL: (
        "Peaceful",
        "Prioritizes diplomacy and stability over armed conflict.",
    ),
    FactionTraitSymbol.WELCOMING: (
        "Welcoming",
        "Open to newcomers and independent contractors.",
    ),
    FactionTraitSymbol.INNOVATIVE: (
        "Innovative",
        "Constantly pushing the boundaries of engineering and science.",
    ),
    FactionTraitSymbol.EXPLORATORY: (
        "Exploratory",
        "Dedicated to charting the unknown reaches of space.",
    ),
    FactionTraitSymbol.RESOURCEFUL: (
        "Resourceful",
        "Skilled at making the most of scarce frontier materials.",
    ),
    FactionTraitSymbol.COOPERATIVE: (
        "Cooperative",
        "Values mutual aid and shared prosperity.",
    ),
    FactionTraitSymbol.STRATEGIC: (
        "Strategic",
        "Plans campaigns and trade routes with long-term precision.",
    ),
    FactionTraitSymbol.TECHNOLOGICALLY_ADVANCED: (
        "Technologically Advanced",
        "Possesses cutting-edge propulsion, sensors, and fabrication.",
    ),
    FactionTraitSymbol.MILITARISTIC: (
        "Militaristic",
        "Maintains disciplined fleets and strong territorial defenses.",
    ),
    FactionTraitSymbol.COMMERCIAL: (
        "Commercial",
        "Built around interstellar trade networks and exchanges.",
    ),
    FactionTraitSymbol.ENTREPRENEURIAL: (
        "Entrepreneurial",
        "Encourages bold ventures and independent captains.",
    ),
    FactionTraitSymbol.PIRATES: (
        "Pirates",
        "Notorious for raiding poorly defended shipping lanes.",
    ),
    FactionTraitSymbol.DARING: (
        "Daring",
        "Willing to take high risks for outsized rewards.",
    ),
    FactionTraitSymbol.INDEPENDENT: (
        "Independent",
        "Rejects external authority in favor of self-governance.",
    ),
    FactionTraitSymbol.ISOLATED: (
        "Isolated",
        "Keeps to distant sectors with minimal outside contact.",
    ),
    FactionTraitSymbol.VISIONARY: (
        "Visionary",
        "Guided by ambitious long-term ideals for humanity's future.",
    ),
    FactionTraitSymbol.RESEARCH_FOCUSED: (
        "Research Focused",
        "Invests heavily in scientific study and anomaly analysis.",
    ),
    FactionTraitSymbol.DOMINANT: (
        "Dominant",
        "Exercises sweeping political and economic influence.",
    ),
    FactionTraitSymbol.SELF_SUFFICIENT: (
        "Self-Sufficient",
        "Capable of sustaining its settlements without outside imports.",
    ),
    FactionTraitSymbol.DEFENSIVE: (
        "Defensive",
        "Prioritizes fortification and protection of core systems.",
    ),
    FactionTraitSymbol.UNPREDICTABLE: (
        "Unpredictable",
        "Follows opaque motives that surprise outsiders.",
    ),
}


def _make_faction_trait(symbol: FactionTraitSymbol) -> FactionTrait:
    name, description = _FACTION_TRAIT_META.get(
        symbol,
        (symbol.value.replace("_", " ").title(), f"Faction trait {symbol.value}."),
    )
    return FactionTrait(symbol=symbol, name=name, description=description)


_FACTION_DEFS: tuple[tuple[FactionSymbol, str, str, tuple[FactionTraitSymbol, ...], bool], ...] = (
    (
        FactionSymbol.COSMIC,
        "Cosmic Engineers",
        "The Cosmic Engineers are a group of highly advanced scientists and engineers "
        "striving to build megastructures and expand interstellar infrastructure.",
        (
            FactionTraitSymbol.INNOVATIVE,
            FactionTraitSymbol.INDUSTRIOUS,
            FactionTraitSymbol.WELCOMING,
        ),
        True,
    ),
    (
        FactionSymbol.VOID,
        "Voidfarers",
        "Bold pioneers who chart the deep void between star systems in search of "
        "uncharted worlds and rare anomalies.",
        (
            FactionTraitSymbol.EXPLORATORY,
            FactionTraitSymbol.DARING,
            FactionTraitSymbol.RESOURCEFUL,
        ),
        True,
    ),
    (
        FactionSymbol.GALACTIC,
        "Galactic Alliance",
        "A vast coalition of worlds committed to open trade corridors, mutual defense, "
        "and orderly governance across core sectors.",
        (
            FactionTraitSymbol.BUREAUCRATIC,
            FactionTraitSymbol.COOPERATIVE,
            FactionTraitSymbol.PEACEFUL,
        ),
        True,
    ),
    (
        FactionSymbol.QUANTUM,
        "Quantum Federation",
        "A technocratic federation specializing in jump-gate physics, advanced sensors, "
        "and quantum computing.",
        (
            FactionTraitSymbol.TECHNOLOGICALLY_ADVANCED,
            FactionTraitSymbol.RESEARCH_FOCUSED,
            FactionTraitSymbol.VISIONARY,
        ),
        True,
    ),
    (
        FactionSymbol.DOMINION,
        "Stellar Dominion",
        "An expansionist star empire backed by disciplined fleets and industrial might.",
        (
            FactionTraitSymbol.MILITARISTIC,
            FactionTraitSymbol.STRATEGIC,
            FactionTraitSymbol.DOMINANT,
        ),
        True,
    ),
    (
        FactionSymbol.ASTRO,
        "Astro-Excavators Consortium",
        "A guild of deep-space miners and refiners supplying raw ores and metals to "
        "markets across the sector.",
        (
            FactionTraitSymbol.INDUSTRIOUS,
            FactionTraitSymbol.COMMERCIAL,
            FactionTraitSymbol.RESOURCEFUL,
        ),
        True,
    ),
    (
        FactionSymbol.CORSAIRS,
        "Corsair Syndicate",
        "Loose bands of opportunistic privateers and smugglers operating on the fringe.",
        (
            FactionTraitSymbol.PIRATES,
            FactionTraitSymbol.DARING,
            FactionTraitSymbol.INDEPENDENT,
        ),
        True,
    ),
    (
        FactionSymbol.AEGIS,
        "Aegis Collective",
        "Guardians of civilian shipping lanes and frontier colonies.",
        (
            FactionTraitSymbol.DEFENSIVE,
            FactionTraitSymbol.COOPERATIVE,
            FactionTraitSymbol.PEACEFUL,
        ),
        True,
    ),
    (
        FactionSymbol.UNITED,
        "United Independent Traders",
        "A merchant league championing free markets and independent starship captains.",
        (
            FactionTraitSymbol.CAPITALISTIC,
            FactionTraitSymbol.COMMERCIAL,
            FactionTraitSymbol.ENTREPRENEURIAL,
        ),
        True,
    ),
    (
        FactionSymbol.SOLITARY,
        "Solitary Republic",
        "Self-reliant frontier worlds that prize autonomy and local craftsmanship.",
        (
            FactionTraitSymbol.INDEPENDENT,
            FactionTraitSymbol.SELF_SUFFICIENT,
            FactionTraitSymbol.RESOURCEFUL,
        ),
        True,
    ),
    (
        FactionSymbol.COBALT,
        "Cobalt Syndicate",
        "A tightly organized industrial combine controlling key refining hubs.",
        (
            FactionTraitSymbol.INDUSTRIOUS,
            FactionTraitSymbol.CAPITALISTIC,
            FactionTraitSymbol.STRATEGIC,
        ),
        True,
    ),
    (
        FactionSymbol.OMEGA,
        "Omega Core",
        "An ambitious conglomerate investing in frontier colonization and logistics.",
        (
            FactionTraitSymbol.ENTREPRENEURIAL,
            FactionTraitSymbol.VISIONARY,
            FactionTraitSymbol.COMMERCIAL,
        ),
        True,
    ),
    (
        FactionSymbol.ECHO,
        "Echo Sovereign",
        "Long-range scouts and signal analysts mapping deep-space relay networks.",
        (
            FactionTraitSymbol.EXPLORATORY,
            FactionTraitSymbol.RESEARCH_FOCUSED,
            FactionTraitSymbol.INNOVATIVE,
        ),
        True,
    ),
    (
        FactionSymbol.LORDS,
        "Lords of Helios",
        "Aristocratic houses managing core-sector shipyards and trade charters.",
        (
            FactionTraitSymbol.BUREAUCRATIC,
            FactionTraitSymbol.DOMINANT,
            FactionTraitSymbol.COMMERCIAL,
        ),
        True,
    ),
    (
        FactionSymbol.CULT,
        "Cult of the Singularity",
        "Devotees of exotic physics drawn to black holes and high-energy phenomena.",
        (
            FactionTraitSymbol.SECRETIVE,
            FactionTraitSymbol.UNPREDICTABLE,
            FactionTraitSymbol.RESEARCH_FOCUSED,
        ),
        True,
    ),
    # Non-recruiting factions (for testing isRecruiting == false and lore completeness)
    (
        FactionSymbol.OBSIDIAN,
        "Obsidian Syndicate",
        "A covert network dealing in black-market intelligence and forbidden tech.",
        (
            FactionTraitSymbol.SECRETIVE,
            FactionTraitSymbol.UNPREDICTABLE,
            FactionTraitSymbol.INDEPENDENT,
        ),
        False,
    ),
    (
        FactionSymbol.ANCIENTS,
        "The Ancients",
        "Enigmatic remnants of an older interstellar civilization.",
        (
            FactionTraitSymbol.ISOLATED,
            FactionTraitSymbol.TECHNOLOGICALLY_ADVANCED,
            FactionTraitSymbol.SECRETIVE,
        ),
        False,
    ),
    (
        FactionSymbol.SHADOW,
        "Shadow Collective",
        "Clandestine operatives whose motives and headquarters remain concealed.",
        (
            FactionTraitSymbol.SECRETIVE,
            FactionTraitSymbol.ISOLATED,
            FactionTraitSymbol.UNPREDICTABLE,
        ),
        False,
    ),
    (
        FactionSymbol.ETHEREAL,
        "Ethereal Conclave",
        "Reclusive scholars studying exotic matter beyond charted frontiers.",
        (
            FactionTraitSymbol.ISOLATED,
            FactionTraitSymbol.VISIONARY,
            FactionTraitSymbol.PEACEFUL,
        ),
        False,
    ),
)

RECRUITING_FACTIONS: tuple[FactionSymbol, ...] = tuple(
    sym for sym, _, _, _, recruiting in _FACTION_DEFS if recruiting
)


def build_factions(
    headquarters_by_faction: Mapping[FactionSymbol, str | None],
) -> tuple[Faction, ...]:
    """Build the canonical faction tuple with assigned headquarters."""
    return tuple(
        Faction(
            symbol=symbol,
            name=name,
            description=description,
            headquarters=headquarters_by_faction.get(symbol),
            traits=[_make_faction_trait(t) for t in trait_symbols],
            isRecruiting=is_recruiting,
        )
        for symbol, name, description, trait_symbols, is_recruiting in _FACTION_DEFS
    )


# ---------------------------------------------------------------------------
# Trade goods catalog & base prices
# ---------------------------------------------------------------------------

_TRADE_GOOD_DEFS: tuple[tuple[TradeSymbol, str, str, int], ...] = (
    (TradeSymbol.FUEL, "Fuel", "Refined propellant for starship engines.", 70),
    (TradeSymbol.ANTIMATTER, "Antimatter", "High-energy fuel required to traverse jump gates.", 5_000),
    (TradeSymbol.IRON_ORE, "Iron Ore", "Raw iron-bearing ore extracted from asteroids.", 45),
    (TradeSymbol.COPPER_ORE, "Copper Ore", "Raw copper-bearing ore used in electronics.", 55),
    (TradeSymbol.ALUMINUM_ORE, "Aluminum Ore", "Lightweight raw bauxite and aluminum ore.", 60),
    (TradeSymbol.SILVER_ORE, "Silver Ore", "Conductive precious ore found in rich belts.", 110),
    (TradeSymbol.GOLD_ORE, "Gold Ore", "Dense precious ore prized for circuitry and trade.", 160),
    (TradeSymbol.PLATINUM_ORE, "Platinum Ore", "Rare catalytic ore for advanced reactors.", 240),
    (TradeSymbol.URANITE_ORE, "Uranite Ore", "Radioactive ore refined for fission reactors.", 300),
    (TradeSymbol.MERITIUM_ORE, "Meritium Ore", "Exotic heavy ore used in high-grade alloys.", 380),
    (TradeSymbol.QUARTZ_SAND, "Quartz Sand", "Crystalline silica used in optics and glass.", 35),
    (TradeSymbol.SILICON_CRYSTALS, "Silicon Crystals", "Semiconductor-grade crystalline silicon.", 75),
    (TradeSymbol.PRECIOUS_STONES, "Precious Stones", "High-grade industrial and luxury gemstones.", 220),
    (TradeSymbol.DIAMONDS, "Diamonds", "Ultra-hard crystals used in drills and lasers.", 520),
    (TradeSymbol.ICE_WATER, "Ice Water", "Frozen water harvested for life support and fuel.", 30),
    (TradeSymbol.AMMONIA_ICE, "Ammonia Ice", "Frozen ammonia used in fertilizers and coolants.", 50),
    (TradeSymbol.HYDROCARBON, "Hydrocarbon", "Volatile organic gas siphoned from gas giants.", 65),
    (TradeSymbol.LIQUID_HYDROGEN, "Liquid Hydrogen", "Cryogenic hydrogen for propulsion and reactors.", 80),
    (TradeSymbol.LIQUID_NITROGEN, "Liquid Nitrogen", "Industrial coolant and atmospheric buffer.", 60),
    (TradeSymbol.IRON, "Iron", "Refined structural iron ingots.", 120),
    (TradeSymbol.COPPER, "Copper", "Refined conductive copper bars.", 145),
    (TradeSymbol.ALUMINUM, "Aluminum", "Refined aerospace-grade aluminum.", 155),
    (TradeSymbol.SILVER, "Silver", "Refined high-purity silver.", 260),
    (TradeSymbol.GOLD, "Gold", "Refined gold bullion.", 360),
    (TradeSymbol.PLATINUM, "Platinum", "Refined platinum ingots.", 520),
    (TradeSymbol.URANITE, "Uranite", "Enriched uranite reactor fuel.", 650),
    (TradeSymbol.MERITIUM, "Meritium", "Refined meritium superalloy.", 800),
    (TradeSymbol.PLASTICS, "Plastics", "Synthetic polymers for hull interiors and goods.", 140),
    (TradeSymbol.FAB_MATS, "Fabrication Materials", "Composite structural materials for megastructures.", 420),
    (TradeSymbol.MACHINERY, "Machinery", "Heavy industrial robotics and tooling.", 540),
    (TradeSymbol.ELECTRONICS, "Electronics", "Integrated circuits and avionics assemblies.", 480),
    (TradeSymbol.ADVANCED_CIRCUITRY, "Advanced Circuitry", "High-density quantum-ready circuit boards.", 1_200),
    (TradeSymbol.MICROPROCESSORS, "Microprocessors", "Precision compute chips for starship systems.", 950),
    (TradeSymbol.SHIP_PLATING, "Ship Plating", "Reinforced armor plating for starship hulls.", 680),
    (TradeSymbol.SHIP_PARTS, "Ship Parts", "Replacement thrusters, conduits, and manifolds.", 720),
    (TradeSymbol.EQUIPMENT, "Equipment", "General-purpose colonial and mining gear.", 340),
    (TradeSymbol.FOOD, "Food", "Nutritious rations and agricultural produce.", 95),
    (TradeSymbol.MEDICINE, "Medicine", "Medical supplies and pharmaceuticals.", 380),
    (TradeSymbol.CLOTHING, "Clothing", "Environment-rated apparel and flight suits.", 150),
    (TradeSymbol.FERTILIZERS, "Fertilizers", "Nutrient compounds for orbital farms.", 130),
    (TradeSymbol.FABRICS, "Fabrics", "Woven textiles and synthetic fibers.", 125),
    (TradeSymbol.QUANTUM_STABILIZERS, "Quantum Stabilizers", "Precision coils required to stabilize jump gates.", 2_800),
    (TradeSymbol.EXOTIC_MATTER, "Exotic Matter", "Rare negative-mass particles for jump physics.", 3_500),
    (TradeSymbol.GRAVITON_EMITTERS, "Graviton Emitters", "Field generators for artificial gravity and warp.", 2_400),
)

TRADE_GOODS: tuple[TradeGood, ...] = tuple(
    TradeGood(symbol=sym, name=name, description=desc)
    for sym, name, desc, _ in _TRADE_GOOD_DEFS
)

TRADE_GOODS_BY_SYMBOL: dict[TradeSymbol, TradeGood] = {
    good.symbol: good for good in TRADE_GOODS
}

BASE_TRADE_PRICES: dict[TradeSymbol, int] = {
    sym: price for sym, _, _, price in _TRADE_GOOD_DEFS
}

# ---------------------------------------------------------------------------
# Supply chain (export -> imports)
# ---------------------------------------------------------------------------

SUPPLY_CHAIN: dict[TradeSymbol, tuple[TradeSymbol, ...]] = {
    TradeSymbol.IRON_ORE: (TradeSymbol.IRON,),
    TradeSymbol.COPPER_ORE: (TradeSymbol.COPPER,),
    TradeSymbol.ALUMINUM_ORE: (TradeSymbol.ALUMINUM,),
    TradeSymbol.SILVER_ORE: (TradeSymbol.SILVER,),
    TradeSymbol.GOLD_ORE: (TradeSymbol.GOLD,),
    TradeSymbol.PLATINUM_ORE: (TradeSymbol.PLATINUM,),
    TradeSymbol.URANITE_ORE: (TradeSymbol.URANITE,),
    TradeSymbol.MERITIUM_ORE: (TradeSymbol.MERITIUM,),
    TradeSymbol.HYDROCARBON: (TradeSymbol.FUEL, TradeSymbol.PLASTICS),
    TradeSymbol.ICE_WATER: (TradeSymbol.FOOD, TradeSymbol.LIQUID_HYDROGEN),
    TradeSymbol.AMMONIA_ICE: (TradeSymbol.FERTILIZERS,),
    TradeSymbol.QUARTZ_SAND: (TradeSymbol.SILICON_CRYSTALS, TradeSymbol.FAB_MATS),
    TradeSymbol.SILICON_CRYSTALS: (TradeSymbol.ELECTRONICS, TradeSymbol.MICROPROCESSORS),
    TradeSymbol.IRON: (TradeSymbol.MACHINERY, TradeSymbol.SHIP_PLATING, TradeSymbol.FAB_MATS),
    TradeSymbol.COPPER: (TradeSymbol.ELECTRONICS, TradeSymbol.MACHINERY),
    TradeSymbol.ALUMINUM: (TradeSymbol.SHIP_PLATING, TradeSymbol.SHIP_PARTS),
    TradeSymbol.PLASTICS: (TradeSymbol.EQUIPMENT, TradeSymbol.FAB_MATS),
    TradeSymbol.ELECTRONICS: (TradeSymbol.ADVANCED_CIRCUITRY, TradeSymbol.SHIP_PARTS),
    TradeSymbol.MICROPROCESSORS: (TradeSymbol.ADVANCED_CIRCUITRY,),
    TradeSymbol.ADVANCED_CIRCUITRY: (TradeSymbol.QUANTUM_STABILIZERS,),
    TradeSymbol.PLATINUM: (TradeSymbol.QUANTUM_STABILIZERS,),
    TradeSymbol.EXOTIC_MATTER: (TradeSymbol.ANTIMATTER, TradeSymbol.GRAVITON_EMITTERS),
}

# ---------------------------------------------------------------------------
# Ship modules & mounts catalog
# ---------------------------------------------------------------------------

MODULES: dict[str, ShipModule] = {
    ShipModuleSymbol.MODULE_CARGO_HOLD_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_I,
        name="Cargo Hold I",
        description="A basic cargo hold expanding a ship's carrying capacity by 15 units.",
        capacity=15,
        requirements=ShipRequirements(power=1, crew=0, slots=1),
    ),
    ShipModuleSymbol.MODULE_CARGO_HOLD_II.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_II,
        name="Cargo Hold II",
        description="An expanded cargo bay adding 40 units of storage.",
        capacity=40,
        requirements=ShipRequirements(power=2, crew=2, slots=2),
    ),
    ShipModuleSymbol.MODULE_CARGO_HOLD_III.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_CARGO_HOLD_III,
        name="Cargo Hold III",
        description="A massive freighter hold adding 75 units of storage.",
        capacity=75,
        requirements=ShipRequirements(power=3, crew=4, slots=3),
    ),
    ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_CREW_QUARTERS_I,
        name="Crew Quarters I",
        description="Living quarters supporting additional starship crew.",
        capacity=40,
        requirements=ShipRequirements(power=1, crew=2, slots=1),
    ),
    ShipModuleSymbol.MODULE_MINERAL_PROCESSOR_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_MINERAL_PROCESSOR_I,
        name="Mineral Processor I",
        description="Crushes and sorts extracted ores for efficient storage.",
        requirements=ShipRequirements(power=1, crew=0, slots=2),
    ),
    ShipModuleSymbol.MODULE_GAS_PROCESSOR_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_GAS_PROCESSOR_I,
        name="Gas Processor I",
        description="Compresses and stabilizes siphoned atmospheric gases.",
        requirements=ShipRequirements(power=1, crew=0, slots=2),
    ),
    ShipModuleSymbol.MODULE_MICRO_REFINERY_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_MICRO_REFINERY_I,
        name="Micro Refinery I",
        description="Compact onboard smelter capable of refining raw ores.",
        requirements=ShipRequirements(power=2, crew=1, slots=2),
    ),
    ShipModuleSymbol.MODULE_ORE_REFINERY_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_ORE_REFINERY_I,
        name="Ore Refinery I",
        description="Industrial-scale refinery for converting ore into metals.",
        requirements=ShipRequirements(power=9, crew=15, slots=3),
    ),
    ShipModuleSymbol.MODULE_FUEL_REFINERY_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_FUEL_REFINERY_I,
        name="Fuel Refinery I",
        description="Refines raw hydrocarbons into starship-grade fuel.",
        requirements=ShipRequirements(power=9, crew=15, slots=3),
    ),
    ShipModuleSymbol.MODULE_WARP_DRIVE_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_WARP_DRIVE_I,
        name="Warp Drive I",
        description="Enables interstellar warp travel between star systems.",
        range=2000,
        requirements=ShipRequirements(power=3, crew=2, slots=1),
    ),
    ShipModuleSymbol.MODULE_JUMP_DRIVE_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_JUMP_DRIVE_I,
        name="Jump Drive I",
        description="Allows rapid transit across jump-gate corridors.",
        range=500,
        requirements=ShipRequirements(power=4, crew=10, slots=1),
    ),
    ShipModuleSymbol.MODULE_SHIELD_GENERATOR_I.value: ShipModule(
        symbol=ShipModuleSymbol.MODULE_SHIELD_GENERATOR_I,
        name="Shield Generator I",
        description="Projects a protective energy barrier around the hull.",
        requirements=ShipRequirements(power=2, crew=2, slots=1),
    ),
}

MOUNTS: dict[str, ShipMount] = {
    ShipMountSymbol.MOUNT_SENSOR_ARRAY_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_SENSOR_ARRAY_I,
        name="Sensor Array I",
        description="Short-range optical and gravimetric scanner array.",
        strength=1,
        requirements=ShipRequirements(power=1, crew=0),
    ),
    ShipMountSymbol.MOUNT_SENSOR_ARRAY_II.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_SENSOR_ARRAY_II,
        name="Sensor Array II",
        description="Medium-range deep-space scanner suite.",
        strength=4,
        requirements=ShipRequirements(power=2, crew=2),
    ),
    ShipMountSymbol.MOUNT_MINING_LASER_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_MINING_LASER_I,
        name="Mining Laser I",
        description="Focused industrial laser for fracturing surface ores.",
        strength=3,
        requirements=ShipRequirements(power=1, crew=0),
    ),
    ShipMountSymbol.MOUNT_MINING_LASER_II.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_MINING_LASER_II,
        name="Mining Laser II",
        description="High-output mining beam capable of deeper cuts.",
        strength=5,
        requirements=ShipRequirements(power=2, crew=2),
    ),
    ShipMountSymbol.MOUNT_GAS_SIPHON_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_GAS_SIPHON_I,
        name="Gas Siphon I",
        description="Atmospheric intake array for harvesting gas giants.",
        strength=10,
        requirements=ShipRequirements(power=1, crew=0),
    ),
    ShipMountSymbol.MOUNT_SURVEYOR_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_SURVEYOR_I,
        name="Surveyor I",
        description="Subsurface spectrometer for identifying rich ore deposits.",
        strength=1,
        deposits=[
            TradeSymbol.QUARTZ_SAND.value,
            TradeSymbol.SILICON_CRYSTALS.value,
            TradeSymbol.PRECIOUS_STONES.value,
            TradeSymbol.ICE_WATER.value,
            TradeSymbol.AMMONIA_ICE.value,
            TradeSymbol.IRON_ORE.value,
            TradeSymbol.COPPER_ORE.value,
            TradeSymbol.SILVER_ORE.value,
            TradeSymbol.ALUMINUM_ORE.value,
            TradeSymbol.GOLD_ORE.value,
            TradeSymbol.PLATINUM_ORE.value,
        ],
        requirements=ShipRequirements(power=1, crew=2),
    ),
    ShipMountSymbol.MOUNT_LASER_CANNON_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_LASER_CANNON_I,
        name="Laser Cannon I",
        description="Defensive directed-energy weapon mount.",
        strength=25,
        requirements=ShipRequirements(power=2, crew=1),
    ),
    ShipMountSymbol.MOUNT_MISSILE_LAUNCHER_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_MISSILE_LAUNCHER_I,
        name="Missile Launcher I",
        description="Guided ordnance pod for medium combat vessels.",
        strength=30,
        requirements=ShipRequirements(power=1, crew=2),
    ),
    ShipMountSymbol.MOUNT_TURRET_I.value: ShipMount(
        symbol=ShipMountSymbol.MOUNT_TURRET_I,
        name="Rotary Turret I",
        description="Point-defense ballistic turret for escort ships.",
        strength=15,
        requirements=ShipRequirements(power=1, crew=1),
    ),
}

# ---------------------------------------------------------------------------
# Ship component builders & templates (all 13 canonical ShipTypes)
# ---------------------------------------------------------------------------


def _frame(
    symbol: ShipFrameSymbol,
    name: str,
    desc: str,
    module_slots: int,
    mounting_points: int,
    fuel_capacity: int,
    power: int,
    crew: int,
) -> ShipFrame:
    return ShipFrame(
        symbol=symbol,
        name=name,
        description=desc,
        condition=1.0,
        integrity=1.0,
        quality=1.0,
        moduleSlots=module_slots,
        mountingPoints=mounting_points,
        fuelCapacity=fuel_capacity,
        requirements=ShipRequirements(power=power, crew=crew),
    )


def _reactor(
    symbol: ShipReactorSymbol,
    name: str,
    desc: str,
    power_output: int,
    crew: int,
) -> ShipReactor:
    return ShipReactor(
        symbol=symbol,
        name=name,
        description=desc,
        condition=1.0,
        integrity=1.0,
        quality=1.0,
        powerOutput=power_output,
        requirements=ShipRequirements(crew=crew),
    )


def _engine(
    symbol: ShipEngineSymbol,
    name: str,
    desc: str,
    speed: int,
    power: int,
    crew: int,
) -> ShipEngine:
    return ShipEngine(
        symbol=symbol,
        name=name,
        description=desc,
        condition=1.0,
        integrity=1.0,
        quality=1.0,
        speed=speed,
        requirements=ShipRequirements(power=power, crew=crew),
    )


def build_ship_templates() -> dict[ShipType, ShipyardShip]:
    """Return canonical ShipyardShip templates for all 13 ShipTypes."""
    solar_i = _reactor(
        ShipReactorSymbol.REACTOR_SOLAR_I,
        "Solar Reactor I",
        "Compact photovoltaic reactor requiring no crew.",
        power_output=3,
        crew=0,
    )
    chemical_i = _reactor(
        ShipReactorSymbol.REACTOR_CHEMICAL_I,
        "Chemical Reactor I",
        "Reliable chemical fuel-cell reactor for light vessels.",
        power_output=15,
        crew=3,
    )
    fission_i = _reactor(
        ShipReactorSymbol.REACTOR_FISSION_I,
        "Fission Reactor I",
        "High-output nuclear fission core for medium hulls.",
        power_output=31,
        crew=8,
    )
    fusion_i = _reactor(
        ShipReactorSymbol.REACTOR_FUSION_I,
        "Fusion Reactor I",
        "Sustained magnetic fusion reactor for heavy starships.",
        power_output=40,
        crew=12,
    )
    antimatter_i = _reactor(
        ShipReactorSymbol.REACTOR_ANTIMATTER_I,
        "Antimatter Reactor I",
        "Peak-output antimatter core for capital freighters.",
        power_output=60,
        crew=18,
    )

    impulse_i = _engine(
        ShipEngineSymbol.ENGINE_IMPULSE_DRIVE_I,
        "Impulse Drive I",
        "Simple thruster drive for short intra-system hops.",
        speed=9,
        power=1,
        crew=0,
    )
    ion_i = _engine(
        ShipEngineSymbol.ENGINE_ION_DRIVE_I,
        "Ion Drive I",
        "Efficient electrostatic ion propulsion unit.",
        speed=18,
        power=3,
        crew=3,
    )
    ion_ii = _engine(
        ShipEngineSymbol.ENGINE_ION_DRIVE_II,
        "Ion Drive II",
        "High-thrust dual-stage ion drive.",
        speed=30,
        power=6,
        crew=8,
    )
    hyper_i = _engine(
        ShipEngineSymbol.ENGINE_HYPER_DRIVE_I,
        "Hyper Drive I",
        "High-velocity deep-space propulsion system.",
        speed=36,
        power=10,
        crew=12,
    )

    return {
        ShipType.SHIP_PROBE: ShipyardShip(
            type=ShipType.SHIP_PROBE,
            name="Satellite Probe",
            description="An automated probe for scouting markets and waypoints.",
            supply=SupplyLevel.HIGH,
            activity=ActivityLevel.STRONG,
            purchasePrice=25_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_PROBE,
                "Frame Probe",
                "Lightweight unmanned probe chassis.",
                module_slots=0,
                mounting_points=0,
                fuel_capacity=0,
                power=1,
                crew=0,
            ),
            reactor=solar_i,
            engine=impulse_i,
            modules=[],
            mounts=[],
            crew=ShipyardShipCrew(required=0, capacity=0),
        ),
        ShipType.SHIP_MINING_DRONE: ShipyardShip(
            type=ShipType.SHIP_MINING_DRONE,
            name="Mining Drone",
            description="A compact drone outfitted for asteroid ore extraction.",
            supply=SupplyLevel.HIGH,
            activity=ActivityLevel.STRONG,
            purchasePrice=45_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_DRONE,
                "Frame Drone",
                "Small utility drone frame.",
                module_slots=3,
                mounting_points=2,
                fuel_capacity=80,
                power=1,
                crew=0,
            ),
            reactor=chemical_i,
            engine=impulse_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_I.value],
                MODULES[ShipModuleSymbol.MODULE_MINERAL_PROCESSOR_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_MINING_LASER_I.value],
            ],
            crew=ShipyardShipCrew(required=3, capacity=4),
        ),
        ShipType.SHIP_SIPHON_DRONE: ShipyardShip(
            type=ShipType.SHIP_SIPHON_DRONE,
            name="Siphon Drone",
            description="An atmospheric harvesting drone designed for gas giants.",
            supply=SupplyLevel.MODERATE,
            activity=ActivityLevel.GROWING,
            purchasePrice=50_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_DRONE,
                "Frame Drone",
                "Small utility drone frame.",
                module_slots=3,
                mounting_points=2,
                fuel_capacity=80,
                power=1,
                crew=0,
            ),
            reactor=chemical_i,
            engine=impulse_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_I.value],
                MODULES[ShipModuleSymbol.MODULE_GAS_PROCESSOR_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_GAS_SIPHON_I.value],
            ],
            crew=ShipyardShipCrew(required=3, capacity=4),
        ),
        ShipType.SHIP_LIGHT_SHUTTLE: ShipyardShip(
            type=ShipType.SHIP_LIGHT_SHUTTLE,
            name="Light Shuttle",
            description="An agile cargo shuttle suited for intra-system trade.",
            supply=SupplyLevel.HIGH,
            activity=ActivityLevel.STRONG,
            purchasePrice=85_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_SHUTTLE,
                "Frame Shuttle",
                "Compact commercial shuttle hull.",
                module_slots=4,
                mounting_points=1,
                fuel_capacity=300,
                power=1,
                crew=10,
            ),
            reactor=chemical_i,
            engine=ion_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_II.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
            ],
            mounts=[],
            crew=ShipyardShipCrew(required=20, capacity=40),
        ),
        ShipType.SHIP_LIGHT_HAULER: ShipyardShip(
            type=ShipType.SHIP_LIGHT_HAULER,
            name="Light Hauler",
            description="A dependable light freighter with generous cargo capacity.",
            supply=SupplyLevel.MODERATE,
            activity=ActivityLevel.GROWING,
            purchasePrice=160_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_LIGHT_FREIGHTER,
                "Frame Light Freighter",
                "Reinforced mid-size transport hull.",
                module_slots=6,
                mounting_points=2,
                fuel_capacity=600,
                power=2,
                crew=20,
            ),
            reactor=fission_i,
            engine=ion_ii,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_II.value],
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_II.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_TURRET_I.value],
            ],
            crew=ShipyardShipCrew(required=40, capacity=60),
        ),
        ShipType.SHIP_COMMAND_FRIGATE: ShipyardShip(
            type=ShipType.SHIP_COMMAND_FRIGATE,
            name="Command Frigate",
            description="A versatile flagship combining cargo, mining, and sensor capabilities.",
            supply=SupplyLevel.MODERATE,
            activity=ActivityLevel.STRONG,
            purchasePrice=320_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_FRIGATE,
                "Frame Frigate",
                "Multi-role command vessel frame.",
                module_slots=8,
                mounting_points=5,
                fuel_capacity=400,
                power=8,
                crew=25,
            ),
            reactor=fission_i,
            engine=ion_ii,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_II.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
                MODULES[ShipModuleSymbol.MODULE_MINERAL_PROCESSOR_I.value],
                MODULES[ShipModuleSymbol.MODULE_WARP_DRIVE_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_SENSOR_ARRAY_II.value],
                MOUNTS[ShipMountSymbol.MOUNT_MINING_LASER_II.value],
                MOUNTS[ShipMountSymbol.MOUNT_SURVEYOR_I.value],
            ],
            crew=ShipyardShipCrew(required=50, capacity=80),
        ),
        ShipType.SHIP_ORE_HOUND: ShipyardShip(
            type=ShipType.SHIP_ORE_HOUND,
            name="Ore Hound",
            description="A dedicated mining vessel built for sustained belt operations.",
            supply=SupplyLevel.MODERATE,
            activity=ActivityLevel.GROWING,
            purchasePrice=140_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_MINER,
                "Frame Miner",
                "Armored industrial excavation frame.",
                module_slots=5,
                mounting_points=3,
                fuel_capacity=400,
                power=5,
                crew=15,
            ),
            reactor=fission_i,
            engine=ion_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_II.value],
                MODULES[ShipModuleSymbol.MODULE_MINERAL_PROCESSOR_I.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_MINING_LASER_II.value],
                MOUNTS[ShipMountSymbol.MOUNT_SURVEYOR_I.value],
            ],
            crew=ShipyardShipCrew(required=30, capacity=45),
        ),
        ShipType.SHIP_SURVEYOR: ShipyardShip(
            type=ShipType.SHIP_SURVEYOR,
            name="Surveyor Vessel",
            description="A specialized scout outfitted with high-precision survey arrays.",
            supply=SupplyLevel.MODERATE,
            activity=ActivityLevel.WEAK,
            purchasePrice=110_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_DRONE,
                "Frame Drone",
                "Agile reconnaissance chassis.",
                module_slots=3,
                mounting_points=3,
                fuel_capacity=200,
                power=2,
                crew=4,
            ),
            reactor=chemical_i,
            engine=ion_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_SURVEYOR_I.value],
                MOUNTS[ShipMountSymbol.MOUNT_SENSOR_ARRAY_II.value],
            ],
            crew=ShipyardShipCrew(required=12, capacity=20),
        ),
        ShipType.SHIP_EXPLORER: ShipyardShip(
            type=ShipType.SHIP_EXPLORER,
            name="Deep-Space Explorer",
            description="Long-range exploration ship equipped with warp drive and sensors.",
            supply=SupplyLevel.LIMITED,
            activity=ActivityLevel.GROWING,
            purchasePrice=290_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_EXPLORER,
                "Frame Explorer",
                "Long-endurance frontier exploration hull.",
                module_slots=8,
                mounting_points=4,
                fuel_capacity=900,
                power=5,
                crew=20,
            ),
            reactor=fusion_i,
            engine=hyper_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_II.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
                MODULES[ShipModuleSymbol.MODULE_WARP_DRIVE_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_SENSOR_ARRAY_II.value],
                MOUNTS[ShipMountSymbol.MOUNT_SURVEYOR_I.value],
            ],
            crew=ShipyardShipCrew(required=40, capacity=60),
        ),
        ShipType.SHIP_INTERCEPTOR: ShipyardShip(
            type=ShipType.SHIP_INTERCEPTOR,
            name="Interceptor",
            description="Fast patrol craft built for rapid response and escort duty.",
            supply=SupplyLevel.LIMITED,
            activity=ActivityLevel.WEAK,
            purchasePrice=210_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_INTERCEPTOR,
                "Frame Interceptor",
                "High-speed combat interceptor frame.",
                module_slots=4,
                mounting_points=3,
                fuel_capacity=300,
                power=4,
                crew=10,
            ),
            reactor=fission_i,
            engine=hyper_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_SHIELD_GENERATOR_I.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_LASER_CANNON_I.value],
                MOUNTS[ShipMountSymbol.MOUNT_MISSILE_LAUNCHER_I.value],
            ],
            crew=ShipyardShipCrew(required=25, capacity=40),
        ),
        ShipType.SHIP_HEAVY_FREIGHTER: ShipyardShip(
            type=ShipType.SHIP_HEAVY_FREIGHTER,
            name="Heavy Freighter",
            description="High-capacity commercial hauler for bulk trade routes.",
            supply=SupplyLevel.LIMITED,
            activity=ActivityLevel.GROWING,
            purchasePrice=540_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_HEAVY_FREIGHTER,
                "Frame Heavy Freighter",
                "Heavy-duty interstellar transport hull.",
                module_slots=10,
                mounting_points=3,
                fuel_capacity=1200,
                power=6,
                crew=35,
            ),
            reactor=fusion_i,
            engine=ion_ii,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_III.value],
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_III.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
                MODULES[ShipModuleSymbol.MODULE_WARP_DRIVE_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_TURRET_I.value],
            ],
            crew=ShipyardShipCrew(required=60, capacity=90),
        ),
        ShipType.SHIP_REFINING_FREIGHTER: ShipyardShip(
            type=ShipType.SHIP_REFINING_FREIGHTER,
            name="Refining Freighter",
            description="Mobile industrial freighter equipped with an onboard ore refinery.",
            supply=SupplyLevel.SCARCE,
            activity=ActivityLevel.WEAK,
            purchasePrice=620_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_HEAVY_FREIGHTER,
                "Frame Heavy Freighter",
                "Heavy-duty industrial hull.",
                module_slots=10,
                mounting_points=3,
                fuel_capacity=1000,
                power=6,
                crew=35,
            ),
            reactor=fusion_i,
            engine=ion_ii,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_III.value],
                MODULES[ShipModuleSymbol.MODULE_ORE_REFINERY_I.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_TURRET_I.value],
            ],
            crew=ShipyardShipCrew(required=70, capacity=100),
        ),
        ShipType.SHIP_BULK_FREIGHTER: ShipyardShip(
            type=ShipType.SHIP_BULK_FREIGHTER,
            name="Bulk Freighter",
            description="Colossal super-freighter engineered for sector-scale logistics.",
            supply=SupplyLevel.SCARCE,
            activity=ActivityLevel.WEAK,
            purchasePrice=980_000,
            frame=_frame(
                ShipFrameSymbol.FRAME_BULK_FREIGHTER,
                "Frame Bulk Freighter",
                "Massive bulk cargo hull.",
                module_slots=12,
                mounting_points=4,
                fuel_capacity=2000,
                power=10,
                crew=50,
            ),
            reactor=antimatter_i,
            engine=hyper_i,
            modules=[
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_III.value],
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_III.value],
                MODULES[ShipModuleSymbol.MODULE_CARGO_HOLD_III.value],
                MODULES[ShipModuleSymbol.MODULE_CREW_QUARTERS_I.value],
                MODULES[ShipModuleSymbol.MODULE_WARP_DRIVE_I.value],
            ],
            mounts=[
                MOUNTS[ShipMountSymbol.MOUNT_TURRET_I.value],
            ],
            crew=ShipyardShipCrew(required=90, capacity=130),
        ),
    }


SHIP_TEMPLATES: dict[ShipType, ShipyardShip] = build_ship_templates()

# ---------------------------------------------------------------------------
# Server announcements & links
# ---------------------------------------------------------------------------

DEFAULT_ANNOUNCEMENTS: tuple[Announcement, ...] = (
    Announcement(
        title="Welcome to ForkTraders",
        body="Self-hosted SpaceTraders API v2.3.0 server running the default simulation.",
    ),
)

DEFAULT_LINKS: tuple[ServerLink, ...] = (
    ServerLink(name="SpaceTraders API Docs", url="https://docs.spacetraders.io/"),
    ServerLink(name="ForkTraders Repository", url="https://github.com/forktraders/forktraders.io"),
)
