import asyncio
import json
from uuid import UUID, uuid4

import pytest

from backend.app.server import create_app
from backend.app.services import store
from backend.app.services.asr import DEFAULT_TRANSCRIPT, ASRError
from backend.app.services.llm import LLMError
from backend.app.services.pipeline import (
    MAX_AUTO_RETRIES,
    WorkerPool,
    auto_retry_delay,
)
from backend.app.services.summary_stream import SummaryFeed, summary_events

pytestmark = pytest.mark.asyncio

VALID_SUMMARY = {
    "summary": "团队确认周五发布录音接口。",
    "key_points": ["周五发布录音接口"],
    "todos": ["小林周四前补齐上传边界测试"],
}
RESULT_TEXT = json.dumps(VALID_SUMMARY, ensure_ascii=False)


class SequenceASR:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def transcribe(self, path):
        self.calls += 1
        item = self.outcomes.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class SequenceLLM:
    model = "fake-model"

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def summarize(self, transcript, *, on_delta=None):
        self.calls += 1
        item = self.outcomes.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


async def upload(client, name="meeting.wav", content=b"audio-bytes"):
    response = await client.post(
        "/v1/recordings", files={"file": (name, content)}
    )
    assert response.status_code == 202, response.text
    return response.json()


async def wait_for_status(pool, task_id, expected, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    row = None
    while asyncio.get_running_loop().time() < deadline:
        row = await pool.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
        if row is not None and row["status"] == expected:
            return row
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"task {task_id} did not reach {expected}, last row: {dict(row or {})}"
    )


async def test_auto_retry_delay_is_exponential():
    assert [auto_retry_delay(n) for n in (1, 2, 3)] == [1.0, 2.0, 4.0]
    assert [auto_retry_delay(n, 0.25) for n in (1, 2, 3)] == [0.25, 0.5, 1.0]
    with pytest.raises(ValueError):
        auto_retry_delay(0)
    with pytest.raises(ValueError):
        auto_retry_delay(1, -1)


async def test_retry_migration_adds_columns_to_existing_tasks(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", f"{recording_id}.wav", 4
        )
    await pool.execute(
        "ALTER TABLE tasks DROP COLUMN auto_retry_count, DROP COLUMN next_retry_at"
    )
    await store.initialize(pool)
    await store.initialize(pool)
    row = await pool.fetchrow(
        "SELECT auto_retry_count, next_retry_at FROM tasks WHERE id = $1", task_id
    )
    assert row["auto_retry_count"] == 0
    assert row["next_retry_at"] is None


async def test_scheduled_retry_is_persisted_and_claim_waits_until_due(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn,
            recording_id,
            task_id,
            "meeting.wav",
            f"{recording_id}.wav",
            4,
        )
    claimed = await store.claim_task(pool)
    assert claimed is not None and claimed["task_id"] == task_id
    assert claimed["auto_retry_count"] == 0

    scheduled = await store.schedule_retry(
        pool,
        recording_id,
        task_id,
        claimed["claim_id"],
        "transcribing",
        60.0,
        MAX_AUTO_RETRIES,
    )
    assert scheduled is not None
    assert scheduled["auto_retry_count"] == 1
    row = await pool.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
    assert row["status"] == "transcribing"
    assert row["claim_id"] is None
    assert row["auto_retry_count"] == 1
    assert row["next_retry_at"] is not None
    assert abs((row["next_retry_at"] - row["updated_at"]).total_seconds() - 60.0) < 0.001
    assert await store.recover_claims(pool) == 0
    assert await store.claim_task(pool) is None

    await pool.execute(
        "UPDATE tasks SET next_retry_at = now() - interval '1 second' WHERE id = $1",
        task_id,
    )
    reclaimed = await store.claim_task(pool)
    assert reclaimed is not None
    assert reclaimed["task_id"] == task_id
    assert reclaimed["old_status"] == "transcribing"
    assert reclaimed["auto_retry_count"] == 1
    assert reclaimed["claim_id"] is not None
    assert reclaimed["claim_id"] != claimed["claim_id"]
    reclaimed_row = await pool.fetchrow(
        "SELECT next_retry_at FROM tasks WHERE id = $1", task_id
    )
    assert reclaimed_row["next_retry_at"] is None


