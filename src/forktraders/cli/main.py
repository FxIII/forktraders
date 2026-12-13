"""Administrative CLI for account management, token revocation, and universe reset."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import json
import sys
from typing import Any
from uuid import uuid4

from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal, record_id
from forktraders.domain.errors import AppError, ErrorCode
from forktraders.services.auth_service import AuthService, _extract_first_row
from forktraders.sim.registry import SimulationBundle, SimulationContext, SimulationRegistry


async def create_account(
    db: AsyncSurreal,
    settings: AppSettings,
    *,
    account_id: str | None = None,
    email: str | None = None,
) -> tuple[str, str]:
    """Create a persistent account record in SurrealDB and issue an AccountToken."""
    resolved_id = account_id or f"acc-{uuid4().hex[:12]}"
    created_at = datetime.now(UTC).isoformat()
    res = await db.query(
        """
        CREATE $id CONTENT {
            account_id: $account_id,
            email: $email,
            created_at: $created_at
        };
        """,
        {
            "id": record_id("account", resolved_id),
            "account_id": resolved_id,
            "email": email,
            "created_at": created_at,
        },
    )
    if _extract_first_row(res, 0) is None:
        raise RuntimeError(f"Failed to create account {resolved_id!r}")
    token = AuthService(settings, db).issue_account_token(resolved_id)
    return resolved_id, token


async def issue_account_token(
    db: AsyncSurreal,
    settings: AppSettings,
    *,
    account_id: str,
    expires_in_seconds: int | None = None,
) -> str:
    """Issue a fresh AccountToken for an existing account."""
    res = await db.query(
        "SELECT id FROM $id LIMIT 1;",
        {"id": record_id("account", account_id)},
    )
    if _extract_first_row(res, 0) is None:
        raise AppError(
            ErrorCode.ACCOUNT_NOT_FOUND,
            f"Account {account_id!r} not found",
            status_code=404,
        )
    return AuthService(settings, db).issue_account_token(
        account_id, expires_in_seconds=expires_in_seconds
    )


async def revoke_agent_token(db: AsyncSurreal, *, agent_symbol: str) -> int:
    """Atomically increment agent.token_version to revoke existing AgentTokens."""
    normalized = agent_symbol.strip().upper()
    res = await db.query(
        "UPDATE $id SET token_version += 1 RETURN AFTER;",
        {"id": record_id("agent", normalized)},
    )
    row = _extract_first_row(res, 0)
    if row is None:
        raise AppError(
            ErrorCode.AGENT_NOT_FOUND,
            f"Agent {normalized!r} not found",
            status_code=404,
        )
    return int(row["token_version"])


def _build_default_sim_bundle(db: AsyncSurreal, settings: AppSettings) -> SimulationBundle:
    from forktraders.sim.default.profile import register_default_profile

    registry = SimulationRegistry()
    register_default_profile(registry)
    return registry.build(settings, SimulationContext(db=db))


async def reset_universe(
    db: AsyncSurreal,
    settings: AppSettings,
    *,
    sim_bundle: SimulationBundle | None = None,
    reset_id: str | None = None,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Generate a new universe and atomically reset server_state, invalidating old tokens."""
    current_time = now or datetime.now(UTC)
    resolved_reset_id = reset_id or f"reset-{uuid4().hex[:12]}"
    bundle = sim_bundle or _build_default_sim_bundle(db, settings)

    try:
        from forktraders.services.status_service import perform_universe_reset
    except ImportError:
        await bundle.universe.generate(resolved_reset_id, current_time)
        reset_date = current_time.date().isoformat()
        await db.query(
            """
            UPSERT $server_id CONTENT {
                reset_id: $reset_id,
                reset_date: $reset_date,
                next_reset_date: $next_reset_date,
                updated_at: $updated_at
            };
            """,
            {
                "server_id": record_id("server_state", "active"),
                "reset_id": resolved_reset_id,
                "reset_date": reset_date,
                "next_reset_date": (current_time + timedelta(days=7)).isoformat(),
                "updated_at": current_time.isoformat(),
            },
        )
        return resolved_reset_id, reset_date

    state = await perform_universe_reset(
        db,
        bundle.universe,
        reset_id=resolved_reset_id,
        now=current_time,
    )
    return str(state.get("reset_id", resolved_reset_id)), str(
        state.get("reset_date", current_time.date().isoformat())
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="forktraders-cli",
        description="ForkTraders administrative CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create-account", help="Create an account and issue an AccountToken")
    p_create.add_argument("--account-id", default=None, help="Explicit account ID (optional)")
    p_create.add_argument("--email", default=None, help="Account email (optional)")
    p_create.add_argument("--json", action="store_true", help="Output JSON")

    p_issue = sub.add_parser("issue-account-token", help="Issue an AccountToken for an account")
    p_issue.add_argument("--account-id", required=True, help="Target account ID")
    p_issue.add_argument("--expires-in", type=int, default=None, help="TTL in seconds (optional)")
    p_issue.add_argument("--json", action="store_true", help="Output JSON")

    p_reset = sub.add_parser("reset-universe", help="Reset the universe and invalidate old tokens")
    p_reset.add_argument("--reset-id", default=None, help="Explicit reset ID (optional)")
    p_reset.add_argument("--json", action="store_true", help="Output JSON")

    p_revoke = sub.add_parser("revoke-agent-token", help="Revoke all tokens for an agent")
    p_revoke.add_argument("--agent", required=True, help="Agent symbol")
    p_revoke.add_argument("--json", action="store_true", help="Output JSON")

    return parser


async def _run_command(args: argparse.Namespace, settings: AppSettings) -> dict[str, Any]:
    async with open_surreal(settings) as db:
        await apply_schema(db)
        if args.command == "create-account":
            account_id, token = await create_account(
                db, settings, account_id=args.account_id, email=args.email
            )
            return {"account_id": account_id, "token": token}
        if args.command == "issue-account-token":
            token = await issue_account_token(
                db,
                settings,
                account_id=args.account_id,
                expires_in_seconds=args.expires_in,
            )
            return {"account_id": args.account_id, "token": token}
        if args.command == "reset-universe":
            reset_id, reset_date = await reset_universe(db, settings, reset_id=args.reset_id)
            return {"reset_id": reset_id, "reset_date": reset_date}
        if args.command == "revoke-agent-token":
            new_version = await revoke_agent_token(db, agent_symbol=args.agent)
            return {"agent": args.agent.strip().upper(), "token_version": new_version}
        raise ValueError(f"Unknown command: {args.command}")


def main(argv: Sequence[str] | None = None, settings: AppSettings | None = None) -> int:
    """CLI entrypoint."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    resolved_settings = settings or AppSettings()
    try:
        result = asyncio.run(_run_command(args, resolved_settings))
    except AppError as exc:
        print(f"Error [{int(exc.code)}]: {exc.message}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result))
    else:
        for key, value in result.items():
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
