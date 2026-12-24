import pytest

from backend.app.services.asr import DEFAULT_TRANSCRIPT, ASRError, MockASR

pytestmark = pytest.mark.asyncio


class SequenceRng:
    def __init__(self, values):
        self._values = iter(values)

    def __call__(self):
        return next(self._values)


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
