"""M1 tests for AuthService, RateLimiter, FastAPI dependencies, exception handlers, and CLI."""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
import jwt
from pydantic import BaseModel
import pytest
from surrealdb import AsyncSurreal

from forktraders.api.dependencies import (
    optional_agent_token,
    rate_limit,
    require_account_token,
    require_agent_or_account_token,
    require_agent_token,
)
from forktraders.api.exception_handlers import register_exception_handlers
from forktraders.cli.main import (
    create_account,
    issue_account_token,
    main as cli_main,
    reset_universe,
    revoke_agent_token,
)
from forktraders.config import AppSettings
from forktraders.db.client import record_id
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.domain.simulation import GeneratedUniverse
from forktraders.schemas import Faction, FactionSymbol, System, SystemType, TradeSymbol
from forktraders.services.auth_service import AccountClaims, AgentClaims, AuthService
from forktraders.services.rate_limiter import RateLimiter
from forktraders.sim.registry import SimulationBundle


async def _seed_server_account_and_agent(
    db: AsyncSurreal,
    *,
    account_id: str = "acc-1",
    agent_symbol: str = "TESTAGENT",
    reset_id: str = "reset-1",
    reset_date: str = "2026-12-03",
    token_version: int = 1,
) -> None:
    await db.query(
        """
        UPSERT $server_id CONTENT {
            reset_id: $reset_id,
            reset_date: $reset_date,
            next_reset_date: '2026-12-10T00:00:00+00:00',
            updated_at: '2026-12-03T00:00:00+00:00'
        };
        CREATE $account_id CONTENT {
            account_id: $account_key,
            email: 'pilot@example.com',
            created_at: '2026-12-03T00:00:00+00:00'
        };
        CREATE $agent_id CONTENT {
            symbol: $agent_symbol,
            account: $account_id,
            token_version: $token_version,
            credits: 150000
        };
        """,
        {
            "server_id": record_id("server_state", "active"),
            "reset_id": reset_id,
            "reset_date": reset_date,
            "account_id": record_id("account", account_id),
            "account_key": account_id,
            "agent_id": record_id("agent", agent_symbol),
            "agent_symbol": agent_symbol,
            "token_version": token_version,
        },
    )


async def test_auth_service_account_and_agent_tokens(
    surreal_db: AsyncSurreal, test_settings: AppSettings
) -> None:
    await _seed_server_account_and_agent(surreal_db)
    auth = AuthService(test_settings, surreal_db)

    acc_tok = auth.issue_account_token("acc-1")
    acc_claims = await auth.verify_account_token(acc_tok)
    assert acc_claims.account_id == "acc-1"

    agent_tok = auth.issue_agent_token(
        "testagent", "acc-1", reset_id="reset-1", reset_date="2026-12-03", token_version=1
    )
    agent_claims = await auth.verify_agent_token(agent_tok)
    assert agent_claims.agent_symbol == "TESTAGENT"
    assert agent_claims.token_version == 1

    # verify_agent_or_account_token accepts both
    assert isinstance(await auth.verify_agent_or_account_token(acc_tok), AccountClaims)
    assert isinstance(await auth.verify_agent_or_account_token(agent_tok), AgentClaims)

    # Wrong token_type rejected
    with pytest.raises(AppError) as exc_wrong:
        await auth.verify_agent_token(acc_tok)
    assert exc_wrong.value.code == ErrorCode.TOKEN_INVALID_SUBJECT
    assert exc_wrong.value.status_code == 401

    with pytest.raises(AppError) as exc_wrong_acc:
        await auth.verify_account_token(agent_tok)
    assert exc_wrong_acc.value.code == ErrorCode.TOKEN_INVALID_SUBJECT

    # Missing account rejected
    missing_acc_tok = auth.issue_account_token("acc-missing")
    with pytest.raises(AppError) as exc_no_acc:
        await auth.verify_account_token(missing_acc_tok)
    assert exc_no_acc.value.code == ErrorCode.ACCOUNT_NOT_FOUND
    assert exc_no_acc.value.status_code == 401


