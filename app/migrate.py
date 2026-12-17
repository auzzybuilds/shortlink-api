import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.config import Settings, get_settings
from app.db import create_pool

logger = logging.getLogger("shortlink.migrations")
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


async def apply_migrations(pool: AsyncConnectionPool[dict[str, Any]]) -> list[str]:
    """Apply pending SQL migrations once, under a transaction-scoped advisory lock."""
    applied_now: list[str] = []
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('shortlink_api_migrations'))")
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version text PRIMARY KEY,
                    checksum text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            cursor = await conn.execute("SELECT version, checksum FROM schema_migrations")
            applied = {row["version"]: row["checksum"] for row in await cursor.fetchall()}

            for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
                sql = path.read_text(encoding="utf-8")
                checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
                if path.name in applied:
                    if applied[path.name] != checksum:
                        raise RuntimeError(
                            f"Migration {path.name} was changed after it was applied. "
                            "Add a new migration instead."
                        )
                    continue
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                    (path.name, checksum),
                )
                applied_now.append(path.name)
                logger.info("migration_applied", extra={"event": "migration_applied", "migration": path.name})

    return applied_now


async def _main() -> None:
    settings = get_settings()
    pool = create_pool(settings)
    await pool.open(wait=True, timeout=10)
    try:
        applied = await apply_migrations(pool)
        print(f"Applied {len(applied)} migration(s): {', '.join(applied) or 'none'}")
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(_main())
