import asyncio
import json
from uuid import uuid4

import pytest

from backend.app.services import storage, store
from backend.app.services.pipeline import WorkerPool
from backend.app.services.recordings import cleanup_pending_deletions

pytestmark = pytest.mark.asyncio

SUMMARY = {
    "summary": "团队计划周五发布录音接口。",
    "key_points": ["周五发布录音接口"],
    "todos": ["小林周四前补齐上传边界测试"],
}


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    err = response.json()["error"]
    assert err["code"] == code
    assert response.headers["X-Request-ID"] == err["request_id"]
    return err


async def upload(client, name="meeting.wav"):
    response = await client.post(
        "/v1/recordings", files={"file": (name, b"audio-bytes")}
    )
    assert response.status_code == 202, response.text
    return response.json()


async def add_recording(pool, tmp_path, name="delete.wav"):
    recording_id, task_id = uuid4(), uuid4()
    storage_key = f"{recording_id}.wav"
    (tmp_path / storage_key).write_bytes(b"audio")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO recordings (id, original_name, storage_key, size_bytes)
               VALUES ($1, $2, $3, 5)""",
            recording_id,
            name,
            storage_key,
        )
        await conn.execute(
            "INSERT INTO tasks (id, recording_id) VALUES ($1, $2)",
            task_id,
            recording_id,
        )
    return recording_id, task_id, storage_key


async def fail_task(pool, task_id):
    await pool.execute(
        """UPDATE tasks SET status='failed', failed_stage='transcribing',
           error_code='ASR_MOCK_FAILED', error_message='模拟转写失败，可重试。',
           finished_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
    )


class ImmediateASR:
    async def transcribe(self, path):
        return "测试转写文本"


class BlockingLLM:
    model = "blocking-model"

    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def summarize(self, transcript):
        self.calls.append(transcript)
        self.started.set()
        await self.release.wait()
        return SUMMARY


async def test_delete_recording_cascades_file_and_all_retries(client, pool, tmp_path):
    info = await upload(client)
    recording_id = info["recording_id"]
    first_task = info["task_id"]
    storage_key = f"{recording_id}.wav"
    assert (tmp_path / storage_key).is_file()
    await fail_task(pool, first_task)
    retry1 = await client.post(f"/v1/tasks/{first_task}/retry")
    assert retry1.status_code == 202
    second_task = retry1.json()["task_id"]
    await fail_task(pool, second_task)
    retry2 = await client.post(f"/v1/tasks/{second_task}/retry")
    assert retry2.status_code == 202
    third_task = retry2.json()["task_id"]
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 1
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 3

    response = await client.delete(f"/v1/recordings/{recording_id}")
    assert response.status_code == 204, response.text
    assert response.content == b""
    assert not (tmp_path / storage_key).exists()
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0
    assert list(tmp_path.iterdir()) == []

    for task_id in (first_task, second_task, third_task):
        err = assert_error(
            await client.get(f"/v1/tasks/{task_id}"), 404, "TASK_NOT_FOUND"
        )
        assert err["details"] == {}
    assert_error(
        await client.get(f"/v1/recordings/{recording_id}"),
        404,
        "RECORDING_NOT_FOUND",
    )
    listing = await client.get("/v1/recordings")
    assert listing.status_code == 200
    assert listing.json() == {"page": 1, "page_size": 20, "total": 0, "items": []}
    assert_error(
        await client.delete(f"/v1/recordings/{recording_id}"),
        404,
        "RECORDING_NOT_FOUND",
    )
    assert_error(
        await client.delete(f"/v1/recordings/{uuid4()}"),
        404,
        "RECORDING_NOT_FOUND",
    )
    assert_error(
        await client.delete("/v1/recordings/not-a-uuid"), 400, "INVALID_ID"
    )


@pytest.mark.parametrize(
    "assignments",
    [
        "",
        "status='transcribing', claim_id=gen_random_uuid(), started_at=now()",
        (
            "status='summarizing', claim_id=gen_random_uuid(), started_at=now(), "
            "transcript='转写文本'"
        ),
        (
            "status='done', transcript='转写文本', finished_at=now(), "
            f"summary_json='{json.dumps(SUMMARY, ensure_ascii=False)}'::jsonb"
        ),
        (
            "status='failed', failed_stage='transcribing', "
            "error_code='ASR_MOCK_FAILED', error_message='失败原因', "
            "finished_at=now()"
        ),
    ],
)
async def test_delete_recording_supports_all_states(
    client, pool, tmp_path, assignments
):
    recording_id, task_id, storage_key = await add_recording(pool, tmp_path)
    if assignments:
        await pool.execute(
            f"UPDATE tasks SET {assignments}, updated_at=now() WHERE id=$1",
            task_id,
        )
    response = await client.delete(f"/v1/recordings/{recording_id}")
    assert response.status_code == 204, response.text
    assert not (tmp_path / storage_key).exists()
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0
    assert_error(
        await client.get(f"/v1/tasks/{task_id}"), 404, "TASK_NOT_FOUND"
    )


