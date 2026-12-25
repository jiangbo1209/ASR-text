import asyncio
import random
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

from backend.app.config import Settings

DEFAULT_TRANSCRIPT = (
    "今天确认周五发布录音接口。小林周四前补齐上传边界测试，小周负责更新部署说明。暂不做前端页面。"
)


class ASRBackend(Protocol):
    async def transcribe(self, path: Path) -> str: ...


class ASRError(Exception):
    def __init__(self, code: str = "ASR_MOCK_FAILED", message: str = "模拟转写失败，可重试。"):
        super().__init__(message)
        self.code = code
        self.message = message


class MockASR:
    """按原题行为模拟转写：等待 5～15 秒，按 20% 概率失败。"""

    def __init__(
        self,
        *,
        rng: Callable[[], float] = random.random,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        failure_rate: float = 0.20,
        transcript: str = DEFAULT_TRANSCRIPT,
    ):
        self._rng = rng
        self._sleep = sleep
        self.failure_rate = failure_rate
        self.transcript = transcript

    async def transcribe(self, path: Path) -> str:
        if not path.is_file():
            raise FileNotFoundError(path)
        delay = 5.0 + 10.0 * self._rng()
        await self._sleep(delay)
        if self._rng() < self.failure_rate:
            raise ASRError()
        return self.transcript


class FasterWhisperASR:
    """可选真实转写后端：通过 faster-whisper 在本地离线识别音频。"""

    def __init__(
        self,
        *,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "",
        download_root: str = "",
        beam_size: int = 5,
        model: Any | None = None,
        model_factory: Callable[..., Any] | None = None,
        to_thread: Callable[..., Awaitable[Any]] = asyncio.to_thread,
    ):
        self.model_size = model_size.strip()
        self.device = device.strip()
        self.compute_type = compute_type.strip()
        self.language = language.strip()
        self.download_root = download_root.strip()
        self.beam_size = beam_size
        self._model = model
        self._model_factory = model_factory
        self._to_thread = to_thread
        self._model_lock = asyncio.Lock()

    async def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        async with self._model_lock:
            if self._model is not None:
                return self._model
            factory = self._model_factory
            if factory is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as exc:
                    raise ASRError(
                        "ASR_UNAVAILABLE",
                        "未安装本地转写依赖 faster-whisper，请安装 .[asr] 或改用 ASR_BACKEND=mock。",
                    ) from exc
                factory = WhisperModel
            kwargs: dict[str, Any] = {
                "device": self.device,
                "compute_type": self.compute_type,
            }
            if self.download_root:
                kwargs["download_root"] = self.download_root
            try:
                model = await self._to_thread(factory, self.model_size, **kwargs)
            except Exception as exc:
                raise ASRError(
                    "ASR_MODEL_LOAD_FAILED",
                    "加载本地转写模型失败，请检查模型名称、缓存目录与网络连接。",
                ) from exc
            self._model = model
            return model

    def _transcribe_sync(self, model: Any, path: Path) -> str:
        kwargs: dict[str, Any] = {"beam_size": self.beam_size}
        if self.language:
            kwargs["language"] = self.language
        segments, _info = model.transcribe(str(path), **kwargs)
        return "".join(segment.text for segment in segments).strip()

    async def transcribe(self, path: Path) -> str:
        if not path.is_file():
            raise FileNotFoundError(path)
        model = await self._load_model()
        try:
            return await self._to_thread(self._transcribe_sync, model, path)
        except Exception as exc:
            raise ASRError(
                "ASR_TRANSCRIBE_FAILED",
                "本地转写失败，请检查音频文件是否可解码后重试。",
            ) from exc


def create_asr(settings: Settings) -> ASRBackend:
    if settings.asr_backend == "mock":
        return MockASR()
    if settings.asr_backend == "bailian_realtime":
        from backend.app.services.bailian import BailianRealtimeASR

        return BailianRealtimeASR(settings)
    return FasterWhisperASR(
        model_size=settings.asr_model,
        device=settings.asr_device,
        compute_type=settings.asr_compute_type,
        language=settings.asr_language,
        download_root=settings.asr_download_root,
    )
