"""Repository for persistent Account records across server resets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from forktraders.db.repositories.base import BaseRepository, extract_id, first_row


class AccountRepository(BaseRepository):
    """CRUD operations on the `account` table."""

    async def create_account(
        self,
        email: str | None = None,
        account_id: str | None = None,
        token_jti: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        resolved_id = account_id or f"acc-{uuid4().hex[:12]}"
        created_at = (now or datetime.now(UTC)).isoformat()
        res = await self.query(
            """
            CREATE $id CONTENT {
                account_id: $account_id,
                email: $email,
                token_jti: $token_jti,
                created_at: $created_at
            };
            """,
            {
                "id": self.rid("account", resolved_id),
                "account_id": resolved_id,
                "email": email,
                "token_jti": token_jti,
                "created_at": created_at,
            },
        )
        row = first_row(res, 0)
        if row is None:
            raise RuntimeError(f"Failed to create account {resolved_id!r}")
        return self._normalize(row)

    async def get_account(self, account_id: str) -> dict[str, Any] | None:
        res = await self.query(
            "SELECT * FROM $id LIMIT 1;",
            {"id": self.rid("account", account_id)},
        )
        row = first_row(res, 0)
        return self._normalize(row) if row is not None else None

    @staticmethod
    def _normalize(row: dict[str, Any]) -> dict[str, Any]:
        raw_id = row.get("account_id") or extract_id(row["id"])
        return {
            "id": str(raw_id),
            "email": row.get("email"),
            "token_jti": row.get("token_jti"),
            "created_at": row["created_at"],
        }