async def test_llm_uses_exponential_backoff_and_succeeds(
    client, pool, tmp_path, monkeypatch
):
    delays = []
    stages = []
    original = store.schedule_retry

    async def capture_schedule(
        db_pool,
        recording_id,
        task_id,
        claim_id,
        expected_status,
        delay_seconds,
        max_retries,
    ):
        stages.append(expected_status)
        delays.append(delay_seconds)
        return await original(
            db_pool,
            recording_id,
            task_id,
            claim_id,
            expected_status,
            delay_seconds,
            max_retries,
        )

    monkeypatch.setattr(store, "schedule_retry", capture_schedule)
    asr = SequenceASR([DEFAULT_TRANSCRIPT])
    llm = SequenceLLM(
        [
            LLMError("LLM_TIMEOUT", "摘要生成超时，可重试。"),
            LLMError("LLM_TIMEOUT", "摘要生成超时，可重试。"),
            LLMError("LLM_TIMEOUT", "摘要生成超时，可重试。"),
            VALID_SUMMARY,
        ]
    )
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=asr,
        llm=llm,
        concurrency=1,
        poll_seconds=0.005,
        retry_base_seconds=0.01,
    )
    await workers.start()
    try:
        info = await upload(client)
        task_id = UUID(info["task_id"])
        row = await wait_for_status(pool, task_id, "done")
        assert row["auto_retry_count"] == 3
        assert asr.calls == 1
        assert llm.calls == 4
        assert stages == ["summarizing"] * 3
        assert delays == [
            pytest.approx(0.01),
            pytest.approx(0.02),
            pytest.approx(0.04),
        ]
        assert json.loads(row["summary_json"]) == VALID_SUMMARY
        task_body = (await client.get(f"/v1/tasks/{task_id}")).json()
        assert task_body["status"] == "done"
        assert task_body["error"] is None
    finally:
        await workers.stop(timeout=1)


async def test_retry_budget_resets_between_transcribing_and_summarizing(
    client, pool, tmp_path
):
    asr = SequenceASR([ASRError(), DEFAULT_TRANSCRIPT])
    llm = SequenceLLM(
        [
            LLMError("LLM_INVALID_JSON", "摘要结果不是有效的 JSON。"),
            LLMError("LLM_INVALID_JSON", "摘要结果不是有效的 JSON。"),
            LLMError("LLM_INVALID_JSON", "摘要结果不是有效的 JSON。"),
            VALID_SUMMARY,
        ]
    )
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=asr,
        llm=llm,
        concurrency=1,
        poll_seconds=0.005,
        retry_base_seconds=0.0,
    )
    await workers.start()
    try:
        info = await upload(client)
        row = await wait_for_status(pool, UUID(info["task_id"]), "done")
        assert asr.calls == 2
        assert llm.calls == 4
        assert row["transcript"] == DEFAULT_TRANSCRIPT
        assert json.loads(row["summary_json"]) == VALID_SUMMARY
        assert row["auto_retry_count"] == 3
    finally:
        await workers.stop(timeout=1)


