"""M1 integration tests: Repositories, Services, FastAPI `/v2` Routes, Fog-of-War, Auth & Reset."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
import pytest
from surrealdb import AsyncSurreal

from forktraders.cli.main import create_account, reset_universe, revoke_agent_token
from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal, record_id
from forktraders.db.repositories import (
    AccountRepository,
    AgentRepository,
    OCCConflictError,
    UniverseRepository,
    run_occ_transaction,
)
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.main import create_app
from forktraders.schemas.enums import WaypointTraitSymbol
from forktraders.services.status_service import perform_universe_reset
from forktraders.sim.default.profile import create_default_registry
from forktraders.sim.registry import SimulationContext


@pytest.fixture
def m1_settings() -> AppSettings:
    return AppSettings(
        surreal_url="mem://",
        surreal_ns="test_m1",
        surreal_db="universe",
        jwt_secret="m1-test-jwt-secret-key-32-bytes-minimum!!",
        rate_limit_burst=100,
        rate_limit_per_second=50.0,
    )


@pytest.fixture
async def bootstrapped_db(m1_settings: AppSettings) -> AsyncIterator[AsyncSurreal]:
    async with open_surreal(m1_settings) as db:
        await apply_schema(db)
        registry = create_default_registry()
        bundle = registry.build(m1_settings, SimulationContext(db=db))
        await perform_universe_reset(
            db,
            bundle.universe,
            reset_id="reset-m1-initial",
            now=datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC),
        )
        yield db


def test_global_status_and_error_codes_without_data_envelope(
    m1_settings: AppSettings,
    bootstrapped_db: AsyncSurreal,
) -> None:
    app = create_app(m1_settings, db=bootstrapped_db)
    with TestClient(app) as client:
        res = client.get("/v2/")
        assert res.status_code == 200
        body = res.json()
        # Must NOT wrap in {"data": ...}
        assert "data" not in body
        for required_key in (
            "status",
            "version",
            "resetDate",
            "description",
            "stats",
            "health",
            "leaderboards",
            "serverResets",
            "announcements",
            "links",
        ):
            assert required_key in body
        assert body["resetDate"] == "2026-12-03"
        assert body["stats"]["systems"] >= 7
        assert body["stats"]["waypoints"] > 0
        assert "X-RateLimit-Limit" in res.headers

        err_res = client.get("/v2/error-codes")
        assert err_res.status_code == 200
        err_body = err_res.json()
        assert "data" not in err_body
        codes = {entry["name"]: entry["code"] for entry in err_body["errorCodes"]}
        assert codes["WAYPOINT_NO_ACCESS"] == int(ErrorCode.WAYPOINT_NO_ACCESS)
        assert codes["TOKEN_RESET_MISMATCH"] == int(ErrorCode.TOKEN_RESET_MISMATCH)

        # Fail-fast 401 when invalid Bearer token is supplied on optional-auth routes
        bad_status = client.get("/v2/", headers={"Authorization": "Bearer malformed.jwt.token"})
        assert bad_status.status_code == 401
        assert "error" in bad_status.json()

        bad_err_codes = client.get(
            "/v2/error-codes", headers={"Authorization": "Bearer malformed.jwt.token"}
        )
        assert bad_err_codes.status_code == 401


async def test_register_onboarding_agents_accounts_factions_and_leaderboards(
    m1_settings: AppSettings,
    bootstrapped_db: AsyncSurreal,
) -> None:
    account_id, account_token = await create_account(
        bootstrapped_db,
        m1_settings,
        account_id="acc-alpha",
        email="pilot@forktraders.io",
    )
    app = create_app(m1_settings, db=bootstrapped_db)

    with TestClient(app) as client:
        # Anonymous register -> 401
        assert client.post("/v2/register", json={"symbol": "BADGER", "faction": "COSMIC"}).status_code == 401

        # Non-recruiting faction -> 400
        non_recruiting = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "BADGER", "faction": "ANCIENTS"},
        )
        assert non_recruiting.status_code == 400

        # Invalid symbol -> 422
        bad_sym = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "x!", "faction": "COSMIC"},
        )
        assert bad_sym.status_code == 422
        assert "error" in bad_sym.json()

        # Valid registration (lowercase normalized to uppercase) -> 201 Created
        reg = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "badger", "faction": "COSMIC"},
        )
        assert reg.status_code == 201
        reg_data = reg.json()["data"]
        agent_token = reg_data["token"]
        assert reg_data["agent"]["symbol"] == "BADGER"
        assert reg_data["agent"]["accountId"] == account_id
        assert reg_data["agent"]["credits"] == 175_000
        assert reg_data["agent"]["shipCount"] == 2
        assert reg_data["faction"]["symbol"] == "COSMIC"
        assert len(reg_data["ships"]) == 2
        assert reg_data["ships"][0]["symbol"] == "BADGER-1"
        assert reg_data["ships"][1]["symbol"] == "BADGER-2"
        assert reg_data["contract"]["factionSymbol"] == "COSMIC"

        # Duplicate symbol -> 409 AGENT_SYMBOL_CONFLICT
        dup = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "BADGER", "faction": "COSMIC"},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == int(ErrorCode.AGENT_SYMBOL_CONFLICT)

        # AgentToken rejected on /v2/register (requires AccountToken)
        wrong_tok = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {agent_token}"},
            json={"symbol": "FALCON", "faction": "VOID"},
        )
        assert wrong_tok.status_code == 401

        # GET /v2/my/account works with AgentToken and AccountToken
        acc_res = client.get(
            "/v2/my/account",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert acc_res.status_code == 200
        assert acc_res.json()["data"]["account"]["id"] == account_id
        assert acc_res.json()["data"]["account"]["email"] == "pilot@forktraders.io"

        # GET /v2/my/agent & /v2/my/agent/events
        me_res = client.get(
            "/v2/my/agent",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert me_res.status_code == 200
        assert me_res.json()["data"]["symbol"] == "BADGER"
        assert me_res.json()["data"]["accountId"] == account_id

        ev_res = client.get(
            "/v2/my/agent/events",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert ev_res.status_code == 200
        assert ev_res.json() == {"data": []}

        # Public agents list & detail omit accountId
        pub_list = client.get("/v2/agents?page=1&limit=10")
        assert pub_list.status_code == 200
        pub_body = pub_list.json()
        assert pub_body["meta"] == {"total": 1, "page": 1, "limit": 10}
        assert pub_body["data"][0]["symbol"] == "BADGER"
        assert "accountId" not in pub_body["data"][0]

        pub_one = client.get("/v2/agents/badger")
        assert pub_one.status_code == 200
        assert pub_one.json()["data"]["symbol"] == "BADGER"

        # Factions: /factions & /factions/{symbol} public + fail-fast 401; /my/factions requires AgentToken
        factions_res = client.get("/v2/factions?page=1&limit=5")
        assert factions_res.status_code == 200
        assert factions_res.json()["meta"]["total"] == 19
        assert len(factions_res.json()["data"]) == 5

        cosmic_res = client.get("/v2/factions/COSMIC")
        assert cosmic_res.status_code == 200
        assert cosmic_res.json()["data"]["symbol"] == "COSMIC"

        assert (
            client.get(
                "/v2/factions/COSMIC",
                headers={"Authorization": "Bearer invalid-token"},
            ).status_code
            == 401
        )

        # /my/factions: 401 when anonymous or AccountToken, 200 with AgentToken
        assert client.get("/v2/my/factions").status_code == 401
        assert (
            client.get(
                "/v2/my/factions",
                headers={"Authorization": f"Bearer {account_token}"},
            ).status_code
            == 401
        )
        my_factions = client.get(
            "/v2/my/factions",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert my_factions.status_code == 200
        assert my_factions.json()["meta"]["total"] == 1
        assert my_factions.json()["data"] == [{"symbol": "COSMIC", "reputation": 0}]

        # Status leaderboards & stats reflect the registered agent
        status_body = client.get("/v2/").json()
        assert status_body["stats"]["accounts"] == 1
        assert status_body["stats"]["agents"] == 1
        assert status_body["stats"]["ships"] == 2
        assert status_body["leaderboards"]["mostCredits"][0] == {
            "agentSymbol": "BADGER",
            "credits": 175_000,
        }


async def test_systems_waypoints_fog_of_war_visited_graph_and_lazy_arrival(
    m1_settings: AppSettings,
    bootstrapped_db: AsyncSurreal,
) -> None:
    _, account_token = await create_account(bootstrapped_db, m1_settings, account_id="acc-fow")
    app = create_app(m1_settings, db=bootstrapped_db)
    uni_repo = UniverseRepository(bootstrapped_db)

    with TestClient(app) as client:
        reg = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "SCOUT", "faction": "COSMIC"},
        )
        assert reg.status_code == 201
        agent_token = reg.json()["data"]["token"]

        # Pagination validation: limit > 20 -> 422
        assert client.get("/v2/systems?limit=25").status_code == 422

        sys_list = client.get("/v2/systems?page=1&limit=20").json()
        assert sys_list["meta"]["total"] == 7

        # Charted system X1-S01 is publicly accessible
        s01 = client.get("/v2/systems/X1-S01")
        assert s01.status_code == 200
        assert s01.json()["data"]["symbol"] == "X1-S01"

        # Uncharted waypoint X1-S01-D1 has real traits in DB, but API masks them with UNCHARTED
        raw_d1 = await uni_repo.get_waypoint_raw("X1-S01-D1")
        assert raw_d1 is not None and raw_d1.chart is None
        assert all(t.symbol != WaypointTraitSymbol.UNCHARTED for t in raw_d1.traits)

        api_d1 = client.get("/v2/systems/X1-S01/waypoints/X1-S01-D1")
        assert api_d1.status_code == 200
        d1_traits = [t["symbol"] for t in api_d1.json()["data"]["traits"]]
        assert d1_traits == ["UNCHARTED"]

        # Filtering by hidden real trait must NOT leak uncharted waypoint X1-S01-D1
        hidden_trait = raw_d1.traits[0].symbol.value
        filtered_real = client.get(
            f"/v2/systems/X1-S01/waypoints?traits={hidden_trait}&limit=20"
        ).json()["data"]
        assert all(wp["symbol"] != "X1-S01-D1" for wp in filtered_real)

        # Filtering by ?traits=UNCHARTED returns X1-S01-D1
        filtered_uncharted = client.get(
            "/v2/systems/X1-S01/waypoints?traits=UNCHARTED&limit=20"
        ).json()["data"]
        assert [wp["symbol"] for wp in filtered_uncharted] == ["X1-S01-D1"]

        # Jump gate & construction endpoints
        jg = client.get("/v2/systems/X1-S01/waypoints/X1-S01-J1/jump-gate")
        assert jg.status_code == 200
        assert len(jg.json()["data"]["connections"]) >= 1

        # Find the starter jump gate under construction (last starter system X1-S06-J1)
        cons = client.get("/v2/systems/X1-S06/waypoints/X1-S06-J1/construction")
        assert cons.status_code == 200
        assert cons.json()["data"]["symbol"] == "X1-S06-J1"
        assert cons.json()["data"]["isComplete"] is False

        # Uncharted frontier system X1-U01: blocked anonymously and for unvisited agent
        anon_u01 = client.get("/v2/systems/X1-U01")
        assert anon_u01.status_code == 400
        assert anon_u01.json()["error"]["code"] == int(ErrorCode.WAYPOINT_NO_ACCESS)

        unvisited_u01 = client.get(
            "/v2/systems/X1-U01",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert unvisited_u01.status_code == 400

        # Simulate lazy ship arrival (IN_TRANSIT with arrival in the past) -> grants visibility!
        past_iso = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
        await bootstrapped_db.query(
            """
            UPDATE $ship_id SET
                nav.status = 'IN_TRANSIT',
                nav.route.destination.systemSymbol = 'X1-U01',
                nav.route.destination.symbol = 'X1-U01-A1',
                nav.route.arrival = $past_iso;
            """,
            {"ship_id": record_id("ship", "SCOUT-2"), "past_iso": past_iso},
        )
        lazy_u01 = client.get(
            "/v2/systems/X1-U01",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert lazy_u01.status_code == 200
        assert lazy_u01.json()["data"]["symbol"] == "X1-U01"

        # Recording `visited_system` graph edge also grants visibility even after ship leaves
        await bootstrapped_db.query(
            "UPDATE $ship_id SET nav.status = 'DOCKED', nav.systemSymbol = 'X1-S01';",
            {"ship_id": record_id("ship", "SCOUT-2")},
        )
        assert (
            client.get(
                "/v2/systems/X1-U01",
                headers={"Authorization": f"Bearer {agent_token}"},
            ).status_code
            == 400
        )
        await uni_repo.record_visited_system("SCOUT", "X1-U01")
        visited_u01 = client.get(
            "/v2/systems/X1-U01",
            headers={"Authorization": f"Bearer {agent_token}"},
        )
        assert visited_u01.status_code == 200


async def test_token_revocation_universe_reset_rate_limit_and_occ(
    m1_settings: AppSettings,
    bootstrapped_db: AsyncSurreal,
) -> None:
    account_id, account_token = await create_account(
        bootstrapped_db, m1_settings, account_id="acc-reset", email=None
    )
    app = create_app(m1_settings, db=bootstrapped_db)

    with TestClient(app) as client:
        reg1 = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "PHOENIX", "faction": "COSMIC"},
        )
        assert reg1.status_code == 201
        token_v1 = reg1.json()["data"]["token"]

        # Nullable email preserved as `email: null` on /v2/my/account
        my_acc = client.get(
            "/v2/my/account",
            headers={"Authorization": f"Bearer {token_v1}"},
        ).json()["data"]["account"]
        assert my_acc["id"] == account_id
        assert "email" in my_acc and my_acc["email"] is None

        # Revoke agent token -> immediate 401 TOKEN_VERSION_REVOKED
        new_ver = await revoke_agent_token(bootstrapped_db, agent_symbol="PHOENIX")
        assert new_ver == 2
        revoked_res = client.get(
            "/v2/my/agent",
            headers={"Authorization": f"Bearer {token_v1}"},
        )
        assert revoked_res.status_code == 401
        assert revoked_res.json()["error"]["code"] == int(ErrorCode.TOKEN_VERSION_REVOKED)

        # Reset universe via CLI helper -> wipes agents/ships, keeps account, invalidates old reset token
        new_reset_id, new_reset_date = await reset_universe(
            bootstrapped_db,
            m1_settings,
            reset_id="reset-m1-second",
            now=datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC),
        )
        assert new_reset_id == "reset-m1-second"
        assert new_reset_date == "2026-12-20"

        mismatch_res = client.get(
            "/v2/my/agent",
            headers={"Authorization": f"Bearer {token_v1}"},
        )
        assert mismatch_res.status_code == 401
        assert mismatch_res.json()["error"]["code"] == int(ErrorCode.TOKEN_RESET_MISMATCH)

        # Account survived the reset and can claim PHOENIX again in the new reset!
        assert await AccountRepository(bootstrapped_db).get_account(account_id) is not None
        assert await AgentRepository(bootstrapped_db).get_agent("PHOENIX") is None

        reg2 = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "PHOENIX", "faction": "VOID"},
        )
        assert reg2.status_code == 201
        assert reg2.json()["data"]["agent"]["startingFaction"] == "VOID"

    # Rate limit enforcement (burst=2) -> 429 + Retry-After
    strict_settings = m1_settings.model_copy(
        update={"rate_limit_burst": 2, "rate_limit_per_second": 0.05}
    )
    strict_app = create_app(strict_settings, db=bootstrapped_db)
    with TestClient(strict_app) as strict_client:
        assert strict_client.get("/v2/error-codes").status_code == 200
        assert strict_client.get("/v2/error-codes").status_code == 200
        throttled = strict_client.get("/v2/error-codes")
        assert throttled.status_code == 429
        assert "Retry-After" in throttled.headers
        assert throttled.json()["error"]["code"] == int(ErrorCode.RATE_LIMIT_EXCEEDED)

    # OCC retry helper succeeds on transient conflict and raises 409 when exhausted
    attempts = 0

    async def flaky_op() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OCCConflictError("AGENT")
        return "committed"

    assert await run_occ_transaction(flaky_op, max_retries=3, base_delay=0.001) == "committed"

    async def always_conflict() -> None:
        raise OCCConflictError("MARKET")

    with pytest.raises(AppError) as exc_info:
        await run_occ_transaction(always_conflict, max_retries=1, base_delay=0.001)
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == ErrorCode.CONCURRENCY_CONFLICT


def test_lifespan_auto_bootstrap_on_fresh_mem_db(m1_settings: AppSettings) -> None:
    fresh_app = create_app(m1_settings)
    with TestClient(fresh_app) as client:
        res = client.get("/v2/")
        assert res.status_code == 200
        assert res.json()["stats"]["systems"] == 7


async def test_custom_sim_bundle_injection_and_concurrent_registration(
    m1_settings: AppSettings,
    bootstrapped_db: AsyncSurreal,
) -> None:
    import asyncio
    from collections.abc import Mapping, Sequence
    from dataclasses import replace
    import httpx

    from forktraders.domain.simulation import OnboardingPlan, StartingShipSpec
    from forktraders.schemas.enums import ShipRole, ShipType
    from forktraders.schemas.world import Faction, ShipyardShip, Waypoint

    class _RichOnboarding:
        async def plan_agent_onboarding(
            self,
            agent_symbol: str,
            faction: Faction,
            faction_waypoints: Sequence[Waypoint],
            ship_templates: Mapping[ShipType, ShipyardShip],
            now: datetime,
        ) -> OnboardingPlan:
            hq = faction.headquarters or faction_waypoints[0].symbol
            return OnboardingPlan(
                starting_credits=999_999,
                headquarters_waypoint_symbol=hq,
                starting_ships=(
                    StartingShipSpec(
                        ship_type=ShipType.SHIP_PROBE,
                        role=ShipRole.SATELLITE,
                        template=ship_templates[ShipType.SHIP_PROBE],
                    ),
                ),
                initial_contract=None,
                initial_faction_reputation=42,
            )

    default_bundle = create_default_registry().build(
        m1_settings, SimulationContext(db=bootstrapped_db)
    )
    custom_bundle = replace(default_bundle, onboarding=_RichOnboarding())

    _, acc_tok_1 = await create_account(bootstrapped_db, m1_settings, account_id="acc-c1")
    _, acc_tok_2 = await create_account(bootstrapped_db, m1_settings, account_id="acc-c2")

    app = create_app(m1_settings, sim_bundle=custom_bundle, db=bootstrapped_db)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        r1, r2 = await asyncio.gather(
            ac.post(
                "/v2/register",
                headers={"Authorization": f"Bearer {acc_tok_1}"},
                json={"symbol": "RACER", "faction": "COSMIC"},
            ),
            ac.post(
                "/v2/register",
                headers={"Authorization": f"Bearer {acc_tok_2}"},
                json={"symbol": "racer", "faction": "COSMIC"},
            ),
        )
        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [201, 409]
        winner = r1 if r1.status_code == 201 else r2
        win_data = winner.json()["data"]
        assert win_data["agent"]["credits"] == 999_999
        assert win_data["agent"]["shipCount"] == 1

        my_fac = await ac.get(
            "/v2/my/factions",
            headers={"Authorization": f"Bearer {win_data['token']}"},
        )
        assert my_fac.status_code == 200
        assert my_fac.json()["data"] == [{"symbol": "COSMIC", "reputation": 42}]


def test_layer_dependency_boundaries() -> None:
    import ast
    from pathlib import Path

    src_root = Path(__file__).resolve().parents[1] / "src" / "forktraders"
    rules: list[tuple[str, tuple[str, ...]]] = [
        ("db", ("fastapi", "forktraders.api", "forktraders.services", "forktraders.sim")),
        ("services", ("fastapi", "forktraders.api", "forktraders.sim")),
        ("api", ("surrealdb", "forktraders.db", "forktraders.sim")),
    ]
    for subdir, forbidden_prefixes in rules:
        for py_file in (src_root / subdir).rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                imported: list[str] = []
                if isinstance(node, ast.Import):
                    imported = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported = [node.module]
                for mod in imported:
                    for bad in forbidden_prefixes:
                        assert not (mod == bad or mod.startswith(f"{bad}.")), (
                            f"Forbidden import {mod!r} in {py_file.relative_to(src_root)}"
                        )


async def test_openapi_non_nullable_omission_and_z_suffix_lazy_arrival(
    m1_settings: AppSettings,
    bootstrapped_db: AsyncSurreal,
) -> None:
    from typing import Any

    def collect_null_paths(obj: Any, prefix: str = "") -> list[str]:
        found: list[str] = []
        if obj is None:
            found.append(prefix)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                child = f"{prefix}.{k}" if prefix else k
                found.extend(collect_null_paths(v, child))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                found.extend(collect_null_paths(v, f"{prefix}[{i}]"))
        return found

    _, account_token = await create_account(
        bootstrapped_db, m1_settings, account_id="acc-nullcheck", email=None
    )
    app = create_app(m1_settings, db=bootstrapped_db)

    with TestClient(app) as client:
        reg = client.post(
            "/v2/register",
            headers={"Authorization": f"Bearer {account_token}"},
            json={"symbol": "NULLCHK", "faction": "COSMIC"},
        )
        assert reg.status_code == 201
        assert collect_null_paths(reg.json()) == []
        agent_token = reg.json()["data"]["token"]
        auth_hdr = {"Authorization": f"Bearer {agent_token}"}

        # Create an AgentEvent with data=None to verify `data` is omitted when None
        await bootstrapped_db.query(
            """
            CREATE agent_event CONTENT {
                agent: $agent_id,
                type: 'ONBOARDED',
                message: 'Welcome aboard',
                data: NONE,
                created_at: $ts
            };
            """,
            {
                "agent_id": record_id("agent", "NULLCHK"),
                "ts": "2026-12-03T12:00:00Z",
            },
        )

        # GET /v2/my/account must preserve `email: null` and omit `token`
        acc_json = client.get("/v2/my/account", headers=auth_hdr).json()
        assert collect_null_paths(acc_json) == ["data.account.email"]
        assert "token" not in acc_json["data"]["account"]

        # Every other M1 endpoint must omit None fields (`collect_null_paths == []`)
        for path, hdrs in [
            ("/v2/", None),
            ("/v2/error-codes", None),
            ("/v2/my/agent", auth_hdr),
            ("/v2/my/agent/events", auth_hdr),
            ("/v2/agents?limit=20", None),
            ("/v2/agents/NULLCHK", None),
            ("/v2/factions?limit=20", None),
            ("/v2/factions/ANCIENTS", None),
            ("/v2/my/factions", auth_hdr),
            ("/v2/systems?limit=20", None),
            ("/v2/systems/X1-S01", None),
            ("/v2/systems/X1-S01/waypoints?limit=20", None),
            ("/v2/systems/X1-S01/waypoints/X1-S01-D1", None),
            ("/v2/systems/X1-U01/waypoints?limit=20", None),
        ]:
            resp = client.get(path, headers=hdrs)
            assert resp.status_code == 200, f"Unexpected {resp.status_code} on {path}"
            assert collect_null_paths(resp.json()) == [], (
                f"Unexpected null fields on {path}: {collect_null_paths(resp.json())}"
            )

    # Regression for ISO-8601 'Z' vs '+00:00' / fractional seconds in lazy arrival check
    uni_repo = UniverseRepository(bootstrapped_db)
    await bootstrapped_db.query(
        """
        UPDATE $ship_id SET
            nav.status = 'IN_TRANSIT',
            nav.systemSymbol = 'X1-S01',
            nav.route.destination.systemSymbol = 'X1-U01',
            nav.route.destination.symbol = 'X1-U01-A1',
            nav.route.arrival = '2026-12-03T12:05:00Z';
        """,
        {"ship_id": record_id("ship", "NULLCHK-2")},
    )
    t_before = datetime(2026, 12, 3, 12, 4, 59, 500_000, tzinfo=UTC)
    t_exact = datetime(2026, 12, 3, 12, 5, 0, 0, tzinfo=UTC)
    t_half_sec_after = datetime(2026, 12, 3, 12, 5, 0, 500_000, tzinfo=UTC)

    assert await uni_repo.has_agent_visited_or_arrived_in_system("NULLCHK", "X1-U01", now=t_before) is False
    assert await uni_repo.has_agent_visited_or_arrived_in_system("NULLCHK", "X1-U01", now=t_exact) is True
    assert await uni_repo.has_agent_visited_or_arrived_in_system("NULLCHK", "X1-U01", now=t_half_sec_after) is True


