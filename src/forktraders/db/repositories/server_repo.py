"""Repository for server_state:active, supply_chain:active, and catalog_item."""

from __future__ import annotations

from typing import Any

from forktraders.db.repositories.base import BaseRepository, all_rows, count_value, first_row
from forktraders.schemas.enums import ShipType
from forktraders.schemas.world import ShipyardShip


class ServerRepository(BaseRepository):
    """Access global server reset state, leaderboards, stats, supply chain, and catalog."""

    async def get_server_state(self) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("server_state", "active")},
        )
        return first_row(res, 0)

    async def get_status_snapshot(self, leaderboard_limit: int = 15) -> dict[str, Any]:
        """Fetch server_state, entity counts, and leaderboards in a single SurrealQL roundtrip."""
        res = await self.query(
            """
            SELECT * FROM $server_id LIMIT 1;
            SELECT count() AS total FROM account GROUP ALL;
            SELECT count() AS total FROM agent GROUP ALL;
            SELECT count() AS total FROM ship GROUP ALL;
            SELECT count() AS total FROM system GROUP ALL;
            SELECT count() AS total FROM waypoint GROUP ALL;
            SELECT symbol, credits FROM agent ORDER BY credits DESC, symbol ASC LIMIT $limit;
            SELECT symbol, chart_count FROM agent ORDER BY chart_count DESC, symbol ASC LIMIT $limit;
            """,
            {
                "server_id": self.rid("server_state", "active"),
                "limit": leaderboard_limit,
            },
        )
        state = first_row(res, 0) or {}
        most_credits = [
            {"agentSymbol": str(r["symbol"]), "credits": int(r["credits"])}
            for r in all_rows(res, 6)
        ]
        most_charts = [
            {"agentSymbol": str(r["symbol"]), "chartCount": int(r.get("chart_count", 0))}
            for r in all_rows(res, 7)
        ]
        return {
            "state": state,
            "stats": {
                "accounts": count_value(res, 1),
                "agents": count_value(res, 2),
                "ships": count_value(res, 3),
                "systems": count_value(res, 4),
                "waypoints": count_value(res, 5),
            },
            "leaderboards": {
                "mostCredits": most_credits,
                "mostSubmittedCharts": most_charts,
            },
        }

    async def get_supply_chain(self) -> dict[str, list[str]]:
        res = await self.query(
            "SELECT export_to_import_map FROM $id LIMIT 1;",
            {"id": self.rid("supply_chain", "active")},
        )
        row = first_row(res, 0)
        if row is None:
            return {}
        raw_map = row.get("export_to_import_map")
        return dict(raw_map) if isinstance(raw_map, dict) else {}

    async def get_ship_templates(self) -> dict[ShipType, ShipyardShip]:
        res = await self.query(
            "SELECT ship_templates FROM $id LIMIT 1;",
            {"id": self.rid("server_state", "active")},
        )
        row = first_row(res, 0)
        if row is None:
            return {}
        raw_templates = row.get("ship_templates")
        if not isinstance(raw_templates, dict):
            return {}
        templates: dict[ShipType, ShipyardShip] = {}
        for key, val in raw_templates.items():
            templates[ShipType(key)] = ShipyardShip.model_validate(val)
        return templates

    async def get_catalog_item(self, symbol: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("catalog_item", symbol)},
        )
        return first_row(res, 0)
