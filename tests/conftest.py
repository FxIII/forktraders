"""Shared pytest fixtures for ForkTraders."""

from collections.abc import AsyncIterator

import pytest
from surrealdb import AsyncSurreal

from forktraders.config import AppSettings
from forktraders.db.client import apply_schema, open_surreal


@pytest.fixture
def test_settings() -> AppSettings:
    return AppSettings(surreal_url="mem://", surreal_ns="test", surreal_db="test")


@pytest.fixture
async def surreal_db(test_settings: AppSettings) -> AsyncIterator[AsyncSurreal]:
    async with open_surreal(test_settings) as db:
        await apply_schema(db)
        yield db
