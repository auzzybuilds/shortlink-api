import asyncio
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import create_pool
from app.main import create_app
from app.migrate import apply_migrations

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/shortlink_test",
)


@pytest.fixture(scope="session", autouse=True)
def _migrated_database():
    async def run() -> None:
        pool = create_pool(Settings(_env_file=None, database_url=TEST_DATABASE_URL))
        await pool.open(wait=True, timeout=10)
        try:
            await apply_migrations(pool)
        finally:
            await pool.close()

    asyncio.run(run())


@pytest.fixture(autouse=True)
def clean_database(_migrated_database):
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE link_clicks, links, api_tokens, users RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def make_client():
    clients: list[TestClient] = []

    def _make(**overrides):
        values = {
            "database_url": TEST_DATABASE_URL,
            "public_base_url": "http://localhost:8000",
            "log_level": "WARNING",
            "auth_rate_limit_requests": 10_000,
            "rate_limit_requests": 10_000,
            "api_ip_rate_limit_requests": 10_000,
            "redirect_rate_limit_requests": 10_000,
            "rate_limit_window_seconds": 60,
            "db_pool_max_size": 20,
        }
        values.update(overrides)
        settings = Settings(_env_file=None, **values)
        client = TestClient(create_app(settings))
        client.__enter__()
        clients.append(client)
        return client

    yield _make

    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()