async def test_delete_while_summarizing_discards_late_llm_result(
    client, pool, tmp_path
):
    llm = BlockingLLM()
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=ImmediateASR(),
        llm=llm,
        concurrency=1,
        poll_seconds=0.01,
    )
    await workers.start()
    released = False
    try:
        info = await upload(client)
        await asyncio.wait_for(llm.started.wait(), timeout=1.0)
        recording_id, task_id = info["recording_id"], info["task_id"]
        storage_key = f"{recording_id}.wav"
        row = await pool.fetchrow("SELECT status FROM tasks WHERE id=$1", task_id)
        assert row["status"] == "summarizing"

        response = await client.delete(f"/v1/recordings/{recording_id}")
        assert response.status_code == 204, response.text
        assert not (tmp_path / storage_key).exists()
        assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
        assert await pool.fetchval("SELECT count(*) FROM tasks") == 0

        llm.release.set()
        released = True
        await workers.stop(timeout=2)
        assert llm.calls == ["测试转写文本"]
        assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
        assert await pool.fetchval("SELECT count(*) FROM tasks") == 0
        assert_error(
            await client.get(f"/v1/recordings/{recording_id}"),
            404,
            "RECORDING_NOT_FOUND",
        )
        assert_error(
            await client.get(f"/v1/tasks/{task_id}"), 404, "TASK_NOT_FOUND"
        )
    finally:
        if not released:
            llm.release.set()
        await workers.stop(timeout=1)


async def test_delete_file_failure_keeps_marker_and_allows_retry(
    client, pool, tmp_path, monkeypatch
):
    info = await upload(client)
    recording_id, task_id = info["recording_id"], info["task_id"]
    storage_key = f"{recording_id}.wav"
    original = storage.delete_audio
    state = {"fail": True}

    def flaky_delete(directory, key):
        if state["fail"]:
            raise OSError(5, "disk io error")
        return original(directory, key)

    monkeypatch.setattr(storage, "delete_audio", flaky_delete)

    response = await client.delete(f"/v1/recordings/{recording_id}")
    err = assert_error(response, 500, "FILE_DELETE_FAILED")
    assert err["details"] == {}
    row = await pool.fetchrow(
        "SELECT deleting_at FROM recordings WHERE id=$1", recording_id
    )
    assert row is not None and row["deleting_at"] is not None
    assert (tmp_path / storage_key).is_file()
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 1
    listing = await client.get("/v1/recordings")
    assert listing.json()["total"] == 0 and listing.json()["items"] == []
    assert_error(
        await client.get(f"/v1/recordings/{recording_id}"),
        404,
        "RECORDING_NOT_FOUND",
    )
    assert_error(
        await client.get(f"/v1/tasks/{task_id}"), 404, "TASK_NOT_FOUND"
    )

    state["fail"] = False
    response = await client.delete(f"/v1/recordings/{recording_id}")
    assert response.status_code == 204, response.text
    assert not (tmp_path / storage_key).exists()
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0
    assert_error(
        await client.delete(f"/v1/recordings/{recording_id}"),
        404,
        "RECORDING_NOT_FOUND",
    )


async def test_delete_db_unavailable_keeps_marker_for_retry(
    client, pool, tmp_path, monkeypatch
):
    info = await upload(client)
    recording_id = info["recording_id"]
    storage_key = f"{recording_id}.wav"
    original = store.delete_recording
    state = {"fail": True}

    async def flaky_db_delete(db_pool, target_id):
        if state["fail"]:
            raise ConnectionError("db down")
        return await original(db_pool, target_id)

    monkeypatch.setattr(store, "delete_recording", flaky_db_delete)

    response = await client.delete(f"/v1/recordings/{recording_id}")
    assert_error(response, 503, "DB_UNAVAILABLE")
    assert not (tmp_path / storage_key).exists()
    row = await pool.fetchrow(
        "SELECT deleting_at FROM recordings WHERE id=$1", recording_id
    )
    assert row is not None and row["deleting_at"] is not None
    assert (await client.get("/v1/recordings")).json()["total"] == 0
    assert_error(
        await client.get(f"/v1/recordings/{recording_id}"),
        404,
        "RECORDING_NOT_FOUND",
    )

    state["fail"] = False
    response = await client.delete(f"/v1/recordings/{recording_id}")
    assert response.status_code == 204, response.text
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0


async def test_startup_cleanup_resumes_marked_recordings(
    pool, tmp_path, monkeypatch
):
    first_id, first_task, first_key = await add_recording(pool, tmp_path, "a.wav")
    second_id, _, second_key = await add_recording(pool, tmp_path, "b.wav")
    kept_id, _, kept_key = await add_recording(pool, tmp_path, "keep.wav")
    await pool.execute(
        "UPDATE recordings SET deleting_at=now() WHERE id = ANY($1::uuid[])",
        [first_id, second_id],
    )
    original = storage.delete_audio

    def fail_first(directory, key):
        if key == first_key:
            raise OSError(5, "disk io error")
        return original(directory, key)

    monkeypatch.setattr(storage, "delete_audio", fail_first)
    assert await cleanup_pending_deletions(pool, tmp_path) == (1, 1)
    assert (tmp_path / first_key).is_file()
    assert not (tmp_path / second_key).exists()
    assert (tmp_path / kept_key).is_file()
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 2
    assert await pool.fetchval(
        "SELECT count(*) FROM tasks WHERE recording_id=$1", second_id
    ) == 0
    assert await pool.fetchval(
        "SELECT deleting_at IS NOT NULL FROM recordings WHERE id=$1", first_id
    )

    monkeypatch.setattr(storage, "delete_audio", original)
    assert await cleanup_pending_deletions(pool, tmp_path) == (1, 0)
    assert not (tmp_path / first_key).exists()
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 1
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 1
    assert (
        await pool.fetchval("SELECT id FROM recordings WHERE id=$1", kept_id)
        == kept_id
    )
    assert await pool.fetchval(
        "SELECT count(*) FROM tasks WHERE id=$1", first_task
    ) == 0
    assert await cleanup_pending_deletions(pool, tmp_path) == (0, 0)
