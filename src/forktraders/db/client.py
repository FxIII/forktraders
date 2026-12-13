"""SurrealDB async client factory and RecordID helpers."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from surrealdb import AsyncSurreal, RecordID

from forktraders.config import AppSettings

SCHEMA_PATH = Path(__file__).parent / "schema.surql"


def record_id(table: str, symbol: str) -> RecordID:
    """Build a parameterized RecordID safe for symbols containing hyphens."""
    return RecordID(table, symbol)


@asynccontextmanager
async def open_surreal(settings: AppSettings) -> AsyncIterator[AsyncSurreal]:
    """Open and authenticate an AsyncSurreal connection (remote or mem://)."""
    is_embedded = settings.surreal_url in ("mem://", "memory") or settings.surreal_url.startswith(
        ("file://", "surrealkv://")
    )
    async with AsyncSurreal(settings.surreal_url) as db:
        if not is_embedded:
            await db.signin({"username": settings.surreal_user, "password": settings.surreal_pass})
        await db.use(settings.surreal_ns, settings.surreal_db)
        yield db


async def apply_schema(db: AsyncSurreal) -> None:
    """Apply DDL statements from schema.surql."""
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    await db.query(ddl)
