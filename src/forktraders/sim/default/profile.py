"""Default simulation profile factories and SimulationRegistry registration."""

from __future__ import annotations

from forktraders.sim.default.config import DefaultSimSettings
from forktraders.sim.default.contracts import DefaultContractSimulator
from forktraders.sim.default.exploration import DefaultExplorationSimulator
from forktraders.sim.default.extraction import DefaultExtractionSimulator
from forktraders.sim.default.market import DefaultMarketSimulator
from forktraders.sim.default.navigation import DefaultNavigationSimulator
from forktraders.sim.default.onboarding import DefaultOnboardingSimulator
from forktraders.sim.default.shipyard import DefaultShipyardSimulator
from forktraders.sim.default.universe import DefaultUniverseGenerator
from forktraders.sim.registry import SimulationContext, SimulationProfile, SimulationRegistry


def make_default_universe(_context: SimulationContext) -> DefaultUniverseGenerator:
    return DefaultUniverseGenerator(DefaultSimSettings())


def make_default_onboarding(_context: SimulationContext) -> DefaultOnboardingSimulator:
    return DefaultOnboardingSimulator(DefaultSimSettings())


def make_default_navigation(_context: SimulationContext) -> DefaultNavigationSimulator:
    return DefaultNavigationSimulator(DefaultSimSettings())


def make_default_exploration(_context: SimulationContext) -> DefaultExplorationSimulator:
    return DefaultExplorationSimulator(DefaultSimSettings())


def make_default_extraction(_context: SimulationContext) -> DefaultExtractionSimulator:
    return DefaultExtractionSimulator(DefaultSimSettings())


def make_default_market(_context: SimulationContext) -> DefaultMarketSimulator:
    return DefaultMarketSimulator(DefaultSimSettings())


def make_default_shipyard(_context: SimulationContext) -> DefaultShipyardSimulator:
    return DefaultShipyardSimulator(DefaultSimSettings())


def make_default_contracts(_context: SimulationContext) -> DefaultContractSimulator:
    return DefaultContractSimulator(DefaultSimSettings())


def build_default_profile() -> SimulationProfile:
    """Return the SimulationProfile for the built-in 'default' simulation."""
    return SimulationProfile(
        universe=make_default_universe,
        onboarding=make_default_onboarding,
        navigation=make_default_navigation,
        exploration=make_default_exploration,
        extraction=make_default_extraction,
        market=make_default_market,
        shipyard=make_default_shipyard,
        contracts=make_default_contracts,
    )


def register_default_profile(registry: SimulationRegistry) -> None:
    """Register the 'default' simulation profile on the given SimulationRegistry."""
    registry.register_profile("default", build_default_profile())


def create_default_registry() -> SimulationRegistry:
    """Create a SimulationRegistry pre-populated with the 'default' profile."""
    registry = SimulationRegistry()
    register_default_profile(registry)
    return registry
