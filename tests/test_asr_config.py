import pytest
from pydantic import ValidationError

from backend.app.config import Settings
from backend.app.services.asr import FasterWhisperASR, MockASR, create_asr


def make_settings(**overrides):
    return Settings(postgres_password="test-password", **overrides)


def test_create_asr_defaults_to_mock():
    asr = create_asr(make_settings(asr_backend="mock"))
    assert isinstance(asr, MockASR)
    assert asr.failure_rate == 0.20


def test_create_asr_faster_whisper_uses_settings():
    asr = create_asr(
        make_settings(
            asr_backend="faster-whisper",
            asr_model="tiny",
            asr_device="cpu",
            asr_compute_type="int8",
            asr_language="zh",
            asr_download_root="/models",
        )
    )
    assert isinstance(asr, FasterWhisperASR)
    assert (asr.model_size, asr.device, asr.compute_type) == ("tiny", "cpu", "int8")
    assert (asr.language, asr.download_root) == ("zh", "/models")


def test_settings_rejects_unknown_asr_backend():
    with pytest.raises(ValidationError):
        make_settings(asr_backend="unknown")


def test_settings_rejects_blank_asr_model():
    with pytest.raises(ValidationError):
        make_settings(asr_model="   ")
