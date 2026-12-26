import asyncio
import json
import time
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio

from backend.app.server import create_app
from backend.app.services import store
from backend.app.services.asr import DEFAULT_TRANSCRIPT, MockASR
from backend.app.services.llm import LLMError, SummaryClient
from backend.app.services.pipeline import WorkerPool

pytestmark = pytest.mark.asyncio

VALID_SUMMARY = {
    "summary": "团队确认周五发布录音接口，并已分配测试和文档工作。",
    "key_points": ["周五发布录音接口", "暂不开发前端页面"],
    "todos": ["小林周四前补齐上传边界测试", "小周更新部署说明"],
}


class SequenceRng:
    def __init__(self, values):
        self._values = iter(values)

    def __call__(self):
        return next(self._values)


class FakeLLM:
    model = "fake-model"

    def __init__(self, responses=None):
        self.responses = list(responses) if responses is not None else [VALID_SUMMARY]
        self.calls = []

    async def summarize(self, transcript):
        self.calls.append(transcript)
        if not self.responses:
            raise AssertionError("unexpected summarize call")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class BlockingASR:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def transcribe(self, path):
        self.started.set()
        await self.release.wait()
        return DEFAULT_TRANSCRIPT


class EmptyASR:
    async def transcribe(self, path):
        return "   "


class FailingASR:
    async def transcribe(self, path):
        raise AssertionError("ASR should not be called")


def completion(content):
    return {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ]
    }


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


async def upload(client, name="meeting.wav", content=b"audio-bytes"):
    response = await client.post("/v1/recordings", files={"file": (name, content)})
    assert response.status_code == 202, response.text
    return response.json()


async def test_worker_completes_task_with_transcript_and_summary(client, pool, tmp_path):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    asr = MockASR(rng=SequenceRng([0.5, 0.9]), sleep=fake_sleep)
    llm = FakeLLM([VALID_SUMMARY])
    workers = WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, llm=llm, concurrency=1, poll_seconds=0.01
    )
    await workers.start()
    try:
        info = await upload(client)
        task_id = UUID(info["task_id"])
        row = await wait_for_status(pool, task_id, "done")
        assert row["transcript"] == DEFAULT_TRANSCRIPT
        assert json.loads(row["summary_json"]) == VALID_SUMMARY
        assert row["claim_id"] is None
        assert row["started_at"] is not None
        assert row["finished_at"] is not None
        assert row["failed_stage"] is None
        assert waits == [pytest.approx(10.0)]
        assert llm.calls == [DEFAULT_TRANSCRIPT]

        task_response = await client.get(f"/v1/tasks/{info['task_id']}")
        assert task_response.status_code == 200
        assert task_response.json()["status"] == "done"
        assert task_response.json()["error"] is None
    finally:
        await workers.stop(timeout=1)


async def test_worker_concurrency_keeps_extra_task_pending(client, pool, tmp_path):
    asr = BlockingASR()
    llm = FakeLLM([VALID_SUMMARY] * 3)
    async with WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, llm=llm, concurrency=2, poll_seconds=0.01
    ):
        try:
            first = UUID((await upload(client, content=b"first"))["task_id"])
            second = UUID((await upload(client, content=b"second"))["task_id"])
            for task_id in (first, second):
                await wait_for_status(pool, task_id, "transcribing")
            third = UUID((await upload(client, content=b"third"))["task_id"])
            queued = await pool.fetchrow("SELECT status, claim_id FROM tasks WHERE id=$1", third)
            assert queued["status"] == "pending" and queued["claim_id"] is None
            assert await pool.fetchval("SELECT count(*) FROM tasks WHERE claim_id IS NOT NULL") == 2
        finally:
            asr.release.set()
        for task_id in (first, second, third):
            await wait_for_status(pool, task_id, "done")
        assert llm.calls == [DEFAULT_TRANSCRIPT] * 3


async def test_upload_response_not_blocked_by_slow_asr(client, pool, tmp_path):
    asr = BlockingASR()
    llm = FakeLLM([VALID_SUMMARY])
    workers = WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, llm=llm, concurrency=1, poll_seconds=0.01
    )
    await workers.start()
    try:
        info = await asyncio.wait_for(upload(client), timeout=1.0)
        await asyncio.wait_for(asr.started.wait(), timeout=1.0)
        task_response = await client.get(f"/v1/tasks/{info['task_id']}")
        assert task_response.status_code == 200
        assert task_response.json()["status"] == "transcribing"

        asr.release.set()
        await wait_for_status(pool, UUID(info["task_id"]), "done")
    finally:
        asr.release.set()
        await workers.stop(timeout=1)


