import base64
import json
import wave
from contextlib import asynccontextmanager

import pytest

from backend.app.config import Settings
from backend.app.services.asr import ASRError, create_asr
from backend.app.services.bailian import BYTES_PER_SECOND, TRANSCRIPTION, _segments

pytestmark = pytest.mark.asyncio


def backend(**options):
    return create_asr(
        Settings(
            _env_file=None,
            postgres_password="test",
            asr_backend="bailian_realtime",
            asr_model="qwen-audio-3.1-realtime-flash",
            asr_language="zh",
            asr_api_key=options.pop("asr_api_key", "test-only"),
            asr_ws_url=options.pop("asr_ws_url", "wss://example.invalid/realtime"),
            **options,
        )
    )


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "fixture.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(800 * 4))
    return path


@pytest.mark.parametrize("options", [{"asr_api_key": ""}, {"asr_ws_url": "ws://unsafe"}])
async def test_configuration_checked_before_network(audio, options):
    with pytest.raises(ASRError) as error:
        await backend(**options).transcribe(audio)
    assert error.value.code == "ASR_NOT_CONFIGURED"


async def test_audio_segmentation_preserves_all_samples(tmp_path):
    pytest.importorskip("av")
    path = tmp_path / "long.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(52 * BYTES_PER_SECOND))
    assert [len(chunk) for chunk in _segments(path)] == [
        seconds * BYTES_PER_SECOND for seconds in (25, 25, 2)
    ]


async def test_transcribes_input_only(audio, monkeypatch):
    pytest.importorskip("av")
    client = pytest.importorskip("websockets.asyncio.client")
    server = pytest.importorskip("websockets.asyncio.server")
    connect = client.connect
    events = []

    async def handler(ws):
        await ws.send(json.dumps({"type": "session.created"}))
        async for data in ws:
            event = json.loads(data)
            events.append(event)
            if event["type"] == "session.update":
                await ws.send(json.dumps({"type": "session.updated"}))
            if event["type"] == "input_audio_buffer.commit":
                for reply in [
                    {"type": "input_audio_buffer.committed", "item_id": "1"},
                    {"type": TRANSCRIPTION + "delta", "item_id": "1", "text": "小"},
                    {"type": "response.text.done", "text": "助手回复"},
                    {"type": TRANSCRIPTION + "completed", "item_id": "0", "transcript": "旧"},
                    {"type": TRANSCRIPTION + "completed", "item_id": "1", "transcript": "小林"},
                ]:
                    await ws.send(json.dumps(reply))

    async with server.serve(handler, "127.0.0.1", 0) as local:
        port = local.sockets[0].getsockname()[1]

        def local_connect(url, **kwargs):
            assert url == "wss://example.invalid/realtime?model=qwen-audio-3.1-realtime-flash"
            assert kwargs["additional_headers"] == {"Authorization": "Bearer test-only"}
            return connect(f"ws://127.0.0.1:{port}", **kwargs)

        monkeypatch.setattr(client, "connect", local_connect)
        result = await backend(asr_hotwords="小林，接口,小林").transcribe(audio)
    assert result == "小林"
    session = events[0]["session"]
    assert session["turn_detection"] is None
    assert session["input_audio_transcription"] == {
        "language": "zh",
        "corpus": {"vocabulary": {"小林": 3, "接口": 3}},
    }
    assert [e["type"] for e in events] == [
        "session.update",
        *["input_audio_buffer.append"] * 3,
        "input_audio_buffer.commit",
    ]
    assert [len(base64.b64decode(e["audio"])) for e in events[1:-1]] == [1280, 1280, 640]


@pytest.mark.parametrize(
    "failure, code",
    [
        ("error", "ASR_PROVIDER_ERROR"),
        (TRANSCRIPTION + "failed", "ASR_PROVIDER_ERROR"),
        ("timeout", "ASR_TIMEOUT"),
        ("auth", "ASR_AUTH_FAILED"),
    ],
)
async def test_errors_are_sanitized(audio, monkeypatch, failure, code):
    pytest.importorskip("av")
    client = pytest.importorskip("websockets.asyncio.client")
    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response

    class Fake:
        async def recv(self):
            if failure == "timeout":
                raise TimeoutError("test-only")
            return json.dumps({"type": failure, "error": {"message": "test-only"}})

    @asynccontextmanager
    async def fake_connect(*args, **kwargs):
        if failure == "auth":
            raise InvalidStatus(Response(401, "test-only", Headers()))
        yield Fake()

    monkeypatch.setattr(client, "connect", fake_connect)
    with pytest.raises(ASRError) as error:
        await backend().transcribe(audio)
    assert error.value.code == code
    assert "test-only" not in str(error.value)


async def test_bad_file_fails_before_upload(audio):
    pytest.importorskip("av")
    pytest.importorskip("websockets")
    audio.write_bytes(b"corrupt")
    with pytest.raises(ASRError) as error:
        await backend().transcribe(audio)
    assert error.value.code == "ASR_TRANSCRIBE_FAILED"
