import json
from uuid import UUID, uuid4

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
    async with pool.acquire() as conn, conn.transaction():
        for name in ("001_init.sql", "002_upload_hash.sql", "003_auto_retry.sql"):
            await conn.execute((ROOT / "sql" / name).read_text(encoding="utf-8"))


async def lock_matching_upload(conn: asyncpg.Connection, digest: bytes) -> asyncpg.Record | None:
    """同一文件的上传串行判断。锁只用于协调，匹配使用全部 32 字节。"""
    lock_id = int.from_bytes(digest[:8], "big", signed=True)
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", lock_id)
    # READ COMMITTED 下在获得锁后另发查询，才能看到前一事务刚提交的记录。
    return await conn.fetchrow(
        """SELECT id, storage_key, deleting_at FROM recordings
           WHERE content_sha256 = $1
           ORDER BY (deleting_at IS NULL) DESC, created_at DESC, id DESC
           LIMIT 1 FOR UPDATE""",
        digest,
    )


async def latest_upload_task(conn: asyncpg.Connection, recording_id: UUID) -> asyncpg.Record:
    return await conn.fetchrow(
        """SELECT id AS task_id, status FROM tasks
           WHERE recording_id=$1 ORDER BY attempt_no DESC LIMIT 1""",
        recording_id,
    )


async def create_recording(
    conn: asyncpg.Connection,
    recording_id: UUID,
    task_id: UUID,
    original_name: str,
    storage_key: str,
    size: int,
    digest: bytes | None = None,
) -> None:
    # 由调用方管理事务，确保两次 INSERT 要么同时提交，要么一起回滚。
    await conn.execute(
        """INSERT INTO recordings (id, original_name, storage_key, size_bytes, content_sha256)
           VALUES ($1, $2, $3, $4, $5)""",
        recording_id,
        original_name,
        storage_key,
        size,
        digest,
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


async def get_recording_detail(pool: asyncpg.Pool, recording_id: UUID) -> asyncpg.Record | None:
    return await pool.fetchrow(
        """SELECT r.id AS recording_id, r.original_name, r.size_bytes, r.created_at,
                  latest.task_id, latest.attempt_no, latest.status,
                  latest.transcript, latest.summary_json
           FROM recordings r
           JOIN LATERAL (
               SELECT t.id AS task_id, t.attempt_no, t.status, t.transcript, t.summary_json
               FROM tasks t
               WHERE t.recording_id = r.id
               ORDER BY t.attempt_no DESC, t.id DESC
               LIMIT 1
           ) latest ON true
           WHERE r.id = $1 AND r.deleting_at IS NULL""",
        recording_id,
    )


async def list_recordings(
    pool: asyncpg.Pool, *, page: int, page_size: int
) -> tuple[int, list[asyncpg.Record]]:
    offset = (page - 1) * page_size
    async with (
        pool.acquire() as conn,
        conn.transaction(isolation="repeatable_read", readonly=True),
    ):
        total = await conn.fetchval(
            "SELECT count(*) FROM recordings WHERE deleting_at IS NULL"
        )
        if offset >= total:
            return total, []
        rows = await conn.fetch(
            """SELECT r.id AS recording_id, r.original_name, r.size_bytes, r.created_at,
                      latest.task_id, latest.attempt_no, latest.status
               FROM recordings r
               JOIN LATERAL (
                   SELECT t.id AS task_id, t.attempt_no, t.status
                   FROM tasks t
                   WHERE t.recording_id = r.id
                   ORDER BY t.attempt_no DESC, t.id DESC
                   LIMIT 1
               ) latest ON true
               WHERE r.deleting_at IS NULL
               ORDER BY r.created_at DESC, r.id DESC
               OFFSET $1 LIMIT $2""",
            offset,
            page_size,
        )
    return total, rows


async def insert_retry_task(
    conn: asyncpg.Connection,
    task_id: UUID,
    recording_id: UUID,
    parent_task_id: UUID,
    attempt_no: int,
) -> None:
    await conn.execute(
        """INSERT INTO tasks (id, recording_id, attempt_no, retry_of)
           VALUES ($1, $2, $3, $4)""",
        task_id,
        recording_id,
        attempt_no,
        parent_task_id,
    )


async def find_task_recording(
    conn: asyncpg.Connection, task_id: UUID
) -> UUID | None:
    return await conn.fetchval(
        "SELECT recording_id FROM tasks WHERE id = $1", task_id
    )


async def lock_recording(
    conn: asyncpg.Connection, recording_id: UUID
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        """SELECT id, storage_key FROM recordings
           WHERE id = $1 AND deleting_at IS NULL
           FOR UPDATE""",
        recording_id,
    )


async def lock_task(
    conn: asyncpg.Connection, task_id: UUID, recording_id: UUID
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        """SELECT id, status, attempt_no FROM tasks
           WHERE id = $1 AND recording_id = $2
           FOR UPDATE""",
        task_id,
        recording_id,
    )


async def find_retry_successor(
    db: asyncpg.Pool | asyncpg.Connection, parent_task_id: UUID
) -> UUID | None:
    return await db.fetchval(
        "SELECT id FROM tasks WHERE retry_of = $1", parent_task_id
    )


async def latest_task_id(
    conn: asyncpg.Connection, recording_id: UUID
) -> UUID | None:
    return await conn.fetchval(
        """SELECT id FROM tasks WHERE recording_id = $1
           ORDER BY attempt_no DESC, id DESC LIMIT 1""",
        recording_id,
    )


async def mark_recording_deleting(
    pool: asyncpg.Pool, recording_id: UUID
) -> asyncpg.Record | None:
    async with pool.acquire() as conn, conn.transaction():
        return await conn.fetchrow(
            """UPDATE recordings
               SET deleting_at = COALESCE(deleting_at, now())
               WHERE id = $1
               RETURNING id, storage_key""",
            recording_id,
        )


async def delete_recording(pool: asyncpg.Pool, recording_id: UUID) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        status = await conn.execute(
            "DELETE FROM recordings WHERE id = $1 AND deleting_at IS NOT NULL",
            recording_id,
        )
    return status == "DELETE 1"


async def list_deleting_recordings(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        """SELECT id, storage_key FROM recordings
           WHERE deleting_at IS NOT NULL
           ORDER BY deleting_at, id"""
    )


async def recover_claims(pool: asyncpg.Pool) -> int:
    """单实例启动时释放上一个进程遗留的领取标记，保留已持久化的阶段。"""
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """UPDATE tasks
               SET claim_id = NULL, updated_at = now()
               WHERE claim_id IS NOT NULL AND status IN ('transcribing', 'summarizing')
               RETURNING id"""
        )
    return len(rows)


