"""Agent registration, account inspection, public/private agents, and factions service."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import re
from typing import Any
from uuid import uuid4

from surrealdb import AsyncSurreal

from forktraders.db.repositories.account_repo import AccountRepository
from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.server_repo import ServerRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import OnboardingSimulator, StartingShipSpec
from forktraders.schemas.agent import (
    Agent,
    AgentEvent,
    Contract,
    ContractPayment,
    ContractTerms,
    PublicAgent,
)
from forktraders.schemas.enums import (
    ContractType,
    FactionSymbol,
    ShipCrewRotation,
    ShipNavFlightMode,
    ShipNavStatus,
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
from forktraders.schemas.world import Faction, Waypoint
from forktraders.services.auth_service import AuthService

_AGENT_SYMBOL_RE = re.compile(r"^[A-Z0-9-_]{3,14}$")


def _build_starting_ship(
    *,
    ship_symbol: str,
    faction_symbol: str,
    spec: StartingShipSpec,
    hq_waypoint: Waypoint,
    now: datetime,
) -> Ship:
    tmpl = spec.template
    route_wp = ShipNavRouteWaypoint(
        symbol=hq_waypoint.symbol,
        type=hq_waypoint.type,
        systemSymbol=hq_waypoint.systemSymbol,
        x=hq_waypoint.x,
        y=hq_waypoint.y,
    )
    cargo_capacity = sum(
        int(mod.capacity or 0)
        for mod in tmpl.modules
        if "CARGO_HOLD" in mod.symbol.value
    )
    fuel_capacity = tmpl.frame.fuelCapacity
    crew_current = min(tmpl.crew.capacity, max(0, tmpl.crew.required))

    return Ship(
        symbol=ship_symbol,
        registration=ShipRegistration(
            name=ship_symbol,
            factionSymbol=faction_symbol,
            role=spec.role,
        ),
        nav=ShipNav(
            systemSymbol=hq_waypoint.systemSymbol,
            waypointSymbol=hq_waypoint.symbol,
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
            current=crew_current,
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
        cargo=ShipCargo(
            capacity=cargo_capacity,
            units=0,
            inventory=[],
        ),
        fuel=ShipFuel(
            current=fuel_capacity,
            capacity=fuel_capacity,
            consumed=ShipFuelConsumed(amount=0, timestamp=now),
        ),
        cooldown=Cooldown(
            shipSymbol=ship_symbol,
            totalSeconds=0,
            remainingSeconds=0,
            expiration=None,
        ),
    )


class AgentService:
    """Application service for registration, account, agents, and factions."""

    def __init__(
        self,
        db: AsyncSurreal,
        auth_service: AuthService,
        onboarding_simulator: OnboardingSimulator,
    ) -> None:
        self._db = db
        self._auth = auth_service
        self._onboarding = onboarding_simulator
        self._account_repo = AccountRepository(db)
        self._agent_repo = AgentRepository(db)
        self._server_repo = ServerRepository(db)
        self._universe_repo = UniverseRepository(db)

    async def register_agent(
        self,
        *,
        account_id: str,
        symbol: str,
        faction_symbol: FactionSymbol | str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        normalized_symbol = symbol.strip().upper()
        if not _AGENT_SYMBOL_RE.match(normalized_symbol):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Agent symbol must be 3-14 characters matching ^[a-zA-Z0-9-_]+$.",
                status_code=422,
            )

        server_state = await self._server_repo.get_server_state()
        if server_state is None or "reset_id" not in server_state:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Server universe has not been initialized.",
                status_code=503,
            )

        account = await self._account_repo.get_account(account_id)
        if account is None:
            raise AppError(
                ErrorCode.ACCOUNT_NOT_FOUND,
                f"Account {account_id!r} not found.",
                status_code=401,
            )

        raw_faction_sym = (
            faction_symbol.value
            if isinstance(faction_symbol, FactionSymbol)
            else str(faction_symbol).strip().upper()
        )
        faction = await self._universe_repo.get_faction(raw_faction_sym)
        if faction is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Faction {raw_faction_sym!r} not found.",
                status_code=404,
            )
        if not faction.isRecruiting:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Faction {faction.symbol.value} is not currently recruiting new agents.",
                status_code=400,
            )

        if await self._agent_repo.get_agent_row(normalized_symbol) is not None:
            raise AppError(
                ErrorCode.AGENT_SYMBOL_CONFLICT,
                f"Agent symbol {normalized_symbol!r} is already claimed.",
                status_code=409,
            )

        faction_waypoints = await self._universe_repo.list_faction_waypoints(faction.symbol.value)
        ship_templates = await self._server_repo.get_ship_templates()

        plan = await self._onboarding.plan_agent_onboarding(
            agent_symbol=normalized_symbol,
            faction=faction,
            faction_waypoints=faction_waypoints,
            ship_templates=ship_templates,
            now=ts,
        )

        hq_wp = await self._universe_repo.get_waypoint_raw(plan.headquarters_waypoint_symbol)
        if hq_wp is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Headquarters waypoint {plan.headquarters_waypoint_symbol!r} not found.",
                status_code=404,
            )

        ships: list[Ship] = []
        for idx, spec in enumerate(plan.starting_ships, start=1):
            ship_symbol = f"{normalized_symbol}-{idx}"
            ships.append(
                _build_starting_ship(
                    ship_symbol=ship_symbol,
                    faction_symbol=faction.symbol.value,
                    spec=spec,
                    hq_waypoint=hq_wp,
                    now=ts,
                )
            )

        contract_id = f"ctr-{uuid4().hex[:16]}"
        if plan.initial_contract is not None:
            draft = plan.initial_contract
            contract = Contract(
                id=contract_id,
                factionSymbol=faction.symbol.value,
                type=draft.type,
                terms=draft.terms,
                accepted=False,
                fulfilled=False,
                expiration=draft.deadline_to_accept,
                deadlineToAccept=draft.deadline_to_accept,
            )
        else:
            fallback_deadline = ts + timedelta(hours=24)
            contract = Contract(
                id=contract_id,
                factionSymbol=faction.symbol.value,
                type=ContractType.PROCUREMENT,
                terms=ContractTerms(
                    deadline=ts + timedelta(days=7),
                    payment=ContractPayment(onAccepted=0, onFulfilled=0),
                    deliver=[],
                ),
                accepted=False,
                fulfilled=False,
                expiration=fallback_deadline,
                deadlineToAccept=fallback_deadline,
            )

        agent = Agent(
            accountId=account_id,
            symbol=normalized_symbol,
            headquarters=hq_wp.symbol,
            credits=plan.starting_credits,
            startingFaction=faction.symbol.value,
            shipCount=len(ships),
        )

        visited_systems = [hq_wp.systemSymbol, *(s.nav.systemSymbol for s in ships)]
        reset_id = str(server_state["reset_id"])
        reset_date = str(server_state["reset_date"])

        await self._agent_repo.create_registered_agent(
            account_id=account_id,
            agent=agent,
            reset_id=reset_id,
            ships=ships,
            contract=contract,
            initial_faction_reputation=plan.initial_faction_reputation,
            visited_systems=visited_systems,
            now=ts,
        )

        token = self._auth.issue_agent_token(
            agent_symbol=normalized_symbol,
            account_id=account_id,
            reset_id=reset_id,
            reset_date=reset_date,
            token_version=1,
        )

        return {
            "token": token,
            "agent": agent,
            "faction": faction,
            "contract": contract,
            "ships": ships,
        }

    async def get_my_account(self, account_id: str) -> dict[str, Any]:
        acc = await self._account_repo.get_account(account_id)
        if acc is None:
            raise AppError(
                ErrorCode.ACCOUNT_NOT_FOUND,
                f"Account {account_id!r} not found.",
                status_code=404,
            )
        return {
            "account": {
                "id": acc["id"],
                "email": acc["email"],
                "createdAt": acc["created_at"],
            }
        }

    async def get_my_agent(self, agent_symbol: str) -> Agent:
        agent = await self._agent_repo.get_agent(agent_symbol)
        if agent is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {agent_symbol!r} not found.",
                status_code=404,
            )
        return agent

    async def get_my_agent_events(self, agent_symbol: str) -> list[AgentEvent]:
        return await self._agent_repo.list_agent_events(agent_symbol)

    async def list_public_agents(self, page: int, limit: int) -> tuple[list[PublicAgent], int]:
        return await self._agent_repo.list_public_agents(page=page, limit=limit)

    async def get_public_agent(self, agent_symbol: str) -> PublicAgent:
        agent = await self._agent_repo.get_public_agent(agent_symbol)
        if agent is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {agent_symbol!r} not found.",
                status_code=404,
            )
        return agent

    async def list_factions(self, page: int, limit: int) -> tuple[list[Faction], int]:
        return await self._universe_repo.list_factions(page=page, limit=limit)

    async def get_faction(self, faction_symbol: str) -> Faction:
        faction = await self._universe_repo.get_faction(faction_symbol)
        if faction is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Faction {faction_symbol!r} not found.",
                status_code=404,
            )
        return faction

    async def list_my_factions(
        self,
        agent_symbol: str,
        page: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int]:
        return await self._agent_repo.list_my_factions(
            agent_symbol=agent_symbol,
            page=page,
            limit=limit,
        )
