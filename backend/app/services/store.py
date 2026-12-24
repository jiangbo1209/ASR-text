import asyncpg

from backend.app.config import ROOT, Settings


async def create_pool(settings: Settings, *, schema: str = "public") -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        min_size=1,
        max_size=5,
        timeout=5,
        command_timeout=10,
        server_settings={"search_path": schema, "timezone": "UTC"},
    )


async def initialize(pool: asyncpg.Pool) -> None:
    sql = (ROOT / "sql/001_init.sql").read_text(encoding="utf-8")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(sql)
