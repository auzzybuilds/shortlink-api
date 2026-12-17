import asyncio

from app.config import Settings
from app.db import create_pool
from app.migrate import apply_migrations
from tests.conftest import TEST_DATABASE_URL


def test_migrations_are_idempotent_and_tracked():
    async def run():
        pool = create_pool(Settings(_env_file=None, database_url=TEST_DATABASE_URL))
        await pool.open(wait=True, timeout=10)
        try:
            second_run = await apply_migrations(pool)
            async with pool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT version, checksum FROM schema_migrations ORDER BY version"
                )
                rows = await cursor.fetchall()
            return second_run, rows
        finally:
            await pool.close()

    second_run, rows = asyncio.run(run())
    assert second_run == []
    versions = [row["version"] for row in rows]
    assert "001_init.sql" in versions
    assert all(len(row["checksum"]) == 64 for row in rows)