async def test_auth_service_reset_and_revocation_and_expiry(
    surreal_db: AsyncSurreal, test_settings: AppSettings
) -> None:
    await _seed_server_account_and_agent(surreal_db)
    auth = AuthService(test_settings, surreal_db)

    # Expired token
    expired_tok = auth.issue_account_token("acc-1", expires_in_seconds=-10)
    with pytest.raises(AppError) as exc_exp:
        await auth.verify_account_token(expired_tok)
    assert exc_exp.value.code == ErrorCode.TOKEN_EXPIRED
    assert exc_exp.value.status_code == 401

    # Missing sub / jti
    no_sub = jwt.encode(
        {"token_type": "account", "jti": "123", "iat": 1},
        test_settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(AppError) as exc_sub:
        await auth.verify_account_token(no_sub)
    assert exc_sub.value.code == ErrorCode.TOKEN_MISSING_SUBJECT

    no_jti = jwt.encode(
        {"sub": "acc-1", "token_type": "account", "iat": 1},
        test_settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(AppError) as exc_jti:
        await auth.verify_account_token(no_jti)
    assert exc_jti.value.code == ErrorCode.TOKEN_MISSING_IDENTIFIER

    # Reset mismatch
    old_reset_tok = auth.issue_agent_token(
        "TESTAGENT", "acc-1", reset_id="reset-old", reset_date="2026-12-03", token_version=1
    )
    with pytest.raises(AppError) as exc_reset:
        await auth.verify_agent_token(old_reset_tok)
    assert exc_reset.value.code == ErrorCode.TOKEN_RESET_MISMATCH

    # Revocation via token_version increment
    valid_tok = auth.issue_agent_token(
        "TESTAGENT", "acc-1", reset_id="reset-1", reset_date="2026-12-03", token_version=1
    )
    new_ver = await revoke_agent_token(surreal_db, agent_symbol="testagent")
    assert new_ver == 2

    with pytest.raises(AppError) as exc_rev:
        await auth.verify_agent_token(valid_tok)
    assert exc_rev.value.code == ErrorCode.TOKEN_VERSION_REVOKED
    assert exc_rev.value.status_code == 401

    reissued_tok = auth.issue_agent_token(
        "TESTAGENT", "acc-1", reset_id="reset-1", reset_date="2026-12-03", token_version=2
    )
    claims = await auth.verify_agent_token(reissued_tok)
    assert claims.token_version == 2


def test_rate_limiter_token_bucket() -> None:
    now = 100.0
    limiter = RateLimiter(burst=2, rate_per_second=1.0, clock=lambda: now)

    r1 = limiter.check("127.0.0.1", "tok-a")
    assert r1.allowed is True
    assert r1.remaining == 1

    r2 = limiter.check("127.0.0.1", "tok-a")
    assert r2.allowed is True
    assert r2.remaining == 0

    r3 = limiter.check("127.0.0.1", "tok-a")
    assert r3.allowed is False
    assert r3.retry_after >= 1
    assert "Retry-After" in r3.headers()

    # Different IP is independent
    r_other = limiter.check("10.0.0.2", "tok-b")
    assert r_other.allowed is True

    # Advance clock by 1.1s -> 1 token refilled for 127.0.0.1 / tok-a
    now += 1.1
    r4 = limiter.check("127.0.0.1", "tok-a")
    assert r4.allowed is True


class _Payload(BaseModel):
    count: int


async def test_fastapi_dependencies_rate_limit_and_error_handlers(
    surreal_db: AsyncSurreal,
) -> None:
    settings = AppSettings(
        surreal_url="mem://",
        surreal_ns="test",
        surreal_db="test",
        rate_limit_burst=3,
        rate_limit_per_second=1.0,
    )
    await _seed_server_account_and_agent(surreal_db)
    auth = AuthService(settings, surreal_db)

    app = FastAPI()
    app.state.settings = settings
    app.state.db = surreal_db
    app.state.auth_service = auth
    register_exception_handlers(app)

    @app.get("/v2/public", dependencies=[Depends(rate_limit)])
    async def public_route(agent: AgentClaims | None = Depends(optional_agent_token)) -> dict[str, Any]:
        return {"agent": agent.agent_symbol if agent else None}

    @app.get("/v2/my/agent")
    async def my_agent(agent: AgentClaims = Depends(require_agent_token)) -> dict[str, str]:
        return {"symbol": agent.agent_symbol}

    @app.get("/v2/my/account")
    async def my_account(
        claims: AgentClaims | AccountClaims = Depends(require_agent_or_account_token),
    ) -> dict[str, str]:
        return {"account_id": claims.account_id}

    @app.post("/v2/register")
    async def register(acc: AccountClaims = Depends(require_account_token)) -> dict[str, str]:
        return {"account_id": acc.account_id}

    @app.post("/v2/validate")
    async def validate_body(body: _Payload) -> dict[str, int]:
        return {"count": body.count}

    acc_tok = auth.issue_account_token("acc-1")
    agent_tok = auth.issue_agent_token(
        "TESTAGENT", "acc-1", reset_id="reset-1", reset_date="2026-12-03", token_version=1
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Optional auth: anonymous succeeds with X-RateLimit headers
        resp = await client.get("/v2/public")
        assert resp.status_code == 200
        assert resp.json() == {"agent": None}
        assert resp.headers["X-RateLimit-Limit"] == "3"

        # Optional auth: valid AgentToken works
        resp = await client.get("/v2/public", headers={"Authorization": f"Bearer {agent_tok}"})
        assert resp.status_code == 200
        assert resp.json() == {"agent": "TESTAGENT"}

        # Optional auth: invalid token fails fast with 401
        resp = await client.get("/v2/public", headers={"Authorization": "Bearer invalid.jwt.here"})
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == ErrorCode.TOKEN_INVALID_SUBJECT

        # 4th anonymous request from same IP hits rate limit (burst=3)
        # Note: above we did 1 anon, 1 agent, 1 invalid -> 3 requests from 127.0.0.1!
        resp = await client.get("/v2/public")
        assert resp.status_code == 429
        assert resp.json()["error"]["code"] == ErrorCode.RATE_LIMIT_EXCEEDED
        assert "Retry-After" in resp.headers
        assert resp.headers["X-RateLimit-Remaining"] == "0"

        # Required endpoints
        assert (await client.get("/v2/my/agent")).status_code == 401
        resp = await client.get("/v2/my/agent", headers={"Authorization": f"Bearer {agent_tok}"})
        assert resp.status_code == 200
        assert resp.json() == {"symbol": "TESTAGENT"}

        resp = await client.get("/v2/my/account", headers={"Authorization": f"Bearer {acc_tok}"})
        assert resp.status_code == 200
        assert resp.json() == {"account_id": "acc-1"}

        resp = await client.post("/v2/register", headers={"Authorization": f"Bearer {acc_tok}"})
        assert resp.status_code == 200

        # Validation error formatted as SpaceTraders error envelope
        resp = await client.post("/v2/validate", json={"count": "not-an-int"})
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"]["code"] == ErrorCode.VALIDATION_ERROR
        assert "errors" in body["error"]["data"]


class _StubUniverseGen:
    async def generate(self, reset_id: str, now: datetime) -> GeneratedUniverse:
        return GeneratedUniverse(
            factions=(
                Faction(
                    symbol=FactionSymbol.COSMIC,
                    name="Cosmic Engineers",
                    description="Test",
                    headquarters="X1-TEST-A1",
                    traits=[],
                    isRecruiting=True,
                ),
            ),
            systems=(
                System(
                    symbol="X1-TEST",
                    sectorSymbol="X1",
                    type=SystemType.RED_STAR,
                    x=0,
                    y=0,
                    waypoints=[],
                    factions=[],
                ),
            ),
            waypoints=(),
            jump_gate_links=(),
            constructions=(),
            markets=(),
            shipyards=(),
            supply_chain={TradeSymbol.IRON: (TradeSymbol.IRON_ORE,)},
            ship_templates={},
        )


async def test_cli_async_helpers_and_reset_invalidates_agent_token(
    surreal_db: AsyncSurreal, test_settings: AppSettings
) -> None:
    account_id, acc_tok = await create_account(
        surreal_db, test_settings, account_id="cli-acc", email="cli@example.com"
    )
    assert account_id == "cli-acc"

    auth = AuthService(test_settings, surreal_db)
    assert (await auth.verify_account_token(acc_tok)).account_id == "cli-acc"

    reissued = await issue_account_token(surreal_db, test_settings, account_id="cli-acc")
    assert (await auth.verify_account_token(reissued)).account_id == "cli-acc"

    with pytest.raises(AppError) as exc_nf:
        await issue_account_token(surreal_db, test_settings, account_id="no-such-acc")
    assert exc_nf.value.code == ErrorCode.ACCOUNT_NOT_FOUND

    # Seed initial reset & agent, then run reset_universe with stub bundle
    await _seed_server_account_and_agent(
        surreal_db, account_id="cli-acc-2", agent_symbol="PILOT1", reset_id="reset-old"
    )
    old_tok = auth.issue_agent_token(
        "PILOT1", "cli-acc-2", reset_id="reset-old", reset_date="2026-12-03", token_version=1
    )
    assert (await auth.verify_agent_token(old_tok)).agent_symbol == "PILOT1"

    stub_bundle = SimulationBundle(
        universe=_StubUniverseGen(),
        onboarding=None,  # type: ignore[arg-type]
        navigation=None,  # type: ignore[arg-type]
        exploration=None,  # type: ignore[arg-type]
        extraction=None,  # type: ignore[arg-type]
        market=None,  # type: ignore[arg-type]
        shipyard=None,  # type: ignore[arg-type]
        contracts=None,  # type: ignore[arg-type]
    )
    new_reset_id, _ = await reset_universe(
        surreal_db,
        test_settings,
        sim_bundle=stub_bundle,
        reset_id="reset-new",
        now=datetime(2026, 12, 4, tzinfo=UTC),
    )
    assert new_reset_id == "reset-new"

    with pytest.raises(AppError) as exc_reset:
        await auth.verify_agent_token(old_tok)
    assert exc_reset.value.code == ErrorCode.TOKEN_RESET_MISMATCH


def test_cli_main_entrypoint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = tmp_path / "cli_test.db"
    settings = AppSettings(surreal_url=f"surrealkv://{db_path}", surreal_ns="test", surreal_db="test")

    rc = cli_main(["create-account", "--account-id", "acc-cli", "--json"], settings=settings)
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["account_id"] == "acc-cli"
    assert isinstance(out["token"], str)

    rc2 = cli_main(["issue-account-token", "--account-id", "acc-cli", "--json"], settings=settings)
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["account_id"] == "acc-cli"
    assert isinstance(out2["token"], str)

    rc_missing = cli_main(["revoke-agent-token", "--agent", "UNKNOWN"], settings=settings)
    assert rc_missing == 1
    assert "4105" in capsys.readouterr().err