async def claim_task(pool: asyncpg.Pool) -> asyncpg.Record | None:
    """用 SKIP LOCKED 领取最早一条可运行任务，并把 pending 推进为 transcribing。"""
    claim_id = uuid4()
    return await pool.fetchrow(
        """WITH candidate AS (
               SELECT t.id, t.status AS old_status
               FROM tasks t JOIN recordings r ON r.id = t.recording_id
               WHERE t.claim_id IS NULL
                 AND t.status IN ('pending', 'transcribing', 'summarizing')
                 AND (t.next_retry_at IS NULL OR t.next_retry_at <= now())
                 AND r.deleting_at IS NULL
               ORDER BY t.created_at, t.id
               FOR UPDATE OF t SKIP LOCKED
               LIMIT 1
           ),
           updated AS (
               UPDATE tasks t
               SET claim_id = $1,
                   status = CASE WHEN t.status = 'pending' THEN 'transcribing' ELSE t.status END,
                   started_at = COALESCE(t.started_at, now()),
                   next_retry_at = NULL,
                   updated_at = now()
               FROM candidate c
               WHERE t.id = c.id
               RETURNING t.id, t.recording_id, t.attempt_no, t.status, t.transcript,
                         t.claim_id, t.started_at, t.updated_at, t.auto_retry_count
           )
           SELECT u.id AS task_id, u.recording_id, u.attempt_no, u.status, u.transcript,
                  u.claim_id, u.started_at, u.updated_at, u.auto_retry_count, c.old_status,
                  r.storage_key
           FROM updated u
           JOIN candidate c ON c.id = u.id
           JOIN recordings r ON r.id = u.recording_id""",
        claim_id,
    )


async def mark_summarizing(
    pool: asyncpg.Pool,
    recording_id: UUID,
    task_id: UUID,
    claim_id: UUID,
    transcript: str,
) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        locked = await conn.fetchval(
            "SELECT id FROM recordings WHERE id = $1 AND deleting_at IS NULL FOR SHARE",
            recording_id,
        )
        if locked is None:
            return False
        # 提交后连接中断时，仅允许同一领取者以相同原文确认这次转换。
        status = await conn.execute(
            """UPDATE tasks
               SET status = 'summarizing', transcript = $4,
                   auto_retry_count = 0, next_retry_at = NULL, updated_at = now()
               WHERE id = $1 AND recording_id = $2 AND claim_id = $3
                 AND (status = 'transcribing' OR
                      (status = 'summarizing' AND transcript = $4 AND auto_retry_count = 0))""",
            task_id,
            recording_id,
            claim_id,
            transcript,
        )
        return status == "UPDATE 1"


