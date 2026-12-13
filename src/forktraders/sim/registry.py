"""Simulation registry, context, and bundle assembly."""

from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from typing import TypeVar

from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.domain.simulation import (
    ContractSimulator,
    ExplorationSimulator,
    ExtractionSimulator,
    MarketSimulator,
    NavigationSimulator,
    OnboardingSimulator,
    ShipyardSimulator,
    UniverseGenerator,
)

TProtocol = TypeVar("TProtocol")


@dataclass(frozen=True, slots=True)
class SimulationContext:
    db: AsyncSurreal
    env_prefix: str = "ST_SIM_"


@dataclass(frozen=True, slots=True)
class SimulationBundle:
    universe: UniverseGenerator
    onboarding: OnboardingSimulator
    navigation: NavigationSimulator
    exploration: ExplorationSimulator
    extraction: ExtractionSimulator
    market: MarketSimulator
    shipyard: ShipyardSimulator
    contracts: ContractSimulator


SimFactory = Callable[[SimulationContext], object]


@dataclass(frozen=True, slots=True)
class SimulationProfile:
    universe: SimFactory
    onboarding: SimFactory
    navigation: SimFactory
    exploration: SimFactory
    extraction: SimFactory
    market: SimFactory
    shipyard: SimFactory
    contracts: SimFactory


class SimulationRegistry:
    """Registry for simulation profiles and dotted-path subsystem overrides."""

    def __init__(self) -> None:
        self._profiles: dict[str, SimulationProfile] = {}

    def register_profile(self, name: str, profile: SimulationProfile) -> None:
        self._profiles[name] = profile

    def get_profile(self, name: str) -> SimulationProfile:
        if name not in self._profiles:
            available = ", ".join(sorted(self._profiles)) or "<none>"
            raise KeyError(f"Unknown simulation profile {name!r} (available: {available})")
        return self._profiles[name]

    def _resolve_factory(
        self,
        spec: str | None,
        fallback: SimFactory,
        attr: str,
    ) -> SimFactory:
        if spec is None:
            return fallback
        if ":" in spec:
            module_name, attr_name = spec.split(":", 1)
            mod = import_module(module_name)
            factory = getattr(mod, attr_name)
            if not callable(factory):
                raise TypeError(f"Factory {spec!r} is not callable")
            return factory
        profile = self.get_profile(spec)
        return getattr(profile, attr)

    @staticmethod
    def _build_and_verify(
        factory: SimFactory,
        context: SimulationContext,
        protocol: type[TProtocol],
        name: str,
    ) -> TProtocol:
        impl = factory(context)
        if not isinstance(impl, protocol):
            raise TypeError(
                f"Simulation component {name!r} ({type(impl).__name__}) "
                f"does not satisfy protocol {protocol.__name__}"
            )
        return impl

    def build(self, settings: AppSettings, context: SimulationContext) -> SimulationBundle:
        base = self.get_profile(settings.sim_profile)
        return SimulationBundle(
            universe=self._build_and_verify(
                self._resolve_factory(settings.sim_universe, base.universe, "universe"),
                context,
                UniverseGenerator,
                "universe",
            ),
            onboarding=self._build_and_verify(
                self._resolve_factory(settings.sim_onboarding, base.onboarding, "onboarding"),
                context,
                OnboardingSimulator,
                "onboarding",
            ),
            navigation=self._build_and_verify(
                self._resolve_factory(settings.sim_navigation, base.navigation, "navigation"),
                context,
                NavigationSimulator,
                "navigation",
            ),
            exploration=self._build_and_verify(
                self._resolve_factory(settings.sim_exploration, base.exploration, "exploration"),
                context,
                ExplorationSimulator,
                "exploration",
            ),
            extraction=self._build_and_verify(
                self._resolve_factory(settings.sim_extraction, base.extraction, "extraction"),
                context,
                ExtractionSimulator,
                "extraction",
            ),
            market=self._build_and_verify(
                self._resolve_factory(settings.sim_market, base.market, "market"),
                context,
                MarketSimulator,
                "market",
            ),
            shipyard=self._build_and_verify(
                self._resolve_factory(settings.sim_shipyard, base.shipyard, "shipyard"),
                context,
                ShipyardSimulator,
                "shipyard",
            ),
            contracts=self._build_and_verify(
                self._resolve_factory(settings.sim_contracts, base.contracts, "contracts"),
                context,
                ContractSimulator,
                "contracts",
            ),
        )
