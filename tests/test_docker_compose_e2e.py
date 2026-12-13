"""End-to-end test against a live Docker Compose SurrealDB instance (`ws://localhost:8000/rpc`).

Uses an isolated namespace/database (`forktraders_e2e` / `e2e`) so the default
`forktraders` / `main` data is never touched, and removes them in `finally`.
Skips gracefully when `localhost:8000` is unreachable (e.g. CI without Docker).
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from surrealdb import AsyncSurreal

from forktraders.cli.main import create_account
from forktraders.config import AppSettings
from forktraders.main import create_app

E2E_HOST = "localhost"
E2E_PORT = 8000
E2E_URL = f"ws://{E2E_HOST}:{E2E_PORT}/rpc"
E2E_NS = "forktraders_e2e"
E2E_DB = "e2e"


async def _is_surreal_reachable(host: str = E2E_HOST, port: int = E2E_PORT, timeout: float = 1.5) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        writer.close()
        await writer.wait_closed()
        return True
    except (OSError, TimeoutError):
        return False


async def _cleanup_e2e_namespace(settings: AppSettings) -> None:
    async with AsyncSurreal(settings.surreal_url) as db:
        await db.signin({"username": settings.surreal_user, "password": settings.surreal_pass})
        await db.use(settings.surreal_ns, settings.surreal_db)
        await db.query(f"REMOVE DATABASE IF EXISTS {settings.surreal_db};")
        await db.query(f"REMOVE NAMESPACE IF EXISTS {settings.surreal_ns};")


async def test_docker_compose_surrealdb_e2e() -> None:
    if not await _is_surreal_reachable():
        pytest.skip(f"Docker SurrealDB at {E2E_URL} is not reachable")

    settings = AppSettings(
        surreal_url=E2E_URL,
        surreal_user="root",
        surreal_pass="root",
        surreal_ns=E2E_NS,
        surreal_db=E2E_DB,
        jwt_secret="e2e-docker-compose-jwt-secret-key-32-bytes!!",
        survey_hmac_secret="e2e-docker-compose-survey-hmac-secret-32b!!",
        rate_limit_burst=200,
        rate_limit_per_second=100.0,
    )

    # Ensure a clean slate before starting, and always clean up afterwards.
    await _cleanup_e2e_namespace(settings)

    app = create_app(settings)
    try:
        async with app.fastapi_app.router.lifespan_context(app.fastapi_app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 1. Server status
                status_res = await client.get("/v2/")
                assert status_res.status_code == 200, status_res.text
                status_body = status_res.json()
                assert status_body["stats"]["systems"] >= 1
                assert status_body["stats"]["waypoints"] >= 1

                # 2. Create account + register agent
                _, account_token = await create_account(
                    app.state.db,
                    settings,
                    account_id="e2e-docker-acc",
                    email="e2e@forktraders.local",
                )
                reg_res = await client.post(
                    "/v2/register",
                    headers={"Authorization": f"Bearer {account_token}"},
                    json={"symbol": "E2EPILOT", "faction": "COSMIC"},
                )
                assert reg_res.status_code == 201, reg_res.text
                reg_data = reg_res.json()["data"]
                agent_token = reg_data["token"]
                auth_headers = {"Authorization": f"Bearer {agent_token}"}

                # 3. Fetch agent profile
                agent_res = await client.get("/v2/my/agent", headers=auth_headers)
                assert agent_res.status_code == 200, agent_res.text
                agent_data = agent_res.json()["data"]
                assert agent_data["symbol"] == "E2EPILOT"
                hq_waypoint = agent_data["headquarters"]
                hq_system = "-".join(hq_waypoint.split("-")[:2])

                # 4. List ships, orbit, and navigate to another waypoint in the HQ system
                ships_res = await client.get("/v2/my/ships", headers=auth_headers)
                assert ships_res.status_code == 200, ships_res.text
                ships = ships_res.json()["data"]
                assert len(ships) >= 1
                ship_symbol = ships[0]["symbol"]
                current_wp = ships[0]["nav"]["waypointSymbol"]

                orbit_res = await client.post(
                    f"/v2/my/ships/{ship_symbol}/orbit",
                    headers=auth_headers,
                )
                assert orbit_res.status_code == 200, orbit_res.text
                assert orbit_res.json()["data"]["nav"]["status"] == "IN_ORBIT"

                waypoints_res = await client.get(
                    f"/v2/systems/{hq_system}/waypoints?limit=20",
                    headers=auth_headers,
                )
                assert waypoints_res.status_code == 200, waypoints_res.text
                waypoints = waypoints_res.json()["data"]
                dest_wp = next(
                    (wp["symbol"] for wp in waypoints if wp["symbol"] != current_wp),
                    None,
                )
                assert dest_wp is not None, "Expected at least two waypoints in HQ system"

                nav_res = await client.post(
                    f"/v2/my/ships/{ship_symbol}/navigate",
                    headers=auth_headers,
                    json={"waypointSymbol": dest_wp},
                )
                assert nav_res.status_code == 200, nav_res.text
                nav_data = nav_res.json()["data"]["nav"]
                assert nav_data["route"]["destination"]["symbol"] == dest_wp

                # 5. List contracts
                contracts_res = await client.get("/v2/my/contracts", headers=auth_headers)
                assert contracts_res.status_code == 200, contracts_res.text
                contracts = contracts_res.json()["data"]
                assert len(contracts) >= 1

                # 6. Inspect a marketplace in the HQ system
                market_wp = next(
                    (
                        wp["symbol"]
                        for wp in waypoints
                        if any(t["symbol"] == "MARKETPLACE" for t in wp.get("traits", []))
                    ),
                    hq_waypoint,
                )
                market_res = await client.get(
                    f"/v2/systems/{hq_system}/waypoints/{market_wp}/market",
                    headers=auth_headers,
                )
                assert market_res.status_code == 200, market_res.text
                assert market_res.json()["data"]["symbol"] == market_wp
    finally:
        await _cleanup_e2e_namespace(settings)
