import logging
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg

from backend.app.errors import APIError
from backend.app.models.schemas import RetryResult
from backend.app.services import storage, store

log = logging.getLogger("uvicorn.error")


def _log_rejected(request_id: str, parent_task_id: UUID, code: str) -> None:
    log.info(
        "event=retry_rejected request_id=%s parent_task_id=%s code=%s",
        request_id,
        parent_task_id,
        code,
    )


def _already_retried(successor_id: UUID) -> APIError:
    return APIError(
        409,
        "TASK_ALREADY_RETRIED",
        "该失败任务已有后续任务，请查询新的任务。",
        details={"task_id": str(successor_id)},
    )


async def retry(
    pool: asyncpg.Pool,
    audio_dir: Path,
    parent_task_id: UUID,
    request_id: str,
) -> RetryResult:
    log.info(
        "event=retry_requested request_id=%s parent_task_id=%s",
        request_id,
        parent_task_id,
    )
    try:
        async with pool.acquire() as conn, conn.transaction():
            recording_id = await store.find_task_recording(conn, parent_task_id)
            if recording_id is None:
                raise APIError(404, "TASK_NOT_FOUND", "未找到该任务。")
            recording = await store.lock_recording(conn, recording_id)
            if recording is None:
                # 录音已进入删除流程，按任务不存在处理，与查询接口保持一致。
                raise APIError(404, "TASK_NOT_FOUND", "未找到该任务。")
            task = await store.lock_task(conn, parent_task_id, recording_id)
            if task is None:
                raise APIError(404, "TASK_NOT_FOUND", "未找到该任务。")
            if task["status"] != "failed":
                _log_rejected(request_id, parent_task_id, "TASK_NOT_FAILED")
                raise APIError(409, "TASK_NOT_FAILED", "只有失败任务可以重试。")

            successor_id = await store.find_retry_successor(conn, parent_task_id)
            if successor_id is not None:
                _log_rejected(request_id, parent_task_id, "TASK_ALREADY_RETRIED")
                raise _already_retried(successor_id)

            latest_id = await store.latest_task_id(conn, recording_id)
            if latest_id is not None and latest_id != parent_task_id:
                _log_rejected(request_id, parent_task_id, "TASK_ALREADY_RETRIED")
                raise _already_retried(latest_id)

            path = storage.resolve_audio_path(audio_dir, recording["storage_key"])
            if path is None or not path.is_file():
                _log_rejected(request_id, parent_task_id, "SOURCE_FILE_MISSING")
                raise APIError(
                    409,
                    "SOURCE_FILE_MISSING",
                    "源音频文件不存在，请重新上传。",
                )

            task_id = uuid4()
            attempt_no = task["attempt_no"] + 1
            await store.insert_retry_task(
                conn, task_id, recording_id, parent_task_id, attempt_no
            )
    except asyncpg.UniqueViolationError:
        # 唯一约束兜底：锁顺序已尽量串行化重复请求，若仍冲突则返回已有后继。
        successor_id = await store.find_retry_successor(pool, parent_task_id)
        if successor_id is not None:
            _log_rejected(request_id, parent_task_id, "TASK_ALREADY_RETRIED")
            raise _already_retried(successor_id) from None
        raise

    log.info(
        "event=retry_created request_id=%s parent_task_id=%s task_id=%s "
        "recording_id=%s attempt_no=%d",
        request_id,
        parent_task_id,
        task_id,
        recording_id,
        attempt_no,
    )
    return RetryResult(
        recording_id=recording_id,
        task_id=task_id,
        retry_of=parent_task_id,
    )
