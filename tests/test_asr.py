import sys
import threading
from types import SimpleNamespace

import pytest

from backend.app.services.asr import (
    DEFAULT_TRANSCRIPT,
    ASRError,
    FasterWhisperASR,
    MockASR,
)

pytestmark = pytest.mark.asyncio


class SequenceRng:
    def __init__(self, values):
        self._values = iter(values)

    def __call__(self):
        return next(self._values)


class FakeSegment:
    def __init__(self, text):
        self.text = text


class FakeModel:
    def __init__(self, segments=("你好", "世界"), error=None):
        self.segments = list(segments)
        self.error = error
        self.calls = []

    def transcribe(self, path, **kwargs):
        self.calls.append((path, kwargs))
        if self.error is not None:
            raise self.error
        return (
            iter([FakeSegment(text) for text in self.segments]),
            SimpleNamespace(language="zh"),
        )


def make_factory(model, loads):
    def factory(model_size, **kwargs):
        loads.append((model_size, kwargs))
        return model

    return factory


@pytest.mark.parametrize(
    ("duration_draw", "failure_draw", "fails"),
    [
        (0.0, 0.0, True),
        (0.5, 0.1999, True),
        (0.5, 0.20, False),
        (0.999, 0.9999, False),
    ],
)
async def test_mock_asr_duration_and_failure_boundary(tmp_path, duration_draw, failure_draw, fails):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    asr = MockASR(
        rng=SequenceRng([duration_draw, failure_draw]),
        sleep=fake_sleep,
    )
    assert asr.failure_rate == 0.20
    if fails:
        with pytest.raises(ASRError) as info:
            await asr.transcribe(audio)
        assert info.value.code == "ASR_MOCK_FAILED"
    else:
        assert await asr.transcribe(audio) == DEFAULT_TRANSCRIPT
    assert waits == [pytest.approx(5.0 + 10.0 * duration_draw)]
    assert 5.0 <= waits[0] <= 15.0


async def test_mock_asr_missing_file(tmp_path):
    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    asr = MockASR(rng=SequenceRng([0.5, 0.9]), sleep=fake_sleep)
    with pytest.raises(FileNotFoundError):
        await asr.transcribe(tmp_path / "missing.wav")
    assert waited == []


async def test_faster_whisper_transcribes_and_passes_options(tmp_path):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")
    model = FakeModel()
    loads = []
    asr = FasterWhisperASR(
        model_size="tiny",
        device="cpu",
        compute_type="int8",
        language="zh",
        download_root="/models",
        model_factory=make_factory(model, loads),
    )

    assert await asr.transcribe(audio) == "你好世界"
    assert loads == [
        ("tiny", {"device": "cpu", "compute_type": "int8", "download_root": "/models"})
    ]
    assert model.calls == [(str(audio), {"beam_size": 5, "language": "zh"})]


async def test_faster_whisper_auto_language_and_caches_model(tmp_path):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")
    model = FakeModel(segments=("ok",))
    loads = []
    asr = FasterWhisperASR(model_size="tiny", model_factory=make_factory(model, loads))

    assert await asr.transcribe(audio) == "ok"
    assert await asr.transcribe(audio) == "ok"
    assert len(loads) == 1
    assert loads[0][1] == {"device": "cpu", "compute_type": "int8"}
    assert model.calls == [(str(audio), {"beam_size": 5})] * 2


async def test_faster_whisper_loads_and_transcribes_in_worker_thread(tmp_path):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")
    event_loop_thread = threading.get_ident()
    threads = []

    class ThreadRecordingModel:
        def transcribe(self, path, **kwargs):
            threads.append(threading.get_ident())
            return iter([FakeSegment("ok")]), SimpleNamespace()

    def factory(model_size, **kwargs):
        threads.append(threading.get_ident())
        return ThreadRecordingModel()

    asr = FasterWhisperASR(model_factory=factory)

    assert await asr.transcribe(audio) == "ok"
    assert len(threads) == 2
    assert all(thread != event_loop_thread for thread in threads)


async def test_faster_whisper_missing_file_skips_model_load(tmp_path):
    loads = []
    asr = FasterWhisperASR(model_factory=make_factory(FakeModel(), loads))

    with pytest.raises(FileNotFoundError):
        await asr.transcribe(tmp_path / "missing.wav")
    assert loads == []


async def test_faster_whisper_dependency_missing(monkeypatch, tmp_path):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    asr = FasterWhisperASR()

    with pytest.raises(ASRError) as info:
        await asr.transcribe(audio)
    assert info.value.code == "ASR_UNAVAILABLE"
    assert ".[asr]" in info.value.message


async def test_faster_whisper_model_load_failure_is_classified(tmp_path):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")

    def factory(*args, **kwargs):
        raise RuntimeError("secret model path")

    asr = FasterWhisperASR(model_factory=factory)

    with pytest.raises(ASRError) as info:
        await asr.transcribe(audio)
    assert info.value.code == "ASR_MODEL_LOAD_FAILED"
    assert "secret" not in info.value.message


async def test_faster_whisper_transcribe_failure_is_classified(tmp_path):
    audio = tmp_path / "meeting.wav"
    audio.write_bytes(b"audio")
    asr = FasterWhisperASR(model=FakeModel(error=RuntimeError("secret decode detail")))

    with pytest.raises(ASRError) as info:
        await asr.transcribe(audio)
    assert info.value.code == "ASR_TRANSCRIBE_FAILED"
    assert "secret" not in info.value.message
