"""百炼 Qwen-Audio Realtime 输入转写，录音按播放速度提交。"""

import asyncio
import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from backend.app.config import Settings
from backend.app.services.asr import ASRError

BYTES_PER_SECOND = 16000 * 2
FRAME_BYTES = BYTES_PER_SECOND // 25  # 40 ms
SEGMENT_BYTES = 25 * BYTES_PER_SECOND
TRANSCRIPTION = "conversation.item.input_audio_transcription."


def _quiet_cut(pcm: bytearray) -> int:
    """在 21~25 秒之间找音量较低的一帧，减少切断人名的机会。"""

    def volume(offset: int) -> int:
        frame = memoryview(pcm)[offset - FRAME_BYTES : offset].cast("h")
        return sum(map(abs, frame))

    return min(
        range(SEGMENT_BYTES, SEGMENT_BYTES - 4 * BYTES_PER_SECOND, -FRAME_BYTES),
        key=volume,
    )


def _segments(path: Path) -> Iterator[bytes]:
    import av

    pcm = bytearray()
    try:
        with path.open("rb") as source, av.open(source) as container:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(audio=0):
                for output in resampler.resample(frame):
                    pcm.extend(memoryview(output.planes[0])[: output.samples * 2])
                # 至少留下 1 秒，避免末尾单独提交几个采样点。
                if len(pcm) >= SEGMENT_BYTES + BYTES_PER_SECOND:
                    cut = _quiet_cut(pcm)
                    yield bytes(pcm[:cut])
                    del pcm[:cut]
            for output in resampler.resample(None):
                pcm.extend(memoryview(output.planes[0])[: output.samples * 2])
    except (av.FFmpegError, IndexError, ValueError) as exc:
        raise ASRError("ASR_TRANSCRIBE_FAILED", "无法解码录音，请检查音频格式。") from exc
    if pcm:
        yield bytes(pcm)


async def _wait_event(ws: Any, expected: str, item_id: str | None = None) -> dict:
    async with asyncio.timeout(30):
        while True:
            event = json.loads(await ws.recv())
            kind = event.get("type")
            if kind in ("error", TRANSCRIPTION + "failed"):
                # 百炼错误内容可能含请求数据，不能写入任务或日志。
                raise ASRError("ASR_PROVIDER_ERROR", "百炼转写失败，请检查模型、权限和额度。")
            if kind == expected and (item_id is None or item_id == event.get("item_id")):
                return event


async def _transcribe_segment(ws: Any, pcm: bytes) -> str:
    loop = asyncio.get_running_loop()
    start = loop.time()
    for offset in range(0, len(pcm), FRAME_BYTES):
        frame = pcm[offset : offset + FRAME_BYTES]
        await ws.send(
            json.dumps(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(frame).decode("ascii"),
                }
            )
        )
        await asyncio.sleep(max(0, start + (offset + len(frame)) / BYTES_PER_SECOND - loop.time()))
    await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
    committed = await _wait_event(ws, "input_audio_buffer.committed")
    # 只读取本轮用户输入的最终转写。不要调用 response.create 生成助手回复。
    event = await _wait_event(ws, TRANSCRIPTION + "completed", committed["item_id"])
    return event["transcript"].strip()


class BailianRealtimeASR:
    def __init__(self, settings: Settings):
        self.api_key = settings.asr_api_key
        self.endpoint = settings.asr_ws_url.strip()
        self.model = settings.asr_model
        self.language = settings.asr_language.strip()
        words = settings.asr_hotwords.replace("，", ",").split(",")
        self.vocabulary = {word.strip(): 3 for word in words if word.strip()}

    async def transcribe(self, path: Path) -> str:
        if not path.is_file():
            raise FileNotFoundError(path)
        key = self.api_key.get_secret_value().strip()
        if not key:
            raise ASRError("ASR_NOT_CONFIGURED", "请填写百炼 ASR_API_KEY 并重启 API。")
        if not self.endpoint.startswith("wss://") or "?" in self.endpoint:
            raise ASRError("ASR_NOT_CONFIGURED", "ASR_WS_URL 需使用 wss:// 且不含查询参数。")
        if self.model == "small":
            raise ASRError("ASR_NOT_CONFIGURED", "请将 ASR_MODEL 改为百炼实时语音模型名。")
        try:
            import av  # noqa: F401
            from websockets.asyncio.client import connect
            from websockets.exceptions import InvalidStatus, WebSocketException
        except ImportError as exc:
            raise ASRError("ASR_UNAVAILABLE", "请安装 .[bailian] 或重新构建 API 镜像。") from exc

        transcription = {}
        if self.language:
            transcription["language"] = self.language
        if self.vocabulary:
            transcription["corpus"] = {"vocabulary": self.vocabulary}
        session = {
            "modalities": ["text"],
            "input_audio_format": "pcm",
            "turn_detection": None,
            "input_audio_transcription": transcription,
        }
        url = self.endpoint + "?" + urlencode({"model": self.model})
        parts = []
        segments = _segments(path)
        try:
            pcm = await asyncio.to_thread(next, segments, None)
            if pcm is None:
                return ""
            async with connect(
                url,
                additional_headers={"Authorization": f"Bearer {key}"},
                open_timeout=10,
                close_timeout=3,
                max_queue=1024,
            ) as ws:
                await _wait_event(ws, "session.created")
                await ws.send(json.dumps({"type": "session.update", "session": session}))
                await _wait_event(ws, "session.updated")
                while pcm is not None:
                    async with asyncio.timeout(65):
                        text = await _transcribe_segment(ws, pcm)
                    if text:
                        parts.append(text)
                    pcm = await asyncio.to_thread(next, segments, None)
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise ASRError(
                    "ASR_AUTH_FAILED", "请检查百炼 ASR_API_KEY、地域和模型权限。"
                ) from None
            raise ASRError("ASR_PROVIDER_ERROR", "百炼拒绝连接，请检查地址、模型和额度。") from None
        except TimeoutError:
            raise ASRError("ASR_TIMEOUT", "等待百炼转写超时，请稍后重试。") from None
        except (OSError, WebSocketException, ValueError, KeyError, AttributeError, TypeError):
            raise ASRError(
                "ASR_PROVIDER_ERROR", "百炼连接异常或返回格式有误，请检查配置。"
            ) from None
        finally:
            if not segments.gi_running:
                segments.close()
        return "\n".join(parts)
