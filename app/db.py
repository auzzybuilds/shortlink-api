from collections.abc import AsyncIterator
from typing import Any

from fastapi import Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import Settings


def create_pool(settings: Settings) -> AsyncConnectionPool[dict[str, Any]]:
    return AsyncConnectionPool(
        conninfo=settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        open=False,
        kwargs={"row_factory": dict_row, "application_name": "shortlink-api"},
    )


async def get_conn(request: Request) -> AsyncIterator[AsyncConnection[dict[str, Any]]]:
    async with request.app.state.pool.connection() as conn:
        yield conn
