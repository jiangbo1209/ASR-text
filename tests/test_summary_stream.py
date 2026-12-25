import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from starlette.requests import Request

from backend.app.routers.recordings import stream_summary
from backend.app.server import create_app
from backend.app.services import store
from backend.app.services.llm import LLMError, SummaryClient
from backend.app.services.pipeline import WorkerPool
from backend.app.services.summary_stream import summary_events

pytestmark = pytest.mark.asyncio

RESULT = {"summary": "周五上线。", "key_points": ["测试"], "todos": []}
TEXT = json.dumps(RESULT, ensure_ascii=False)
HEADERS = {"content-type": "text/event-stream; charset=utf-8"}


def chunk(content="", finish=None):
    choice = {"delta": {"content": content, "reasoning_content": "hidden"}, "finish_reason": finish}
    return ("data: " + json.dumps({"choices": [choice]}, ensure_ascii=False) + "\r\n\r\n").encode()


def make_llm(http, timeout=2):
    return SummaryClient(
        base_url="http://test/v1",
        model="test",
        api_key="test",
        client=http,
        timeout_seconds=timeout,
    )


class GatedResponse(httpx.AsyncByteStream):
    def __init__(self):
        self.resume = asyncio.Event()

    async def __aiter__(self):
        yield b": ping\n\n"
        first = chunk(TEXT[:16])
        boundary = first.index("周".encode()) + 1
        yield first[:boundary]
        yield first[boundary:]
        await self.resume.wait()
        yield chunk(TEXT[16:]) + chunk(finish="stop")
        yield b'data: {"choices":[],"usage":{}}\n\ndata: [DONE]\n\n'


async def create_task(pool, tmp_path):
    rid, tid = uuid4(), uuid4()
    filename = f"{rid}.wav"
    (tmp_path / filename).write_bytes(b"test")
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(conn, rid, tid, "test.wav", filename, 4)
    return rid, tid


def unpack(event):
    kind, data = event.strip().splitlines()
    return kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))


async def next_delta(iterator):
    async with asyncio.timeout(2):
        async for event in iterator:
            kind, data = unpack(event)
            if kind == "delta":
                return data["delta"]
            assert kind == "status"
    raise AssertionError("missing delta")


async def test_push_before_completion_reconnect_and_final_replay(pool, tmp_path):
    rid, tid = await create_task(pool, tmp_path)
    app = create_app()
    app.state.pool = pool
    request = Request({"type": "http", "app": app})
    first = (await stream_summary(rid, request)).body_iterator
    assert unpack(await anext(first))[1]["status"] == "pending"
    upstream = GatedResponse()
    calls = []

    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, stream=upstream, headers=HEADERS)

    class ASR:
        async def transcribe(self, path):
            return "测试录音"

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http,
        WorkerPool(
            pool=pool,
            audio_dir=tmp_path,
            asr=ASR(),
            llm=make_llm(http),
            streams=app.state.streams,
            poll_seconds=0.01,
        ),
    ):
        # 模型停在第一个片段。此处若等待完整响应才推送，测试会超时。
        assert await next_delta(first) == TEXT[:16]
        assert (await store.summary_state(pool, rid))["summary_json"] is None
        second = (await stream_summary(rid, request)).body_iterator
        assert await next_delta(second) == TEXT[:16]
        await first.aclose()
        upstream.resume.set()
        async with asyncio.timeout(2):
            rest = [unpack(event) async for event in second]
        assert [kind for kind, _ in rest] == ["delta", "done"]
        assert rest[0][1]["delta"] == TEXT[16:]
        assert rest[1][1] == {"task_id": str(tid), "status": "done", "result": RESULT}
        assert json.loads((await store.summary_state(pool, rid))["summary_json"]) == RESULT
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        response = await api.get(f"/v1/recordings/{rid}/summary/stream")
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["x-accel-buffering"] == "no"
        assert "no-cache" in response.headers["cache-control"]
        assert unpack(response.text) == rest[1]
    assert len(calls) == 1 and calls[0]["stream"] is True


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (chunk(TEXT) + b"data: [DONE]\n\n", "LLM_TRUNCATED"),
        (chunk(TEXT, "length"), "LLM_TRUNCATED"),
        (chunk("{", "stop"), "LLM_INVALID_JSON"),
        (chunk("{}", "stop"), "LLM_SCHEMA_INVALID"),
        (chunk("", "stop"), "LLM_EMPTY_RESPONSE"),
        (b"data: broken\n\n", "LLM_INVALID_RESPONSE"),
        (b'data: {"error":{"message":"hidden"}}\n\n', "LLM_UPSTREAM_ERROR"),
    ],
)
async def test_invalid_stream(payload, code):
    def handle(request):
        return httpx.Response(200, headers=HEADERS, content=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        with pytest.raises(LLMError) as exc:
            await make_llm(http).summarize("demo", on_delta=lambda _: None)
    assert exc.value.code == code
    assert "hidden" not in str(exc.value)


async def test_stream_total_timeout_even_after_first_delta():
    def handle(request):
        return httpx.Response(200, headers=HEADERS, stream=GatedResponse())

    parts = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        with pytest.raises(LLMError) as exc:
            await make_llm(http, timeout=0.1).summarize("test", on_delta=parts.append)
    assert exc.value.code == "LLM_TIMEOUT"
    assert parts == [TEXT[:16]]


async def test_nonstream_provider_returns_validated_result_without_fake_deltas():
    def handle(request):
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": TEXT}}]}
        )

    parts = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        assert await make_llm(http).summarize("test", on_delta=parts.append) == RESULT
    assert parts == []


async def test_failure_retry_isolation_and_deleted_stream(pool, tmp_path):
    rid, tid = await create_task(pool, tmp_path)
    app = create_app()
    app.state.pool = pool
    app.state.audio_dir = tmp_path
    feed = app.state.streams.get(tid, rid)
    first = summary_events(pool, await store.summary_state(pool, rid), feed)
    await anext(first)
    claimed = await store.claim_task(pool)
    assert await store.mark_failed(
        pool, rid, tid, claimed["claim_id"], "transcribing", "FAIL", "错误"
    )
    path = f"/v1/recordings/{rid}/summary/stream"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        kind, data = unpack((await api.get(path)).text)
        assert kind == "failed" and data["error"]["code"] == "FAIL"
        retry = (await api.post(f"/v1/tasks/{tid}/retry")).json()
        assert unpack(await anext(first)) == (kind, data)
        request = Request({"type": "http", "app": app})
        new = (await stream_summary(rid, request)).body_iterator
        assert unpack(await anext(new))[1]["task_id"] == retry["task_id"]
        assert (await api.delete(f"/v1/recordings/{rid}")).status_code == 204
        assert unpack(await anext(new))[0] == "deleted"
        assert (await api.get(path)).status_code == 404
        assert (await api.get("/v1/recordings/bad/summary/stream")).status_code == 400