async def mark_done(
    pool: asyncpg.Pool,
    recording_id: UUID,
    task_id: UUID,
    claim_id: UUID,
    summary: dict,
) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        locked = await conn.fetchval(
            "SELECT id FROM recordings WHERE id = $1 AND deleting_at IS NULL FOR SHARE",
            recording_id,
        )
        if locked is None:
            return False
        status = await conn.execute(
            """UPDATE tasks
               SET status = 'done', summary_json = $4::jsonb, finished_at = now(),
                   updated_at = now(), claim_id = NULL, next_retry_at = NULL
               WHERE id = $1 AND recording_id = $2 AND claim_id = $3
                 AND status = 'summarizing'""",
            task_id,
            recording_id,
            claim_id,
            json.dumps(summary, ensure_ascii=False),
        )
        return status == "UPDATE 1"


async def mark_failed(
    pool: asyncpg.Pool,
    recording_id: UUID,
    task_id: UUID,
    claim_id: UUID,
    expected_status: str,
    code: str,
    message: str,
) -> bool:
    if expected_status not in {"pending", "transcribing", "summarizing"}:
        raise ValueError(f"invalid failure stage: {expected_status}")
    async with pool.acquire() as conn, conn.transaction():
        locked = await conn.fetchval(
            "SELECT id FROM recordings WHERE id = $1 AND deleting_at IS NULL FOR SHARE",
            recording_id,
        )
        if locked is None:
            return False
        status = await conn.execute(
            """UPDATE tasks
               SET status = 'failed', failed_stage = $5, error_code = $6,
                   error_message = $7, finished_at = now(), updated_at = now(),
                   claim_id = NULL, next_retry_at = NULL
               WHERE id = $1 AND recording_id = $2 AND claim_id = $3
                 AND status = $4""",
            task_id,
            recording_id,
            claim_id,
            expected_status,
            expected_status,
            code,
            message,
        )
        return status == "UPDATE 1"


async def schedule_retry(
    pool: asyncpg.Pool,
    recording_id: UUID,
    task_id: UUID,
    claim_id: UUID,
    expected_status: str,
    delay_seconds: float,
    max_retries: int,
) -> asyncpg.Record | None:
    """释放领取并在退避到期前保留当前阶段；未删除录音且计数未耗尽时返回新计数。"""
    if expected_status not in {"transcribing", "summarizing"}:
        raise ValueError(f"invalid retry stage: {expected_status}")
    if delay_seconds < 0 or max_retries < 1:
        raise ValueError("invalid retry schedule")
    async with pool.acquire() as conn, conn.transaction():
        locked = await conn.fetchval(
            "SELECT id FROM recordings WHERE id = $1 AND deleting_at IS NULL FOR SHARE",
            recording_id,
        )
        if locked is None:
            return None
        return await conn.fetchrow(
            """UPDATE tasks
               SET auto_retry_count = auto_retry_count + 1,
                   next_retry_at = now() + make_interval(secs => $5::double precision),
                   claim_id = NULL, updated_at = now()
               WHERE id = $1 AND recording_id = $2 AND claim_id = $3
                 AND status = $4 AND auto_retry_count < $6
               RETURNING auto_retry_count, next_retry_at""",
            task_id,
            recording_id,
            claim_id,
            expected_status,
            float(delay_seconds),
            max_retries,
        )


async def summary_state(
    pool: asyncpg.Pool, recording_id: UUID, task_id: UUID | None = None
) -> asyncpg.Record | None:
    """首次选择最新任务，后续固定该次尝试，避免重试时拼接两次输出。"""
    return await pool.fetchrow(
        """SELECT t.id AS task_id, t.status, t.summary_json,
                  t.failed_stage, t.error_code, t.error_message
           FROM tasks t JOIN recordings r ON r.id = t.recording_id
           WHERE r.id = $1 AND r.deleting_at IS NULL AND ($2::uuid IS NULL OR t.id = $2)
           ORDER BY t.attempt_no DESC LIMIT 1""",
        recording_id,
        task_id,
    )
