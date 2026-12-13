"""JWT authentication and verification service for AccountToken and AgentToken."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import jwt
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.client import record_id
from forktraders.domain.errors import AppError, ErrorCode


@dataclass(frozen=True, slots=True)
class AccountClaims:
    """Verified claims from an AccountToken."""

    account_id: str
    jti: str
    iat: int


@dataclass(frozen=True, slots=True)
class AgentClaims:
    """Verified claims from an AgentToken."""

    agent_symbol: str
    account_id: str
    reset_id: str
    reset_date: str
    token_version: int
    jti: str
    iat: int


def _extract_first_row(query_result: Any, statement_index: int = 0) -> dict[str, Any] | None:
    """Extract the first row from an AsyncSurreal.query() response."""
    if not isinstance(query_result, list) or len(query_result) <= statement_index:
        return None
    stmt = query_result[statement_index]
    if isinstance(stmt, list):
        return stmt[0] if stmt and isinstance(stmt[0], dict) else None
    if isinstance(stmt, dict):
        # Single-statement responses in some drivers may return list[dict] directly.
        return stmt if statement_index == 0 else None
    return None


class AuthService:
    """Issues and verifies SpaceTraders AccountToken and AgentToken JWTs."""

    ALGORITHM = "HS256"

    def __init__(self, settings: AppSettings, db: AsyncSurreal) -> None:
        self._settings = settings
        self._db = db

    def issue_account_token(
        self,
        account_id: str,
        expires_in_seconds: int | None = None,
    ) -> str:
        """Issue a signed JWT AccountToken for an account."""
        now_ts = int(datetime.now(UTC).timestamp())
        payload: dict[str, Any] = {
            "sub": account_id,
            "token_type": "account",
            "iat": now_ts,
            "jti": uuid4().hex,
        }
        if expires_in_seconds is not None:
            payload["exp"] = now_ts + expires_in_seconds
        return jwt.encode(payload, self._settings.jwt_secret, algorithm=self.ALGORITHM)

    def issue_agent_token(
        self,
        agent_symbol: str,
        account_id: str,
        reset_id: str,
        reset_date: str,
        token_version: int = 1,
        expires_in_seconds: int | None = None,
    ) -> str:
        """Issue a signed JWT AgentToken bound to a reset_id, reset_date, and token_version."""
        now_ts = int(datetime.now(UTC).timestamp())
        payload: dict[str, Any] = {
            "sub": agent_symbol.upper(),
            "account_id": account_id,
            "reset_id": reset_id,
            "reset_date": reset_date,
            "token_version": token_version,
            "token_type": "agent",
            "iat": now_ts,
            "jti": uuid4().hex,
        }
        if expires_in_seconds is not None:
            payload["exp"] = now_ts + expires_in_seconds
        return jwt.encode(payload, self._settings.jwt_secret, algorithm=self.ALGORITHM)

    def _decode_token(self, token: str) -> dict[str, Any]:
        if not token or not token.strip():
            raise AppError(ErrorCode.TOKEN_EMPTY, "Authorization token is empty", status_code=401)
        try:
            payload = jwt.decode(
                token,
                self._settings.jwt_secret,
                algorithms=[self.ALGORITHM],
                options={"verify_signature": True, "verify_exp": True},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AppError(
                ErrorCode.TOKEN_EXPIRED, "Token has expired", status_code=401
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise AppError(
                ErrorCode.TOKEN_INVALID_SUBJECT,
                "Invalid authentication token",
                status_code=401,
            ) from exc

        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise AppError(
                ErrorCode.TOKEN_MISSING_SUBJECT,
                "Token is missing subject claim",
                status_code=401,
            )

        jti = payload.get("jti")
        if not isinstance(jti, str) or not jti.strip():
            raise AppError(
                ErrorCode.TOKEN_MISSING_IDENTIFIER,
                "Token is missing identifier (jti) claim",
                status_code=401,
            )
        return payload

    async def verify_account_token(self, token: str) -> AccountClaims:
        """Verify an AccountToken and confirm the account exists in SurrealDB."""
        payload = self._decode_token(token)
        if payload.get("token_type") != "account":
            raise AppError(
                ErrorCode.TOKEN_INVALID_SUBJECT,
                "Token is not an AccountToken",
                status_code=401,
            )
        account_id = payload["sub"]
        res = await self._db.query(
            "SELECT id FROM $account_id LIMIT 1;",
            {"account_id": record_id("account", account_id)},
        )
        if _extract_first_row(res, 0) is None:
            raise AppError(
                ErrorCode.ACCOUNT_NOT_FOUND,
                f"Account {account_id!r} not found",
                status_code=401,
            )
        return AccountClaims(
            account_id=account_id,
            jti=payload["jti"],
            iat=int(payload.get("iat", 0)),
        )

    async def verify_agent_token(self, token: str) -> AgentClaims:
        """Verify an AgentToken against current server reset and agent token_version."""
        payload = self._decode_token(token)
        if payload.get("token_type") != "agent":
            raise AppError(
                ErrorCode.TOKEN_INVALID_SUBJECT,
                "Token is not an AgentToken",
                status_code=401,
            )

        agent_symbol = payload["sub"].upper()
        account_id = payload.get("account_id")
        reset_id = payload.get("reset_id")
        reset_date = payload.get("reset_date")
        token_version = payload.get("token_version")

        if (
            not isinstance(account_id, str)
            or not account_id
            or not isinstance(reset_id, str)
            or not reset_id
            or not isinstance(reset_date, str)
            or not reset_date
            or not isinstance(token_version, int)
        ):
            raise AppError(
                ErrorCode.TOKEN_INVALID_IDENTIFIER,
                "AgentToken is missing required claims",
                status_code=401,
            )

        res = await self._db.query(
            """
            SELECT reset_id, reset_date FROM $server_id LIMIT 1;
            SELECT symbol, token_version FROM $agent_id LIMIT 1;
            """,
            {
                "server_id": record_id("server_state", "active"),
                "agent_id": record_id("agent", agent_symbol),
            },
        )
        server_row = _extract_first_row(res, 0)
        if (
            server_row is None
            or server_row.get("reset_id") != reset_id
            or server_row.get("reset_date") != reset_date
        ):
            raise AppError(
                ErrorCode.TOKEN_RESET_MISMATCH,
                "Token does not match the active server reset",
                status_code=401,
            )

        agent_row = _extract_first_row(res, 1)
        if agent_row is None:
            raise AppError(
                ErrorCode.AGENT_NOT_FOUND,
                f"Agent {agent_symbol!r} not found",
                status_code=401,
            )

        if agent_row.get("token_version") != token_version:
            raise AppError(
                ErrorCode.TOKEN_VERSION_REVOKED,
                "Agent token has been revoked",
                status_code=401,
            )

        return AgentClaims(
            agent_symbol=agent_symbol,
            account_id=account_id,
            reset_id=reset_id,
            reset_date=reset_date,
            token_version=token_version,
            jti=payload["jti"],
            iat=int(payload.get("iat", 0)),
        )

    async def verify_agent_or_account_token(self, token: str) -> AgentClaims | AccountClaims:
        """Verify either an AgentToken or an AccountToken."""
        payload = self._decode_token(token)
        token_type = payload.get("token_type")
        if token_type == "agent":
            return await self.verify_agent_token(token)
        if token_type == "account":
            return await self.verify_account_token(token)
        raise AppError(
            ErrorCode.TOKEN_INVALID_SUBJECT,
            "Invalid token_type claim",
            status_code=401,
        )
