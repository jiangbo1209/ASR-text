import asyncio
import time
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio

from backend.app.server import create_app
from backend.app.services import store
from backend.app.services.asr import DEFAULT_TRANSCRIPT, MockASR
from backend.app.services.pipeline import WorkerPool

pytestmark = pytest.mark.asyncio


class SequenceRng:
    def __init__(self, values):
        self._values = iter(values)

    def __call__(self):
        return next(self._values)


@pytest_asyncio.fixture
async def client(pool, tmp_path):
    app = create_app()
    app.state.pool = pool
    app.state.audio_dir = tmp_path
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def wait_for_status(pool, task_id, expected, timeout=3.0):
    deadline = time.monotonic() + timeout
    row = None
    while time.monotonic() < deadline:
        row = await pool.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
        if row is not None and row["status"] == expected:
            return row
        await asyncio.sleep(0.01)
    raise AssertionError(f"task {task_id} did not reach {expected}, last row: {dict(row or {})}")


async def no_wait(seconds):
    return None


async def test_worker_claims_and_saves_transcript(client, pool, tmp_path):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    asr = MockASR(rng=SequenceRng([0.5, 0.9]), sleep=fake_sleep)
    workers = WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, concurrency=1, poll_seconds=0.01
    )
    await workers.start()
    try:
        response = await client.post(
            "/v1/recordings", files={"file": ("meeting.wav", b"audio-bytes")}
        )
        assert response.status_code == 202, response.text
        info = response.json()
        task_id = UUID(info["task_id"])
        row = await wait_for_status(pool, task_id, "summarizing")
        assert row["transcript"] == DEFAULT_TRANSCRIPT
        assert row["claim_id"] is not None
        assert row["started_at"] is not None
        assert row["finished_at"] is None
        assert waits == [pytest.approx(10.0)]
    finally:
        await workers.stop(timeout=1)


async def test_worker_failure_does_not_stop_next_task(client, pool, tmp_path):
    asr = MockASR(rng=SequenceRng([0.5, 0.1999, 0.5, 0.5]), sleep=no_wait)
    workers = WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, concurrency=1, poll_seconds=0.01
    )
    await workers.start()
    try:
        first = await client.post("/v1/recordings", files={"file": ("a.wav", b"one")})
        first_info = first.json()
        failed = await wait_for_status(pool, UUID(first_info["task_id"]), "failed")
        assert failed["failed_stage"] == "transcribing"
        assert failed["error_code"] == "ASR_MOCK_FAILED"
        assert failed["error_message"]
        assert failed["transcript"] is None
        assert failed["claim_id"] is None
        assert failed["finished_at"] is not None

        task_response = await client.get(f"/v1/tasks/{first_info['task_id']}")
        assert task_response.status_code == 200
        task_body = task_response.json()
        assert task_body["status"] == "failed"
        assert task_body["error"]["stage"] == "transcribing"
        assert task_body["error"]["code"] == "ASR_MOCK_FAILED"

        second = await client.post("/v1/recordings", files={"file": ("b.wav", b"two")})
        second_info = second.json()
        done_stage = await wait_for_status(pool, UUID(second_info["task_id"]), "summarizing")
        assert done_stage["transcript"] == DEFAULT_TRANSCRIPT
    finally:
        await workers.stop(timeout=1)


async def test_worker_marks_missing_source_file_failed(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", f"{recording_id}.wav", 10
        )
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=MockASR(rng=SequenceRng([0.5, 0.9]), sleep=no_wait),
        concurrency=1,
        poll_seconds=0.01,
    )
    await workers.start()
    try:
        row = await wait_for_status(pool, task_id, "failed")
        assert row["failed_stage"] == "transcribing"
        assert row["error_code"] == "SOURCE_FILE_MISSING"
        assert row["transcript"] is None
    finally:
        await workers.stop(timeout=1)


async def test_worker_releases_claims_on_recovery(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", f"{recording_id}.wav", 10
        )
    stale_claim = uuid4()
    await pool.execute(
        """UPDATE tasks SET status='transcribing', claim_id=$2,
           started_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
        stale_claim,
    )
    assert await store.recover_claims(pool) == 1
    row = await pool.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
    assert row["claim_id"] is None
    assert row["status"] == "transcribing"
