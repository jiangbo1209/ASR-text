from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.app.services import store

pytestmark = pytest.mark.asyncio

BASE_TIME = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    err = response.json()["error"]
    assert err["code"] == code
    assert response.headers["X-Request-ID"] == err["request_id"]


async def add_recording(pool, name, created_at, *, deleting_at=None):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO recordings
               (id, original_name, storage_key, size_bytes, created_at, deleting_at)
               VALUES ($1, $2, $3, 4, $4, $5)""",
            recording_id,
            name,
            f"{recording_id}.wav",
            created_at,
            deleting_at,
        )
        await conn.execute(
            """INSERT INTO tasks (id, recording_id, created_at, updated_at)
               VALUES ($1, $2, $3, $3)""",
            task_id,
            recording_id,
            created_at,
        )
    return recording_id, task_id


async def mark_failed(pool, task_id):
    await pool.execute(
        """UPDATE tasks SET status='failed', failed_stage='transcribing',
           error_code='ASR_MOCK_FAILED', error_message='模拟转写失败，可重试。',
           finished_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
    )


async def add_pending_retry(pool, recording_id, parent_task_id, attempt_no):
    task_id = uuid4()
    await pool.execute(
        """INSERT INTO tasks (id, recording_id, attempt_no, retry_of)
           VALUES ($1, $2, $3, $4)""",
        task_id,
        recording_id,
        attempt_no,
        parent_task_id,
    )
    return task_id


async def test_list_recordings_order_pagination_and_latest_task(client, pool):
    r1, t1 = await add_recording(pool, "newest.wav", BASE_TIME)
    r2, t2 = await add_recording(pool, "tie-a.wav", BASE_TIME - timedelta(minutes=10))
    r3, _ = await add_recording(pool, "tie-b.wav", BASE_TIME - timedelta(minutes=10))
    r4, _ = await add_recording(pool, "deleting.wav", BASE_TIME - timedelta(minutes=5))
    r5, _ = await add_recording(pool, "oldest.wav", BASE_TIME - timedelta(hours=1))
    await pool.execute("UPDATE recordings SET deleting_at=now() WHERE id=$1", r4)

    await mark_failed(pool, t2)
    retry_task = await add_pending_retry(pool, r2, t2, 2)

    expected = sorted(
        [
            (BASE_TIME, r1),
            (BASE_TIME - timedelta(minutes=10), r2),
            (BASE_TIME - timedelta(minutes=10), r3),
            (BASE_TIME - timedelta(hours=1), r5),
        ],
        key=lambda item: (item[0], str(item[1])),
        reverse=True,
    )
    expected_ids = [recording_id for _, recording_id in expected]

    page1 = await client.get("/v1/recordings?page=1&page_size=2")
    assert page1.status_code == 200, page1.text
    body1 = page1.json()
    assert body1["page"] == 1 and body1["page_size"] == 2 and body1["total"] == 4
    assert [item["recording_id"] for item in body1["items"]] == [
        str(i) for i in expected_ids[:2]
    ]
    for item in body1["items"]:
        assert set(item) == {
            "recording_id",
            "original_name",
            "size_bytes",
            "created_at",
            "latest_task",
        }
        assert set(item["latest_task"]) == {"task_id", "attempt_no", "status"}

    all_ids = [item["recording_id"] for item in body1["items"]]
    for page in (2, 3):
        response = await client.get(f"/v1/recordings?page={page}&page_size=2")
        assert response.status_code == 200
        body = response.json()
        assert body["page"] == page and body["page_size"] == 2 and body["total"] == 4
        all_ids.extend(item["recording_id"] for item in body["items"])
    assert all_ids == [str(i) for i in expected_ids]
    assert len(all_ids) == len(set(all_ids))

    full = await client.get("/v1/recordings?page=1&page_size=20")
    items_by_id = {item["recording_id"]: item for item in full.json()["items"]}
    assert items_by_id[str(r2)]["latest_task"] == {
        "task_id": str(retry_task),
        "attempt_no": 2,
        "status": "pending",
    }
    assert items_by_id[str(r1)]["latest_task"] == {
        "task_id": str(t1),
        "attempt_no": 1,
        "status": "pending",
    }
    assert str(r4) not in items_by_id

    beyond = await client.get("/v1/recordings?page=99&page_size=2")
    assert beyond.status_code == 200
    assert beyond.json() == {"page": 99, "page_size": 2, "total": 4, "items": []}


async def test_list_recordings_defaults_and_validation(client):
    empty = await client.get("/v1/recordings")
    assert empty.status_code == 200
    assert empty.json() == {"page": 1, "page_size": 20, "total": 0, "items": []}

    await client.get("/v1/recordings?page=1&page_size=100")
    for query in (
        "page=0",
        "page=-1",
        "page_size=0",
        "page_size=101",
        "page=abc",
        "page_size=1.5",
        "page=2&page_size=abc",
    ):
        response = await client.get(f"/v1/recordings?{query}")
        assert_error(response, 400, "INVALID_PAGE")


async def test_store_list_recordings_isolated_transaction(client, pool):
    await add_recording(pool, "one.wav", BASE_TIME)
    total, rows = await store.list_recordings(pool, page=1, page_size=20)
    assert total == 1
    assert len(rows) == 1
    assert rows[0]["original_name"] == "one.wav"


async def test_very_large_page_is_empty_not_database_error(client, pool):
    await add_recording(pool, "one.wav", BASE_TIME)
    page = 10**20
    response = await client.get(f"/v1/recordings?page={page}&page_size=100")
    assert response.status_code == 200
    assert response.json() == {"page": page, "page_size": 100, "total": 1, "items": []}
