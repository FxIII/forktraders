"""Repository for Agent, AgentEvent, initial onboarding persistence, and faction reputation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from forktraders.db.repositories.base import (
    BaseRepository,
    OCCConflictError,
    all_rows,
    count_value,
    extract_id,
    first_row,
)
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.schemas.agent import Agent, AgentEvent, Contract, PublicAgent
from forktraders.schemas.fleet import Ship


class AgentRepository(BaseRepository):
    """Data access and atomic transactions for agents, events, and faction reputation."""

    async def get_agent_row(self, agent_symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("agent", agent_symbol.upper())},
        )
        return first_row(res, 0)

    async def get_agent(self, agent_symbol: str) -> Agent | None:
        row = await self.get_agent_row(agent_symbol)
        return self._to_agent(row) if row is not None else None

    async def get_public_agent(self, agent_symbol: str) -> PublicAgent | None:
        row = await self.get_agent_row(agent_symbol)
        return self._to_public_agent(row) if row is not None else None

    async def list_public_agents(self, page: int, limit: int) -> tuple[list[PublicAgent], int]:
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM agent GROUP ALL;
            SELECT * FROM agent ORDER BY symbol ASC LIMIT $limit START $offset;
            """,
            {"limit": limit, "offset": offset},
        )
        total = count_value(res, 0)
        items = [self._to_public_agent(r) for r in all_rows(res, 1)]
        return items, total

    async def list_agent_events(self, agent_symbol: str, limit: int = 50) -> list[AgentEvent]:
        res = await self.query(
            """
            SELECT * FROM agent_event
            WHERE agent = $agent_id
            ORDER BY created_at DESC
            LIMIT $limit;
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "limit": limit,
            },
        )
        events: list[AgentEvent] = []
        for row in all_rows(res, 0):
            events.append(
                AgentEvent(
                    id=str(row.get("event_id") or extract_id(row["id"])),
                    type=str(row["type"]),
                    message=str(row["message"]),
                    data=row.get("data"),
                    createdAt=row["created_at"],
                )
            )
        return events

    async def list_my_factions(
        self, agent_symbol: str, page: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        offset = (page - 1) * limit
        res = await self.query(
            """
            SELECT count() AS total FROM faction_reputation WHERE in = $agent_id GROUP ALL;
            SELECT out.symbol AS symbol, reputation
            FROM faction_reputation
            WHERE in = $agent_id
            ORDER BY symbol ASC
            LIMIT $limit START $offset;
            """,
            {
                "agent_id": self.rid("agent", agent_symbol.upper()),
                "limit": limit,
                "offset": offset,
            },
        )
        total = count_value(res, 0)
        items = [
            {"symbol": str(r["symbol"]), "reputation": int(r.get("reputation", 0))}
            for r in all_rows(res, 1)
        ]
        return items, total

    async def create_registered_agent(
        self,
        *,
        account_id: str,
        agent: Agent,
        reset_id: str,
        ships: list[Ship],
        contract: Contract | None,
        initial_faction_reputation: int,
        visited_systems: list[str],
        now: datetime | None = None,
    ) -> None:
        """Atomically persist a newly registered agent, fleet, contract, and graph edges."""
        ts_iso = (now or datetime.now(UTC)).isoformat()
        ship_docs: list[dict[str, Any]] = []
        for ship in ships:
            dumped = ship.model_dump(mode="json")
            # Persist reactor cooldown as (totalSeconds, expiration) plus shipSymbol
            ship_docs.append(
                {
                    "symbol": ship.symbol,
                    "registration": dumped["registration"],
                    "nav": dumped["nav"],
                    "crew": dumped["crew"],
                    "frame": dumped["frame"],
                    "reactor": dumped["reactor"],
                    "engine": dumped["engine"],
                    "modules": dumped["modules"],
                    "mounts": dumped["mounts"],
                    "cargo": dumped["cargo"],
                    "fuel": dumped["fuel"],
                    "cooldown": {
                        "shipSymbol": ship.symbol,
                        "totalSeconds": ship.cooldown.totalSeconds,
                        "expiration": (
                            ship.cooldown.expiration.isoformat()
                            if ship.cooldown.expiration is not None
                            else None
                        ),
                    },
                    "version": 1,
                }
            )

        contract_doc: dict[str, Any] | None = None
        if contract is not None:
            c_dump = contract.model_dump(mode="json")
            contract_doc = {
                "contract_id": contract.id,
                "faction_symbol": contract.factionSymbol,
                "type": contract.type.value,
                "terms": c_dump["terms"],
                "accepted": contract.accepted,
                "fulfilled": contract.fulfilled,
                "expiration": c_dump["expiration"],
                "deadline_to_accept": c_dump["deadlineToAccept"],
                "version": 1,
            }

        surql = """
        BEGIN TRANSACTION;

        LET $existing = SELECT id FROM $agent_id LIMIT 1;
        IF array::len($existing) > 0 {
            THROW "CONFLICT:AGENT_SYMBOL_CONFLICT";
        };

        CREATE $agent_id CONTENT {
            account: $account_ref,
            account_id: $account_id,
            symbol: $symbol,
            headquarters: $headquarters,
            credits: $credits,
            starting_faction: $starting_faction,
            ship_count: $ship_count,
            chart_count: 0,
            token_version: 1,
            reset_id: $reset_id,
            created_at: $created_at,
            version: 1
        };

        FOR $s IN $ships {
            LET $sid = type::record('ship', $s.symbol);
            CREATE $sid CONTENT {
                symbol: $s.symbol,
                agent: $agent_id,
                registration: $s.registration,
                nav: $s.nav,
                crew: $s.crew,
                frame: $s.frame,
                reactor: $s.reactor,
                engine: $s.engine,
                modules: $s.modules,
                mounts: $s.mounts,
                cargo: $s.cargo,
                fuel: $s.fuel,
                cooldown: $s.cooldown,
                version: 1
            };
        };

        IF $has_contract {
            CREATE $contract_id CONTENT {
                agent: $agent_id,
                contract_id: $contract.contract_id,
                faction_symbol: $contract.faction_symbol,
                type: $contract.type,
                terms: $contract.terms,
                accepted: $contract.accepted,
                fulfilled: $contract.fulfilled,
                expiration: $contract.expiration,
                deadline_to_accept: $contract.deadline_to_accept,
                version: 1
            };
        };

        RELATE $agent_id->faction_reputation->$faction_ref SET
            reputation = $reputation,
            updated_at = $created_at;

        FOR $sys_sym IN $visited_systems {
            LET $sys_ref = type::record('system', $sys_sym);
            RELATE $agent_id->visited_system->$sys_ref SET
                first_visited_at = $created_at;
        };

        COMMIT TRANSACTION;
        """

        try:
            await self.execute_tx(
                surql,
                {
                    "agent_id": self.rid("agent", agent.symbol),
                    "account_ref": self.rid("account", account_id),
                    "account_id": account_id,
                    "symbol": agent.symbol,
                    "headquarters": agent.headquarters,
                    "credits": agent.credits,
                    "starting_faction": agent.startingFaction,
                    "ship_count": agent.shipCount,
                    "reset_id": reset_id,
                    "created_at": ts_iso,
                    "ships": ship_docs,
                    "has_contract": contract_doc is not None,
                    "contract_id": self.rid("contract", contract.id) if contract else None,
                    "contract": contract_doc,
                    "faction_ref": self.rid("faction", agent.startingFaction),
                    "reputation": initial_faction_reputation,
                    "visited_systems": sorted(set(visited_systems)),
                },
            )
        except OCCConflictError as exc:
            if (
                "AGENT_SYMBOL_CONFLICT" in exc.reason
                or await self.get_agent_row(agent.symbol) is not None
            ):
                raise AppError(
                    ErrorCode.AGENT_SYMBOL_CONFLICT,
                    f"Agent symbol {agent.symbol!r} is already claimed.",
                    status_code=409,
                ) from exc
            raise AppError(
                ErrorCode.CONCURRENCY_CONFLICT,
                "Concurrent registration conflict; please retry.",
                status_code=409,
            ) from exc

    async def revoke_tokens(self, agent_symbol: str) -> int:
        normalized = agent_symbol.strip().upper()
        res = await self.query(
            "UPDATE $id SET token_version += 1, version += 1 RETURN AFTER;",
            {"id": self.rid("agent", normalized)},
        )
        row = first_row(res, 0)
        if row is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {normalized!r} not found",
                status_code=404,
            )
        return int(row["token_version"])

    @staticmethod
    def _to_agent(row: dict[str, Any]) -> Agent:
        account_id = row.get("account_id") or extract_id(row["account"])
        return Agent(
            accountId=str(account_id),
            symbol=str(row["symbol"]),
            headquarters=str(row["headquarters"]),
            credits=int(row["credits"]),
            startingFaction=str(row["starting_faction"]),
            shipCount=int(row["ship_count"]),
        )

    @staticmethod
    def _to_public_agent(row: dict[str, Any]) -> PublicAgent:
        return PublicAgent(
            symbol=str(row["symbol"]),
            headquarters=str(row["headquarters"]),
            credits=int(row["credits"]),
            startingFaction=str(row["starting_faction"]),
            shipCount=int(row["ship_count"]),
        )
