import os
from pathlib import Path

import pytest

from backend.app.config import Settings
from backend.app.services.asr import FasterWhisperASR, create_asr

pytestmark = pytest.mark.asyncio


@pytest.mark.skipif(
    os.getenv("RUN_REAL_ASR") != "1",
    reason="设置 RUN_REAL_ASR=1 和 ASR_TEST_AUDIO 后运行真实转写冒烟测试",
)
async def test_real_faster_whisper_smoke():
    audio = Path(os.environ.get("ASR_TEST_AUDIO", ""))
    assert audio.is_file(), "需要设置 ASR_TEST_AUDIO 指向存在的中文测试音频"
    asr = FasterWhisperASR(
        model_size=os.getenv("ASR_MODEL", "tiny"),
        device=os.getenv("ASR_DEVICE", "cpu"),
        compute_type=os.getenv("ASR_COMPUTE_TYPE", "int8"),
        language=os.getenv("ASR_LANGUAGE", "zh"),
    )
    transcript = await asr.transcribe(audio)
    assert transcript.strip()


@pytest.mark.skipif(
    os.getenv("RUN_REAL_BAILIAN") != "1",
    reason="显式开启才会向百炼发送指定录音，可能产生费用",
)
async def test_real_bailian_smoke():
    audio = Path(os.environ.get("ASR_TEST_AUDIO", ""))
    assert audio.is_file(), "请设置 ASR_TEST_AUDIO 指向可上传给百炼的测试音频"
    settings = Settings()
    assert settings.asr_backend == "bailian_realtime", "请先配置 ASR_BACKEND=bailian_realtime"
    transcript = await create_asr(settings).transcribe(audio)
    assert transcript.strip()
    print(transcript)
