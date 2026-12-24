from uuid import UUID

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


async def create_recording(
    conn: asyncpg.Connection,
    recording_id: UUID,
    task_id: UUID,
    original_name: str,
    storage_key: str,
    size: int,
) -> None:
    # 由调用方管理事务，确保两次 INSERT 要么同时提交，要么一起回滚。
    await conn.execute(
        """INSERT INTO recordings (id, original_name, storage_key, size_bytes)
           VALUES ($1, $2, $3, $4)""",
        recording_id,
        original_name,
        storage_key,
        size,
    )
    await conn.execute(
        "INSERT INTO tasks (id, recording_id) VALUES ($1, $2)", task_id, recording_id
    )


async def get_task(pool: asyncpg.Pool, task_id: UUID) -> asyncpg.Record | None:
    return await pool.fetchrow(
        """SELECT t.id AS task_id, t.recording_id, t.attempt_no, t.status,
                  t.failed_stage, t.error_code, t.error_message, t.created_at, t.updated_at
           FROM tasks t JOIN recordings r ON r.id = t.recording_id
           WHERE t.id = $1 AND r.deleting_at IS NULL""",
        task_id,
    )
