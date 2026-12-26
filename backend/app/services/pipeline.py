import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Self

import asyncpg

from backend.app.services import storage, store
from backend.app.services.asr import ASRBackend, ASRError, MockASR
from backend.app.services.llm import LLMError
from backend.app.services.summary_stream import SummaryFeed, SummaryStreams

log = logging.getLogger("uvicorn.error")

MAX_AUTO_RETRIES = 3
AUTO_RETRY_BASE_SECONDS = 1.0


def auto_retry_delay(
    retry_number: int, base_seconds: float = AUTO_RETRY_BASE_SECONDS
) -> float:
    """第 1～3 次自动重试的退避间隔：base、2×base、4×base。"""
    if retry_number < 1:
        raise ValueError("retry_number must be >= 1")
    if base_seconds < 0:
        raise ValueError("base_seconds must be >= 0")
    return base_seconds * (2 ** (retry_number - 1))


class TaskFailure(Exception):
    """可分类记录到任务表、对外只暴露错误码与安全消息的业务失败。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _task_fields(claimed: Any) -> str:
    return (
        f"task_id={claimed['task_id']} recording_id={claimed['recording_id']} "
        f"attempt_no={claimed['attempt_no']}"
    )


class WorkerPool:
    """单进程内固定数量的 asyncio 消费者，PostgreSQL 是唯一任务来源。"""

    def __init__(
        self,
        *,
        pool: asyncpg.Pool,
        audio_dir: Path,
        asr: ASRBackend | None = None,
        llm: Any | None = None,
        streams: SummaryStreams | None = None,
        concurrency: int = 1,
        poll_seconds: float = 0.5,
        retry_base_seconds: float = AUTO_RETRY_BASE_SECONDS,
    ):
        if retry_base_seconds < 0:
            raise ValueError("retry_base_seconds must be >= 0")
        self.pool = pool
        self.audio_dir = audio_dir.resolve()
        self.asr = asr or MockASR()
        self.llm = llm
        self.streams = streams
        self.concurrency = concurrency
        self.poll_seconds = poll_seconds
        self.retry_base_seconds = retry_base_seconds
        self._stopping = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        if self._tasks:
            return
        self._stopping.clear()
        for index in range(self.concurrency):
            self._tasks.append(
                asyncio.create_task(self._run(index), name=f"asr-worker-{index}")
            )
        log.info("event=workers_started concurrency=%d", self.concurrency)

    async def stop(self, timeout: float = 5.0) -> None:
        if not self._tasks:
            return
        self._stopping.set()
        _, pending = await asyncio.wait(self._tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        log.info("event=workers_stopped")

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()

    async def _idle_wait(self) -> None:
        try:
            await asyncio.wait_for(self._stopping.wait(), timeout=self.poll_seconds)
        except TimeoutError:
            pass

    async def _run(self, index: int) -> None:
        log.info("event=worker_started worker=%d", index)
        try:
            while not self._stopping.is_set():
                try:
                    claimed = await store.claim_task(self.pool)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("event=worker_claim_error worker=%d", index)
                    await self._idle_wait()
                    continue
                if claimed is None:
                    await self._idle_wait()
                    continue
                try:
                    await self._process(claimed)
                except Exception:
                    # 失败状态也无法落库时保留领取，重启后恢复，其他任务继续。
                    log.exception("event=worker_process_error %s", _task_fields(claimed))
        except asyncio.CancelledError:
            log.info("event=worker_cancelled worker=%d", index)
            raise
        finally:
            log.info("event=worker_stopped worker=%d", index)

    async def _write(self, task_id: Any, operation: Any, *args: Any) -> Any:
        """仅重试暂时失败的数据库写入，保留模型结果，不消耗模型重试次数。"""
        delay = 0.2
        while True:
            try:
                return await operation(*args)
            except (
                OSError,
                asyncpg.PostgresConnectionError,
                asyncpg.CannotConnectNowError,
                asyncpg.AdminShutdownError,
                asyncpg.SerializationError,
                asyncpg.DeadlockDetectedError,
            ) as exc:
                log.warning(
                    "event=db_write_retry task_id=%s error=%s delay_seconds=%.1f",
                    task_id, type(exc).__name__, delay,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 3.0)

    async def _process(self, claimed: asyncpg.Record) -> None:
        fields = _task_fields(claimed)
        started = time.perf_counter()
        stage = claimed["status"]
        retry_count = claimed["auto_retry_count"]
        feed = None
        if self.streams is not None:
            feed = self.streams.get(claimed["task_id"], claimed["recording_id"])
            feed.refresh()
        log.info(
            "event=task_claimed %s from=%s to=%s claim_id=%s auto_retry_count=%d",
            fields,
            claimed["old_status"],
            stage,
            claimed["claim_id"],
            retry_count,
        )
        try:
            path = storage.resolve_audio_path(self.audio_dir, claimed["storage_key"])
            if path is None or not path.is_file():
                raise TaskFailure("SOURCE_FILE_MISSING", "源音频文件不存在，请重新上传。")
            if stage == "transcribing":
                transcript = await self._transcribe(claimed, path)
                if transcript is None:
                    return
                stage = "summarizing"
                retry_count = 0
                await self._summarize(claimed, transcript, started, feed)
            elif stage == "summarizing":
                transcript = claimed["transcript"]
                if transcript is None or not transcript.strip():
                    raise TaskFailure("TRANSCRIPT_MISSING", "缺少已保存的转写文本，可重试。")
                await self._summarize(claimed, transcript, started, feed)
            else:
                raise TaskFailure("INTERNAL_ERROR", "任务阶段暂时无法处理。")
        except asyncio.CancelledError:
            log.info("event=task_interrupted %s stage=%s", fields, stage)
            raise
        except TaskFailure as exc:
            await self._handle_failure(
                claimed, stage, exc.code, exc.message, started, retry_count, feed
            )
        except Exception:
            log.exception("event=task_exception %s stage=%s", fields, stage)
            await self._handle_failure(
                claimed,
                stage,
                "INTERNAL_ERROR",
                "处理过程中发生内部错误，可重试。",
                started,
                retry_count,
                feed,
            )
        finally:
            if feed is not None:
                feed.refresh()

    async def _transcribe(self, claimed: asyncpg.Record, path: Path) -> str | None:
        fields = _task_fields(claimed)
        stage_started = time.perf_counter()
        log.info("event=asr_started %s", fields)
        try:
            transcript = await self.asr.transcribe(path)
        except ASRError as exc:
            raise TaskFailure(exc.code, exc.message) from exc
        except FileNotFoundError as exc:
            raise TaskFailure("SOURCE_FILE_MISSING", "源音频文件不存在，请重新上传。") from exc
        duration_ms = int((time.perf_counter() - stage_started) * 1000)
        log.info(
            "event=asr_finished %s duration_ms=%d chars=%d",
            fields,
            duration_ms,
            len(transcript),
        )
        if not transcript.strip():
            raise TaskFailure("ASR_EMPTY_RESULT", "转写结果为空，可重试。")
        updated = await self._write(
            claimed["task_id"],
            store.mark_summarizing,
            self.pool,
            claimed["recording_id"],
            claimed["task_id"],
            claimed["claim_id"],
            transcript,
        )
        if not updated:
            log.warning("event=stale_write_discarded %s stage=transcribing", fields)
            return None
        log.info(
            "event=task_status_changed %s from=transcribing to=summarizing duration_ms=%d",
            fields,
            duration_ms,
        )
        return transcript

    async def _summarize(
        self, claimed: asyncpg.Record, transcript: str, started: float, feed: SummaryFeed | None
    ) -> None:
        fields = _task_fields(claimed)
        if self.llm is None:
            raise TaskFailure(
                "LLM_NOT_CONFIGURED",
                "未配置摘要模型，请设置 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY。",
            )
        stage_started = time.perf_counter()
        log.info(
            "event=llm_request_started %s model=%s transcript_chars=%d",
            fields,
            getattr(self.llm, "model", "unknown"),
            len(transcript),
        )
        try:
            if feed is None:
                result = await self.llm.summarize(transcript)
            else:
                feed.refresh()
                result = await self.llm.summarize(transcript, on_delta=feed.append)
        except LLMError as exc:
            duration_ms = int((time.perf_counter() - stage_started) * 1000)
            log.warning(
                "event=llm_request_failed %s model=%s code=%s http_status=%s duration_ms=%d",
                fields,
                getattr(self.llm, "model", "unknown"),
                exc.code,
                exc.http_status,
                duration_ms,
            )
            raise TaskFailure(exc.code, exc.message) from exc
        duration_ms = int((time.perf_counter() - stage_started) * 1000)
        log.info(
            "event=llm_request_succeeded %s model=%s duration_ms=%d",
            fields,
            getattr(self.llm, "model", "unknown"),
            duration_ms,
        )
        updated = await self._write(
            claimed["task_id"],
            store.mark_done,
            self.pool,
            claimed["recording_id"],
            claimed["task_id"],
            claimed["claim_id"],
            result,
        )
        if not updated:
            log.warning("event=stale_write_discarded %s stage=summarizing", fields)
            return
        total_ms = int((time.perf_counter() - started) * 1000)
        log.info(
            "event=task_done %s status=done duration_ms=%d", fields, total_ms
        )

    async def _handle_failure(
        self,
        claimed: asyncpg.Record,
        stage: str,
        code: str,
        message: str,
        started: float,
        retry_count: int,
        feed: SummaryFeed | None,
    ) -> None:
        fields = _task_fields(claimed)
        if retry_count < MAX_AUTO_RETRIES:
            retry_number = retry_count + 1
            delay = auto_retry_delay(retry_number, self.retry_base_seconds)
            # 在释放领取前清空预览，避免下一位消费者接上失败尝试的片段。
            if stage == "summarizing" and feed is not None:
                feed.reset(auto_retry_count=retry_number)
            scheduled = await self._write(
                claimed["task_id"],
                store.schedule_retry,
                self.pool,
                claimed["recording_id"],
                claimed["task_id"],
                claimed["claim_id"],
                stage,
                delay,
                MAX_AUTO_RETRIES,
            )
            if scheduled is None:
                log.warning("event=stale_write_discarded %s stage=%s", fields, stage)
                return
            log.warning(
                "event=task_retry_scheduled %s stage=%s code=%s retry=%d/%d "
                "delay_seconds=%.3f next_retry_at=%s",
                fields,
                stage,
                code,
                scheduled["auto_retry_count"],
                MAX_AUTO_RETRIES,
                delay,
                scheduled["next_retry_at"],
            )
            return
        log.warning(
            "event=task_retry_exhausted %s stage=%s code=%s retries=%d",
            fields,
            stage,
            code,
            retry_count,
        )
        await self._mark_failed(claimed, stage, code, message, started)

    async def _mark_failed(
        self,
        claimed: asyncpg.Record,
        stage: str,
        code: str,
        message: str,
        started: float,
    ) -> None:
        fields = _task_fields(claimed)
        try:
            updated = await self._write(
                claimed["task_id"],
                store.mark_failed,
                self.pool,
                claimed["recording_id"],
                claimed["task_id"],
                claimed["claim_id"],
                stage,
                code,
                message,
            )
        except Exception:
            log.exception("event=task_failed_write_error %s stage=%s code=%s", fields, stage, code)
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)
        if updated:
            log.warning(
                "event=task_failed %s stage=%s code=%s duration_ms=%d",
                fields,
                stage,
                code,
                duration_ms,
            )
        else:
            log.warning(
                "event=stale_write_discarded %s stage=%s code=%s",
                fields,
                stage,
                code,
            )