async def test_worker_asr_failure_does_not_stop_next_task(client, pool, tmp_path):
    asr = MockASR(rng=SequenceRng([0.5, 0.1999] * 4 + [0.5, 0.5]), sleep=no_wait)
    llm = FakeLLM([VALID_SUMMARY])
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=asr,
        llm=llm,
        concurrency=1,
        poll_seconds=0.01,
        retry_base_seconds=0.0,
    )
    await workers.start()
    try:
        first = await upload(client, "a.wav", b"one")
        failed = await wait_for_status(pool, UUID(first["task_id"]), "failed")
        assert failed["failed_stage"] == "transcribing"
        assert failed["error_code"] == "ASR_MOCK_FAILED"
        assert failed["auto_retry_count"] == 3
        assert failed["next_retry_at"] is None
        assert failed["error_message"]
        assert failed["transcript"] is None
        assert failed["claim_id"] is None
        assert failed["finished_at"] is not None
        assert failed["started_at"] is not None
        assert llm.calls == []

        task_response = await client.get(f"/v1/tasks/{first['task_id']}")
        assert task_response.status_code == 200
        task_body = task_response.json()
        assert task_body["status"] == "failed"
        assert task_body["error"]["stage"] == "transcribing"
        assert task_body["error"]["code"] == "ASR_MOCK_FAILED"

        second = await upload(client, "b.wav", b"two")
        done_row = await wait_for_status(pool, UUID(second["task_id"]), "done")
        assert done_row["transcript"] == DEFAULT_TRANSCRIPT
        assert llm.calls == [DEFAULT_TRANSCRIPT]
    finally:
        await workers.stop(timeout=1)


async def test_empty_asr_result_fails_without_calling_llm(client, pool, tmp_path):
    llm = FakeLLM([])
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=EmptyASR(),
        llm=llm,
        concurrency=1,
        poll_seconds=0.01,
        retry_base_seconds=0.0,
    )
    await workers.start()
    try:
        info = await upload(client)
        row = await wait_for_status(pool, UUID(info["task_id"]), "failed")
        assert row["failed_stage"] == "transcribing"
        assert row["error_code"] == "ASR_EMPTY_RESULT"
        assert row["auto_retry_count"] == 3
        assert row["transcript"] is None
        assert llm.calls == []
    finally:
        await workers.stop(timeout=1)


@pytest.mark.parametrize(
    "code",
    [
        "LLM_TIMEOUT",
        "LLM_CONNECT_FAILED",
        "LLM_AUTH_FAILED",
        "LLM_RATE_LIMITED",
        "LLM_UPSTREAM_ERROR",
        "LLM_SCHEMA_INVALID",
    ],
)
async def test_llm_failure_marks_summarizing_failed_and_keeps_transcript(
    client, pool, tmp_path, code
):
    llm = FakeLLM([LLMError(code, "classified failure")] * 4)
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=MockASR(rng=SequenceRng([0.5, 0.5]), sleep=no_wait),
        llm=llm,
        concurrency=1,
        poll_seconds=0.01,
        retry_base_seconds=0.0,
    )
    await workers.start()
    try:
        info = await upload(client)
        row = await wait_for_status(pool, UUID(info["task_id"]), "failed")
        assert row["failed_stage"] == "summarizing"
        assert row["error_code"] == code
        assert row["auto_retry_count"] == 3
        assert row["transcript"] == DEFAULT_TRANSCRIPT
        assert row["summary_json"] is None
        assert row["claim_id"] is None
        assert row["finished_at"] is not None
        assert llm.calls == [DEFAULT_TRANSCRIPT] * 4

        task_response = await client.get(f"/v1/tasks/{info['task_id']}")
        assert task_response.status_code == 200
        task_body = task_response.json()
        assert task_body["status"] == "failed"
        assert task_body["error"]["stage"] == "summarizing"
        assert task_body["error"]["code"] == code
    finally:
        await workers.stop(timeout=1)