async def test_retry_exhaustion_marks_failed_once(
    client, pool, tmp_path, monkeypatch
):
    schedules = []
    original = store.schedule_retry

    async def capture_schedule(
        db_pool,
        recording_id,
        task_id,
        claim_id,
        expected_status,
        delay_seconds,
        max_retries,
    ):
        schedules.append((expected_status, delay_seconds, max_retries))
        return await original(
            db_pool,
            recording_id,
            task_id,
            claim_id,
            expected_status,
            delay_seconds,
            max_retries,
        )

    monkeypatch.setattr(store, "schedule_retry", capture_schedule)
    asr = SequenceASR([DEFAULT_TRANSCRIPT])
    llm = SequenceLLM(
        [LLMError("LLM_RATE_LIMITED", "摘要模型请求过于频繁，可重试。")] * 4
    )
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=asr,
        llm=llm,
        concurrency=1,
        poll_seconds=0.005,
        retry_base_seconds=0.0,
    )
    await workers.start()
    try:
        info = await upload(client)
        task_id = UUID(info["task_id"])
        row = await wait_for_status(pool, task_id, "failed")
        assert row["failed_stage"] == "summarizing"
        assert row["error_code"] == "LLM_RATE_LIMITED"
        assert row["error_message"] == "摘要模型请求过于频繁，可重试。"
        assert row["auto_retry_count"] == 3
        assert row["next_retry_at"] is None
        assert row["transcript"] == DEFAULT_TRANSCRIPT
        assert row["summary_json"] is None
        assert row["claim_id"] is None
        assert row["finished_at"] is not None
        assert llm.calls == 4
        assert schedules == [("summarizing", 0.0, 3)] * 3
        task_body = (await client.get(f"/v1/tasks/{task_id}")).json()
        assert task_body["status"] == "failed"
        assert task_body["error"] == {
            "stage": "summarizing",
            "code": "LLM_RATE_LIMITED",
            "message": "摘要模型请求过于频繁，可重试。",
        }
    finally:
        await workers.stop(timeout=1)

    retry_response = await client.post(f"/v1/tasks/{task_id}/retry")
    assert retry_response.status_code == 202, retry_response.text
    retried_id = UUID(retry_response.json()["task_id"])
    retried = await pool.fetchrow(
        "SELECT status, auto_retry_count, next_retry_at FROM tasks WHERE id = $1",
        retried_id,
    )
    assert retried["status"] == "pending"
    assert retried["auto_retry_count"] == 0
    assert retried["next_retry_at"] is None


def unpack_event(raw):
    lines = raw.strip().splitlines()
    assert lines[0].startswith("event: ")
    assert lines[1].startswith("data: ")
    return lines[0][7:], json.loads(lines[1][6:])


class GatedRetryStreamLLM:
    model = "gated-model"

    def __init__(self):
        self.calls = 0
        self.first_delta = asyncio.Event()
        self.release_failure = asyncio.Event()

    async def summarize(self, transcript, *, on_delta=None):
        self.calls += 1
        assert on_delta is not None
        if self.calls == 1:
            on_delta("坏片段")
            self.first_delta.set()
            await self.release_failure.wait()
            raise LLMError("LLM_TIMEOUT", "摘要生成超时，可重试。")
        split = len(RESULT_TEXT) // 2
        on_delta(RESULT_TEXT[:split])
        on_delta(RESULT_TEXT[split:])
        return VALID_SUMMARY


async def test_sse_reset_drops_suspended_cursor_and_reports_retry():
    recording_id, task_id = uuid4(), uuid4()
    feed = SummaryFeed(recording_id)
    feed.append("old")
    row = {"task_id": task_id, "status": "summarizing", "summary_json": None}
    events = summary_events(None, row, feed)
    try:
        kind, data = unpack_event(await anext(events))
        assert (kind, data["status"]) == ("status", "summarizing")
        kind, data = unpack_event(await anext(events))
        assert (kind, data["delta"]) == ("delta", "old")

        feed.reset(auto_retry_count=1)
        feed.append("new-1")
        feed.append("new-2")

        kind, data = unpack_event(await anext(events))
        assert kind == "retry"
        assert data["auto_retry_count"] == 1
        kind, data = unpack_event(await anext(events))
        assert (kind, data["delta"]) == ("delta", "new-1")
        kind, data = unpack_event(await anext(events))
        assert (kind, data["delta"]) == ("delta", "new-2")
    finally:
        await events.aclose()


