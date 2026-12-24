import asyncio
import random
from collections.abc import Awaitable, Callable
from pathlib import Path

DEFAULT_TRANSCRIPT = (
    "今天确认周五发布录音接口。小林周四前补齐上传边界测试，小周负责更新部署说明。暂不做前端页面。"
)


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