async def test_real_adapter_timeout_and_invalid_json_then_next_task_succeeds(
    client, pool, tmp_path
):
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls <= 4:
            await asyncio.sleep(0.2)
            return httpx.Response(200, json=completion(json.dumps(VALID_SUMMARY)))
        if calls <= 8:
            return httpx.Response(200, json=completion("not-json"))
        return httpx.Response(200, json=completion(json.dumps(VALID_SUMMARY)))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        llm = SummaryClient(
            base_url="http://llm.test/v1",
            model="test-model",
            api_key="test-key",
            timeout_seconds=0.05,
            client=http,
        )
        asr = MockASR(rng=SequenceRng([0.5, 0.9] * 3), sleep=no_wait)
        workers = WorkerPool(
            pool=pool,
            audio_dir=tmp_path,
            asr=asr,
            llm=llm,
            concurrency=1,
            poll_seconds=0.01,
            retry_base_seconds=0.0,
        )
        await workers.start()
        try:
            first = await upload(client, "first.wav", b"first")
            first_row = await wait_for_status(pool, UUID(first["task_id"]), "failed")
            assert first_row["failed_stage"] == "summarizing"
            assert first_row["error_code"] == "LLM_TIMEOUT"
            assert first_row["auto_retry_count"] == 3
            assert first_row["transcript"] == DEFAULT_TRANSCRIPT
            assert first_row["summary_json"] is None
            assert calls == 4

            second = await upload(client, "second.wav", b"second")
            second_row = await wait_for_status(pool, UUID(second["task_id"]), "failed")
            assert second_row["failed_stage"] == "summarizing"
            assert second_row["error_code"] == "LLM_INVALID_JSON"
            assert second_row["auto_retry_count"] == 3
            assert second_row["transcript"] == DEFAULT_TRANSCRIPT
            assert calls == 8

            second_task = await client.get(f"/v1/tasks/{second['task_id']}")
            assert second_task.json()["error"] == {
                "stage": "summarizing",
                "code": "LLM_INVALID_JSON",
                "message": "摘要结果不是有效的 JSON。",
            }

            third = await upload(client, "third.wav", b"third")
            third_row = await wait_for_status(pool, UUID(third["task_id"]), "done")
            assert json.loads(third_row["summary_json"]) == VALID_SUMMARY
            assert third_row["auto_retry_count"] == 0
            assert calls == 9
        finally:
            await workers.stop(timeout=1)


async def test_worker_marks_missing_source_file_failed(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", f"{recording_id}.wav", 10
        )
    llm = FakeLLM([])
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=MockASR(rng=SequenceRng([0.5, 0.9]), sleep=no_wait),
        llm=llm,
        concurrency=1,
        poll_seconds=0.01,
        retry_base_seconds=0.0,
    )
    await workers.start()
    try:
        row = await wait_for_status(pool, task_id, "failed")
        assert row["failed_stage"] == "transcribing"
        assert row["error_code"] == "SOURCE_FILE_MISSING"
        assert row["auto_retry_count"] == 3
        assert row["transcript"] is None
        assert llm.calls == []
    finally:
        await workers.stop(timeout=1)


async def test_worker_resumes_summarizing_without_repeating_asr(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    storage_key = f"{recording_id}.wav"
    (tmp_path / storage_key).write_bytes(b"audio")
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", storage_key, 5
        )
    await pool.execute(
        """UPDATE tasks SET status='summarizing', transcript=$2, claim_id=$3,
           started_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
        DEFAULT_TRANSCRIPT,
        uuid4(),
    )
    assert await store.recover_claims(pool) == 1
    llm = FakeLLM([VALID_SUMMARY])
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=FailingASR(),
        llm=llm,
        concurrency=1,
        poll_seconds=0.01,
    )
    await workers.start()
    try:
        row = await wait_for_status(pool, task_id, "done")
        assert json.loads(row["summary_json"]) == VALID_SUMMARY
        assert llm.calls == [DEFAULT_TRANSCRIPT]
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


async def test_conditional_updates_require_claim_and_stage(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", f"{recording_id}.wav", 10
        )
    claimed = await store.claim_task(pool)
    assert claimed is not None
    assert claimed["task_id"] == task_id
    claim_id = claimed["claim_id"]
    assert claimed["old_status"] == "pending"
    assert claimed["status"] == "transcribing"

    assert not await store.mark_summarizing(
        pool, recording_id, task_id, uuid4(), DEFAULT_TRANSCRIPT
    )
    assert await store.mark_summarizing(
        pool, recording_id, task_id, claim_id, DEFAULT_TRANSCRIPT
    )
    assert not await store.mark_done(pool, recording_id, task_id, uuid4(), VALID_SUMMARY)
    assert not await store.mark_failed(
        pool, recording_id, task_id, claim_id, "transcribing", "TEST", "test"
    )
    assert await store.mark_done(pool, recording_id, task_id, claim_id, VALID_SUMMARY)
    assert not await store.mark_summarizing(
        pool, recording_id, task_id, claim_id, DEFAULT_TRANSCRIPT
    )
    row = await pool.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
    assert row["status"] == "done"
    assert json.loads(row["summary_json"]) == VALID_SUMMARY