async def test_sse_retry_resets_partial_preview(pool, tmp_path):
    recording_id, task_id = uuid4(), uuid4()
    storage_key = f"{recording_id}.wav"
    (tmp_path / storage_key).write_bytes(b"test")
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(
            conn, recording_id, task_id, "meeting.wav", storage_key, 4
        )
    app = create_app()
    app.state.pool = pool
    app.state.audio_dir = tmp_path
    row = await store.summary_state(pool, recording_id)
    feed = app.state.streams.get(task_id, recording_id)
    events = summary_events(pool, row, feed)
    llm = GatedRetryStreamLLM()
    workers = WorkerPool(
        pool=pool,
        audio_dir=tmp_path,
        asr=SequenceASR([DEFAULT_TRANSCRIPT]),
        llm=llm,
        streams=app.state.streams,
        concurrency=1,
        poll_seconds=0.005,
        retry_base_seconds=0.01,
    )
    received = []
    await workers.start()
    try:
        async with asyncio.timeout(3):
            while True:
                kind, data = unpack_event(await anext(events))
                received.append((kind, data))
                if kind == "delta" and data["delta"] == "坏片段":
                    break
        assert await asyncio.wait_for(llm.first_delta.wait(), timeout=1)
        llm.release_failure.set()
        async with asyncio.timeout(3):
            while True:
                kind, data = unpack_event(await anext(events))
                received.append((kind, data))
                if kind == "done":
                    break
    finally:
        llm.release_failure.set()
        await workers.stop(timeout=1)
        await events.aclose()

    kinds = [kind for kind, _ in received]
    retry_index = kinds.index("retry")
    done_index = kinds.index("done")
    retry_payload = received[retry_index][1]
    assert retry_payload == {
        "task_id": str(task_id),
        "status": "summarizing",
        "auto_retry_count": 1,
    }
    retry_deltas = [
        data["delta"]
        for kind, data in received[retry_index + 1 : done_index]
        if kind == "delta"
    ]
    assert "".join(retry_deltas) == RESULT_TEXT
    assert json.loads("".join(retry_deltas)) == VALID_SUMMARY
    assert received[done_index][1]["result"] == VALID_SUMMARY
    assert llm.calls == 2


async def test_backoff_releases_worker_and_rejects_manual_retry(client, pool, tmp_path):
    """唯一消费者可以处理下一条，退避中的任务不能再被手动重试。"""
    info = await upload(client, content=b"one")
    tid = UUID(info["task_id"])
    asr = SequenceASR([ASRError(), DEFAULT_TRANSCRIPT])
    llm = SequenceLLM([VALID_SUMMARY])
    async with WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, llm=llm,
        poll_seconds=0.005, retry_base_seconds=60,
    ):
        other = await upload(client, content=b"two")
        await wait_for_status(pool, UUID(other["task_id"]), "done")
        row = await pool.fetchrow("SELECT * FROM tasks WHERE id=$1", tid)
        assert row["claim_id"] is None and row["next_retry_at"] is not None
        assert row["auto_retry_count"] == 1
        retry = await client.post(f"/v1/tasks/{tid}/retry")
        assert retry.status_code == 409 and retry.json()["error"]["code"] == "TASK_NOT_FAILED"
        assert (await client.delete("/v1/recordings/" + info["recording_id"])).status_code == 204
        assert await pool.fetchval("SELECT count(*) FROM tasks WHERE id=$1", tid) == 0
        assert (asr.calls, llm.calls) == (2, 1)


async def test_lost_transcript_commit_ack_resumes_same_claim(client, pool, tmp_path, monkeypatch):
    original = store.mark_summarizing
    writes = 0

    async def lost_ack(*args):
        nonlocal writes
        writes += 1
        updated = await original(*args)
        if writes == 1:
            assert updated
            raise ConnectionError("commit succeeded but connection was lost")
        return updated

    monkeypatch.setattr(store, "mark_summarizing", lost_ack)
    asr = SequenceASR([DEFAULT_TRANSCRIPT])
    llm = SequenceLLM([VALID_SUMMARY])
    info = await upload(client)
    workers = WorkerPool(pool=pool, audio_dir=tmp_path, asr=asr, llm=llm)
    await workers._process(await store.claim_task(pool))
    task = (await client.get("/v1/tasks/" + info["task_id"])).json()
    assert task["status"] == "done"
    assert (asr.calls, llm.calls) == (1, 1)


