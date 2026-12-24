import asyncio
import logging
from pathlib import Path
from uuid import uuid4

import asyncpg
from fastapi import UploadFile
from starlette.concurrency import run_in_threadpool

from backend.app.errors import APIError
from backend.app.models.schemas import UploadResult
from backend.app.services import storage, store

log = logging.getLogger("uvicorn.error")


async def upload(pool: asyncpg.Pool, directory: Path, file: UploadFile, request_id: str):
    recording_id, task_id = uuid4(), uuid4()
    log.info(
        "event=upload_started request_id=%s recording_id=%s task_id=%s",
        request_id,
        recording_id,
        task_id,
    )
    try:
        name, target, size = await run_in_threadpool(
            storage.save_audio, directory, recording_id, file.filename or "", file.file
        )
    except OSError as exc:
        log.error("event=storage_failed recording_id=%s errno=%s", recording_id, exc.errno)
        raise APIError(500, "FILE_WRITE_FAILED", "录音保存失败。") from exc
    log.info("event=audio_saved recording_id=%s size_bytes=%d", recording_id, size)

    committing = False
    try:
        async with pool.acquire(timeout=5) as conn, conn.transaction():
            await store.create_recording(conn, recording_id, task_id, name, target.name, size)
            committing = True
    except (Exception, asyncio.CancelledError) as exc:
        # COMMIT 途中断线时服务端可能已提交。只有明确没写入时才能删正式文件。
        if committing:
            if isinstance(exc, asyncio.CancelledError):
                log.warning("event=commit_cancelled recording_id=%s", recording_id)
                raise
            try:
                exists = await pool.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM recordings WHERE id=$1)",
                    recording_id,
                    timeout=5,
                )
            except Exception:
                log.error("event=commit_unknown recording_id=%s", recording_id)
                raise
            if exists:
                log.warning("event=commit_confirmed recording_id=%s", recording_id)
                return UploadResult(recording_id=recording_id, task_id=task_id)
            # 连接中断时原事务可能仍未结束。保留文件待核对，避免误删。
            if isinstance(exc, (asyncpg.PostgresConnectionError, ConnectionError, TimeoutError)):
                log.error("event=commit_unknown recording_id=%s", recording_id)
                raise
        try:
            await run_in_threadpool(target.unlink, missing_ok=True)
        except OSError:
            log.exception("event=cleanup_failed recording_id=%s", recording_id)
        raise

    log.info(
        "event=task_created request_id=%s recording_id=%s task_id=%s status=pending",
        request_id,
        recording_id,
        task_id,
    )
    return UploadResult(recording_id=recording_id, task_id=task_id)
