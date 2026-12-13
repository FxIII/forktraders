"""Contract lifecycle service: listing, negotiation, acceptance, delivery, fulfillment, and expiration clawback."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from surrealdb import AsyncSurreal

from forktraders.db.repositories.agent_repo import AgentRepository
from forktraders.db.repositories.contract_repo import ContractRecord, ContractRepository
from forktraders.db.repositories.ship_repo import ShipRepository
from forktraders.db.repositories.universe_repo import UniverseRepository
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import ContractSimulator
from forktraders.schemas.agent import Agent, Contract
from forktraders.schemas.enums import ShipNavStatus, TradeSymbol
from forktraders.schemas.fleet import ShipCargo
from forktraders.services.reconciliation import reconcile_ship_arrival


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_active_contract(record: ContractRecord, now: datetime) -> bool:
    contract = record.contract
    if contract.fulfilled or record.revoked:
        return False
    if contract.accepted:
        return _ensure_utc(contract.terms.deadline) > now
    accept_deadline = _ensure_utc(contract.deadlineToAccept or contract.expiration)
    return accept_deadline > now


def _is_reclaimable_expired(record: ContractRecord, now: datetime) -> bool:
    contract = record.contract
    return (
        contract.accepted
        and not contract.fulfilled
        and not record.revoked
        and _ensure_utc(contract.terms.deadline) <= now
    )


class ContractService:
    """Application service for SpaceTraders contracts and faction reputation progression."""

    def __init__(
        self,
        db: AsyncSurreal,
        contracts: ContractSimulator,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._contracts = contracts
        self._clock = clock or (lambda: datetime.now(UTC))
        self._contract_repo = ContractRepository(db)
        self._agent_repo = AgentRepository(db)
        self._ship_repo = ShipRepository(db)
        self._universe_repo = UniverseRepository(db)

    def _now(self, now: datetime | None) -> datetime:
        return _ensure_utc(now if now is not None else self._clock())

    async def list_contracts(
        self,
        agent_symbol: str,
        page: int = 1,
        limit: int = 10,
        *,
        now: datetime | None = None,
    ) -> tuple[list[Contract], int]:
        """Reclaim any expired accepted unfulfilled contracts, then return a paginated list."""
        current_time = self._now(now)
        await self._contract_repo.reclaim_all_expired_contracts_occ(
            agent_symbol,
            now=current_time,
        )
        return await self._contract_repo.list_agent_contracts(
            agent_symbol,
            page=page,
            limit=limit,
        )

    async def get_contract(
        self,
        agent_symbol: str,
        contract_id: str,
        *,
        now: datetime | None = None,
    ) -> Contract:
        """Fetch a specific contract owned by `agent_symbol`, lazily reclaiming if expired."""
        current_time = self._now(now)
        record = await self._contract_repo.get_agent_contract_record(agent_symbol, contract_id)
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Contract {contract_id!r} not found.",
                status_code=404,
            )
        if _is_reclaimable_expired(record, current_time):
            reclaimed_contract, _ = await self._contract_repo.reclaim_expired_contract_occ(
                agent_symbol,
                contract_id,
                now=current_time,
            )
            return reclaimed_contract
        return record.contract

    async def negotiate_contract(
        self,
        agent_symbol: str,
        ship_symbol: str,
        *,
        now: datetime | None = None,
    ) -> Contract:
        """Negotiate a new contract using a ship stationed at a faction-affiliated waypoint."""
        current_time = self._now(now)

        ship_rec = await self._ship_repo.get_agent_ship_record(
            agent_symbol,
            ship_symbol,
            now=current_time,
        )
        if ship_rec is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {ship_symbol!r} not found for agent {agent_symbol!r}.",
                status_code=404,
            )

        ship_rec = await reconcile_ship_arrival(self._ship_repo, ship_rec, now=current_time)
        ship = ship_rec.ship
        if ship.nav.status == ShipNavStatus.IN_TRANSIT:
            raise AppError(
                ErrorCode.SHIP_IN_TRANSIT,
                f"Ship {ship_symbol!r} cannot negotiate a contract while in transit.",
                status_code=400,
            )

        waypoint = await self._universe_repo.get_waypoint_raw(ship.nav.waypointSymbol)
        if waypoint is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Waypoint {ship.nav.waypointSymbol!r} not found.",
                status_code=404,
            )
        if waypoint.faction is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Waypoint {waypoint.symbol!r} is not controlled by a faction.",
                status_code=400,
            )

        faction = await self._universe_repo.get_faction(waypoint.faction.symbol.value)
        if faction is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Faction {waypoint.faction.symbol.value!r} not found.",
                status_code=404,
            )

        # Lazily reclaim expired accepted unfulfilled contracts before checking limit or simulating
        await self._contract_repo.reclaim_all_expired_contracts_occ(
            agent_symbol,
            now=current_time,
        )

        existing_records, _ = await self._contract_repo.list_agent_contract_records(
            agent_symbol,
            page=1,
            limit=100,
        )
        for rec in existing_records:
            if _is_active_contract(rec, current_time):
                raise AppError(
                    ErrorCode.CONTRACT_LIMIT_REACHED,
                    f"Agent {agent_symbol.strip().upper()!r} already has an active or offered contract ({rec.contract.id!r}).",
                    status_code=400,
                    data={"contractId": rec.contract.id},
                )

        agent = await self._agent_repo.get_agent(agent_symbol)
        if agent is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {agent_symbol!r} not found.",
                status_code=404,
            )

        reputation = await self._contract_repo.get_faction_reputation(
            agent_symbol,
            faction.symbol,
        )
        system_waypoints = await self._universe_repo.list_system_waypoints_raw(
            ship.nav.systemSymbol,
        )

        draft = await self._contracts.negotiate_contract(
            agent=agent,
            faction=faction,
            faction_reputation=reputation,
            ship=ship,
            system_waypoints=system_waypoints,
            now=current_time,
        )

        contract = Contract(
            id=f"ctr-{uuid4().hex[:16]}",
            factionSymbol=faction.symbol.value,
            type=draft.type,
            terms=draft.terms,
            accepted=False,
            fulfilled=False,
            expiration=draft.deadline_to_accept,
            deadlineToAccept=draft.deadline_to_accept,
        )

        return await self._contract_repo.create_negotiated_contract_occ(
            agent_symbol=agent_symbol,
            contract=contract,
            ship_symbol=ship.symbol,
            now=current_time,
        )

    async def accept_contract(
        self,
        agent_symbol: str,
        contract_id: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Contract, Agent]:
        """Accept an offered contract and credit `terms.payment.onAccepted` to the agent."""
        current_time = self._now(now)
        return await self._contract_repo.execute_accept_occ(
            agent_symbol=agent_symbol,
            contract_id=contract_id,
            now=current_time,
        )

    async def deliver_contract(
        self,
        agent_symbol: str,
        contract_id: str,
        ship_symbol: str,
        trade_symbol: TradeSymbol | str,
        units: int,
        *,
        now: datetime | None = None,
    ) -> tuple[Contract, ShipCargo]:
        """Deliver cargo from `ship_symbol` to a contract destination, reconciling arrival first."""
        current_time = self._now(now)

        ship_rec = await self._ship_repo.get_agent_ship_record(
            agent_symbol,
            ship_symbol,
            now=current_time,
        )
        if ship_rec is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Ship {ship_symbol!r} not found for agent {agent_symbol!r}.",
                status_code=404,
            )
        await reconcile_ship_arrival(self._ship_repo, ship_rec, now=current_time)

        record = await self._contract_repo.get_agent_contract_record(agent_symbol, contract_id)
        if record is not None and _is_reclaimable_expired(record, current_time):
            await self._contract_repo.reclaim_expired_contract_occ(
                agent_symbol,
                contract_id,
                now=current_time,
            )

        return await self._contract_repo.execute_deliver_occ(
            agent_symbol=agent_symbol,
            contract_id=contract_id,
            ship_symbol=ship_symbol,
            trade_symbol=trade_symbol,
            units=units,
            now=current_time,
        )

    async def fulfill_contract(
        self,
        agent_symbol: str,
        contract_id: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Contract, Agent]:
        """Fulfill a completed contract, paying `onFulfilled` and updating faction reputation."""
        current_time = self._now(now)

        record = await self._contract_repo.get_agent_contract_record(agent_symbol, contract_id)
        if record is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"Contract {contract_id!r} not found.",
                status_code=404,
            )

        agent = await self._agent_repo.get_agent(agent_symbol)
        if agent is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {agent_symbol!r} not found.",
                status_code=404,
            )

        contract = record.contract
        if record.revoked:
            raise AppError(
                ErrorCode.CONTRACT_EXPIRED,
                f"Contract {contract_id!r} has expired and been revoked.",
                status_code=400,
            )
        if not contract.accepted:
            raise AppError(
                ErrorCode.CONTRACT_NOT_ACCEPTED,
                f"Contract {contract_id!r} must be accepted before fulfillment.",
                status_code=400,
            )
        if contract.fulfilled:
            raise AppError(
                ErrorCode.CONTRACT_ALREADY_FULFILLED,
                f"Contract {contract_id!r} has already been fulfilled.",
                status_code=400,
            )

        unfulfilled = [
            item
            for item in (contract.terms.deliver or [])
            if item.unitsFulfilled < item.unitsRequired
        ]
        if unfulfilled:
            if _ensure_utc(contract.terms.deadline) <= current_time:
                await self._contract_repo.reclaim_expired_contract_occ(
                    agent_symbol,
                    contract_id,
                    now=current_time,
                )
                raise AppError(
                    ErrorCode.CONTRACT_EXPIRED,
                    f"Contract {contract_id!r} has expired before delivery terms were met.",
                    status_code=400,
                )
            first_missing = unfulfilled[0]
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                (
                    f"Contract {contract_id!r} delivery terms are not yet fulfilled "
                    f"({first_missing.tradeSymbol}: {first_missing.unitsFulfilled}/{first_missing.unitsRequired})."
                ),
                status_code=400,
                data={
                    "tradeSymbol": first_missing.tradeSymbol,
                    "unitsFulfilled": first_missing.unitsFulfilled,
                    "unitsRequired": first_missing.unitsRequired,
                },
            )

        current_reputation = await self._contract_repo.get_faction_reputation(
            agent_symbol,
            contract.factionSymbol,
        )
        new_reputation = await self._contracts.evaluate_fulfillment_reputation(
            agent=agent,
            contract=contract,
            current_reputation=current_reputation,
            now=current_time,
        )

        return await self._contract_repo.execute_fulfill_occ(
            agent_symbol=agent_symbol,
            contract_id=contract_id,
            new_reputation=new_reputation,
            now=current_time,
        )
