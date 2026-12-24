import asyncio
from uuid import uuid4

import pytest

from backend.app.services import store

pytestmark = pytest.mark.asyncio


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    err = response.json()["error"]
    assert err["code"] == code
    assert response.headers["X-Request-ID"] == err["request_id"]
    return err


async def add_recording(pool, tmp_path, name="meeting.wav", *, with_file=True):
    recording_id, task_id = uuid4(), uuid4()
    storage_key = f"{recording_id}.wav"
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO recordings (id, original_name, storage_key, size_bytes)
               VALUES ($1, $2, $3, 4)""",
            recording_id,
            name,
            storage_key,
        )
        await conn.execute(
            "INSERT INTO tasks (id, recording_id) VALUES ($1, $2)",
            task_id,
            recording_id,
        )
    if with_file:
        (tmp_path / storage_key).write_bytes(b"RIFF")
    return recording_id, task_id


async def fail_task(pool, task_id):
    await pool.execute(
        """UPDATE tasks SET status='failed', failed_stage='transcribing',
           error_code='ASR_MOCK_FAILED', error_message='模拟转写失败，可重试。',
           finished_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
    )


async def test_retry_failed_task_creates_pending_and_preserves_history(
    client, pool, tmp_path
):
    recording_id, task_id = await add_recording(pool, tmp_path)
    await fail_task(pool, task_id)

    response = await client.post(f"/v1/tasks/{task_id}/retry")
    assert response.status_code == 202, response.text
    body = response.json()
    assert set(body) == {"recording_id", "task_id", "retry_of", "status"}
    assert body["recording_id"] == str(recording_id)
    assert body["retry_of"] == str(task_id)
    assert body["status"] == "pending"
    new_task_id = body["task_id"]
    assert new_task_id != str(task_id)

    old_task = await client.get(f"/v1/tasks/{task_id}")
    assert old_task.status_code == 200
    old_body = old_task.json()
    assert old_body["status"] == "failed"
    assert old_body["attempt_no"] == 1
    assert old_body["error"] == {
        "stage": "transcribing",
        "code": "ASR_MOCK_FAILED",
        "message": "模拟转写失败，可重试。",
    }

    new_task = await client.get(f"/v1/tasks/{new_task_id}")
    assert new_task.status_code == 200
    new_body = new_task.json()
    assert new_body["recording_id"] == str(recording_id)
    assert new_body["attempt_no"] == 2
    assert new_body["status"] == "pending"
    assert new_body["error"] is None

    detail = await client.get(f"/v1/recordings/{recording_id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["latest_task"] == {
        "task_id": new_task_id,
        "attempt_no": 2,
        "status": "pending",
    }
    assert detail_body["transcript"] is None
    assert detail_body["result"] is None

    listing = await client.get("/v1/recordings")
    assert listing.status_code == 200
    list_body = listing.json()
    assert list_body["total"] == 1
    assert list_body["items"][0]["latest_task"] == {
        "task_id": new_task_id,
        "attempt_no": 2,
        "status": "pending",
    }
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM tasks WHERE recording_id = $1", recording_id
        )
        == 2
    )
    row = await pool.fetchrow(
        "SELECT attempt_no, retry_of, status FROM tasks WHERE id = $1", new_task_id
    )
    assert dict(row) == {"attempt_no": 2, "retry_of": task_id, "status": "pending"}

    claimed = await store.claim_task(pool)
    assert claimed is not None
    assert str(claimed["task_id"]) == new_task_id


async def test_retry_rejects_non_failed_statuses(client, pool, tmp_path):
    statuses = {
        "pending": "",
        "transcribing": "claim_id=gen_random_uuid(), started_at=now()",
        "summarizing": (
            "claim_id=gen_random_uuid(), started_at=now(), transcript='转写文本'"
        ),
        "done": (
            "transcript='转写文本', finished_at=now(), "
            "summary_json='{\"summary\":\"摘要\",\"key_points\":[],\"todos\":[]}'::jsonb"
        ),
    }
    for status, assignments in statuses.items():
        _, task_id = await add_recording(pool, tmp_path, f"{status}.wav")
        if assignments:
            await pool.execute(
                f"UPDATE tasks SET status=$2, {assignments} WHERE id=$1",
                task_id,
                status,
            )
        response = await client.post(f"/v1/tasks/{task_id}/retry")
        err = assert_error(response, 409, "TASK_NOT_FAILED")
        assert err["details"] == {}
        task = await pool.fetchrow(
            "SELECT status FROM tasks WHERE id = $1", task_id
        )
        assert task["status"] == status
        count = await pool.fetchval(
            """SELECT count(*) FROM tasks WHERE recording_id =
               (SELECT recording_id FROM tasks WHERE id=$1)""",
            task_id,
        )
        assert count == 1


