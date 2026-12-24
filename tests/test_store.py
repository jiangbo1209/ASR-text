from uuid import uuid4

import asyncpg
import pytest

from backend.app.services import store


@pytest.mark.asyncio
async def test_schema_and_constraints(pool):
    recording, task = uuid4(), uuid4()
    insert = "INSERT INTO tasks (id, recording_id) VALUES ($1, $2)"
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(insert, task, recording)

    await pool.execute(
        """INSERT INTO recordings (id, original_name, storage_key, size_bytes)
           VALUES ($1, 'a.wav', 'test.wav', 52428800)""",
        recording,
    )
    await pool.execute(insert, task, recording)
    await store.initialize(pool)
    assert await pool.fetchval("SELECT status FROM tasks WHERE id=$1", task) == "pending"

    retry = "INSERT INTO tasks (id, recording_id, attempt_no, retry_of) VALUES ($1,$2,$3,$4)"
    with pytest.raises(asyncpg.UniqueViolationError, match="uq_tasks_active"):
        await pool.execute(retry, uuid4(), recording, 2, task)
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute("UPDATE tasks SET status='done', finished_at=now()")

    await pool.execute(
        """UPDATE tasks SET status='failed', failed_stage='pending',
           error_code='FILE_LOST', error_message='missing', finished_at=now()"""
    )
    await pool.execute(retry, uuid4(), recording, 2, task)
    with pytest.raises(asyncpg.UniqueViolationError):
        await pool.execute(retry, uuid4(), recording, 3, task)

    await pool.execute("DELETE FROM recordings WHERE id=$1", recording)
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0