@pytest.mark.parametrize("operation", ["schedule_retry", "mark_failed", "mark_done"])
async def test_write_outage_does_not_repeat_models_or_stop_worker(
    operation, client, pool, tmp_path, monkeypatch
):
    original = getattr(store, operation)
    writes = 0

    async def interrupted(*args):
        nonlocal writes
        writes += 1
        if writes <= 3:
            raise ConnectionError("temporary database outage")
        return await original(*args)

    monkeypatch.setattr(store, operation, interrupted)
    failures = {"schedule_retry": 1, "mark_failed": 4, "mark_done": 0}[operation]
    asr = SequenceASR([DEFAULT_TRANSCRIPT, DEFAULT_TRANSCRIPT])
    llm = SequenceLLM([LLMError("LLM_TIMEOUT", "超时")] * failures + [VALID_SUMMARY] * 2)
    async with WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, llm=llm,
        poll_seconds=0.005, retry_base_seconds=0,
    ):
        first = await upload(client, content=b"one")
        expected = "failed" if failures == 4 else "done"
        row = await wait_for_status(pool, UUID(first["task_id"]), expected, timeout=5)
        assert row["auto_retry_count"] == min(failures, 3)
        other = await upload(client, content=b"two")
        await wait_for_status(pool, UUID(other["task_id"]), "done")
        assert asr.calls == 2
        assert llm.calls == (5 if failures == 4 else failures + 2)


async def test_replayed_transcript_cannot_replace_newer_state(client, pool):
    info = await upload(client)
    rid, tid = UUID(info["recording_id"]), UUID(info["task_id"])
    claim = (await store.claim_task(pool))["claim_id"]
    assert await store.mark_summarizing(pool, rid, tid, claim, DEFAULT_TRANSCRIPT)
    assert not await store.mark_summarizing(pool, rid, tid, claim, "不同原文")
    assert not await store.mark_summarizing(pool, rid, tid, uuid4(), DEFAULT_TRANSCRIPT)
    await store.schedule_retry(pool, rid, tid, claim, "summarizing", 0, 3)
    new_claim = (await store.claim_task(pool))["claim_id"]
    for token in [claim, new_claim]:
        assert not await store.mark_summarizing(pool, rid, tid, token, DEFAULT_TRANSCRIPT)
    row = await pool.fetchrow("SELECT * FROM tasks WHERE id=$1", tid)
    assert row["transcript"] == DEFAULT_TRANSCRIPT
    assert row["auto_retry_count"] == 1 and row["claim_id"] == new_claim


async def test_failed_retry_write_does_not_block_next_task(client, pool, tmp_path, monkeypatch):
    async def broken_write(*args):
        raise ValueError("non-transient failure")

    first = await upload(client, content=b"one")
    second = await upload(client, content=b"two")
    asr = SequenceASR([DEFAULT_TRANSCRIPT, DEFAULT_TRANSCRIPT])
    llm = SequenceLLM([LLMError("LLM_TIMEOUT", "超时"), VALID_SUMMARY, VALID_SUMMARY])
    workers = WorkerPool(
        pool=pool, audio_dir=tmp_path, asr=asr, llm=llm, poll_seconds=0.005,
    )
    with monkeypatch.context() as patch:
        patch.setattr(store, "schedule_retry", broken_write)
        async with workers:
            await wait_for_status(pool, UUID(second["task_id"]), "done")
    assert await store.recover_claims(pool) == 1
    async with workers:
        await wait_for_status(pool, UUID(first["task_id"]), "done")
    assert (asr.calls, llm.calls) == (2, 3)