async def test_retry_missing_deleted_and_invalid_task(client, pool, tmp_path):
    response = await client.post(f"/v1/tasks/{uuid4()}/retry")
    err = assert_error(response, 404, "TASK_NOT_FOUND")
    assert err["details"] == {}

    response = await client.post("/v1/tasks/not-a-uuid/retry")
    assert_error(response, 400, "INVALID_ID")

    recording_id, task_id = await add_recording(pool, tmp_path)
    await fail_task(pool, task_id)
    await pool.execute(
        "UPDATE recordings SET deleting_at=now() WHERE id=$1", recording_id
    )
    response = await client.post(f"/v1/tasks/{task_id}/retry")
    assert_error(response, 404, "TASK_NOT_FOUND")
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 1


async def test_retry_missing_source_file_returns_conflict(client, pool, tmp_path):
    recording_id, task_id = await add_recording(pool, tmp_path, with_file=False)
    await fail_task(pool, task_id)

    response = await client.post(f"/v1/tasks/{task_id}/retry")
    err = assert_error(response, 409, "SOURCE_FILE_MISSING")
    assert err["details"] == {}
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 1
    latest = await pool.fetchval(
        "SELECT status FROM tasks WHERE recording_id=$1", recording_id
    )
    assert latest == "failed"


async def test_retry_old_failed_returns_existing_successor(client, pool, tmp_path):
    recording_id, first_task = await add_recording(pool, tmp_path)
    await fail_task(pool, first_task)

    first_retry = await client.post(f"/v1/tasks/{first_task}/retry")
    assert first_retry.status_code == 202
    second_task = first_retry.json()["task_id"]
    await fail_task(pool, second_task)

    old_response = await client.post(f"/v1/tasks/{first_task}/retry")
    err = assert_error(old_response, 409, "TASK_ALREADY_RETRIED")
    assert err["details"] == {"task_id": second_task}
    assert err["message"]

    second_retry = await client.post(f"/v1/tasks/{second_task}/retry")
    assert second_retry.status_code == 202, second_retry.text
    third_body = second_retry.json()
    third_task = third_body["task_id"]
    assert third_body["recording_id"] == str(recording_id)
    assert third_body["retry_of"] == second_task
    assert third_body["status"] == "pending"

    rows = await pool.fetch(
        """SELECT id, attempt_no, status, retry_of, error_code
           FROM tasks WHERE recording_id=$1 ORDER BY attempt_no""",
        recording_id,
    )
    assert [(r["attempt_no"], r["status"]) for r in rows] == [
        (1, "failed"),
        (2, "failed"),
        (3, "pending"),
    ]
    assert rows[0]["error_code"] == "ASR_MOCK_FAILED"
    assert rows[1]["error_code"] == "ASR_MOCK_FAILED"
    assert str(rows[2]["id"]) == third_task
    assert rows[2]["retry_of"] == rows[1]["id"]

    old_again = await client.post(f"/v1/tasks/{first_task}/retry")
    err = assert_error(old_again, 409, "TASK_ALREADY_RETRIED")
    assert err["details"] == {"task_id": second_task}


async def test_concurrent_retry_creates_single_successor(client, pool, tmp_path):
    recording_id, task_id = await add_recording(pool, tmp_path)
    await fail_task(pool, task_id)

    first, second = await asyncio.gather(
        client.post(f"/v1/tasks/{task_id}/retry"),
        client.post(f"/v1/tasks/{task_id}/retry"),
    )
    responses = sorted([first, second], key=lambda r: r.status_code)
    assert [r.status_code for r in responses] == [202, 409], [
        (r.status_code, r.text) for r in responses
    ]
    created = responses[0].json()
    err = responses[1].json()["error"]
    assert err["code"] == "TASK_ALREADY_RETRIED"
    assert err["details"] == {"task_id": created["task_id"]}

    rows = await pool.fetch(
        "SELECT id, attempt_no, retry_of, status FROM tasks WHERE recording_id=$1",
        recording_id,
    )
    assert len(rows) == 2
    assert sum(1 for row in rows if row["retry_of"] == task_id) == 1
    parent = await pool.fetchrow("SELECT status FROM tasks WHERE id=$1", task_id)
    assert parent["status"] == "failed"
