import asyncio
import logging
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
from fastapi import UploadFile
from starlette.concurrency import run_in_threadpool

from backend.app.errors import APIError
from backend.app.models.schemas import UploadResult
from backend.app.services import storage, store

log = logging.getLogger("uvicorn.error")


async def delete_recording(
    pool: asyncpg.Pool, audio_dir: Path, recording_id: UUID, request_id: str
) -> None:
    log.info(
        "event=delete_requested request_id=%s recording_id=%s",
        request_id,
        recording_id,
    )
    recording = await store.mark_recording_deleting(pool, recording_id)
    if recording is None:
        raise APIError(404, "RECORDING_NOT_FOUND", "未找到该录音。")
    log.info(
        "event=recording_marked_deleting request_id=%s recording_id=%s",
        request_id,
        recording_id,
    )
    try:
        await run_in_threadpool(
            storage.delete_audio, audio_dir, recording["storage_key"]
        )
    except OSError as exc:
        log.error(
            "event=file_delete_failed request_id=%s recording_id=%s errno=%s",
            request_id,
            recording_id,
            exc.errno,
        )
        raise APIError(
            500, "FILE_DELETE_FAILED", "录音文件清理失败，请稍后重试。"
        ) from exc
    log.info("event=audio_deleted recording_id=%s", recording_id)

    deleted = await store.delete_recording(pool, recording_id)
    if not deleted:
        raise APIError(404, "RECORDING_NOT_FOUND", "未找到该录音。")
    log.info(
        "event=recording_deleted request_id=%s recording_id=%s",
        request_id,
        recording_id,
    )


async def cleanup_pending_deletions(
    pool: asyncpg.Pool, audio_dir: Path
) -> tuple[int, int]:
    rows = await store.list_deleting_recordings(pool)
    cleaned = failed = 0
    for row in rows:
        try:
            await run_in_threadpool(
                storage.delete_audio, audio_dir, row["storage_key"]
            )
        except OSError as exc:
            failed += 1
            log.error(
                "event=cleanup_file_failed recording_id=%s errno=%s",
                row["id"],
                exc.errno,
            )
            continue
        try:
            deleted = await store.delete_recording(pool, row["id"])
        except (asyncpg.PostgresConnectionError, ConnectionError, TimeoutError):
            failed += 1
            log.exception(
                "event=cleanup_db_unavailable recording_id=%s", row["id"]
            )
            break
        except Exception:
            failed += 1
            log.exception("event=cleanup_db_failed recording_id=%s", row["id"])
            continue
        if deleted:
            cleaned += 1
            log.info("event=recording_cleaned recording_id=%s", row["id"])
        else:
            failed += 1
            log.warning(
                "event=cleanup_record_missing recording_id=%s", row["id"]
            )
    return cleaned, failed


async def backfill_upload_hashes(pool: asyncpg.Pool, directory: Path) -> int:
    """升级时只读尚未计算指纹的历史文件，保留旧 ID 及所有任务。"""
    rows = await pool.fetch(
        "SELECT id, storage_key FROM recordings WHERE content_sha256 IS NULL AND deleting_at IS NULL"
    )
    updated = 0
    for row in rows:
        path = storage.resolve_audio_path(directory, row["storage_key"])
        if path is None or not path.is_file():
            log.warning("event=upload_hash_missing recording_id=%s", row["id"])
            continue
        try:
            digest = await run_in_threadpool(storage.audio_digest, path)
        except OSError as exc:
            log.warning("event=upload_hash_failed recording_id=%s errno=%s", row["id"], exc.errno)
            continue
        await pool.execute(
            "UPDATE recordings SET content_sha256=$2 WHERE id=$1 AND content_sha256 IS NULL",
            row["id"],
            digest,
        )
        updated += 1
    return updated


async def upload(
    pool: asyncpg.Pool, directory: Path, file: UploadFile, request_id: str
) -> tuple[UploadResult, bool]:
    recording_id, task_id = uuid4(), uuid4()
    log.info("event=upload_started request_id=%s", request_id)
    try:
        name, target, size, digest = await run_in_threadpool(
            storage.save_audio, directory, recording_id, file.filename or "", file.file
        )
    except OSError as exc:
        log.error("event=storage_failed recording_id=%s errno=%s", recording_id, exc.errno)
        raise APIError(500, "FILE_WRITE_FAILED", "录音保存失败。") from exc
    log.info("event=audio_saved request_id=%s size_bytes=%d", request_id, size)

    committing = False
    try:
        async with pool.acquire(timeout=5) as conn, conn.transaction(isolation="read_committed"):
            match = await store.lock_matching_upload(conn, digest)
            if match is not None:
                if match["deleting_at"] is not None:
                    raise APIError(409, "RECORDING_DELETING", "相同录音正在删除，请稍后重试。")
                original = storage.resolve_audio_path(directory, match["storage_key"])
                if original is None:
                    raise APIError(500, "FILE_WRITE_FAILED", "录音存储路径无效。")
                latest = await store.latest_upload_task(conn, match["id"])
                try:
                    await run_in_threadpool(storage.reuse_audio, target, original)
                except OSError as exc:
                    raise APIError(500, "FILE_WRITE_FAILED", "录音文件整理失败。") from exc
                log.info(
                    "event=upload_replayed request_id=%s recording_id=%s task_id=%s status=%s",
                    request_id,
                    match["id"],
                    latest["task_id"],
                    latest["status"],
                )
                return UploadResult(recording_id=match["id"], **latest), True
            await store.create_recording(conn, recording_id, task_id, name, target.name, size, digest)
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
                return UploadResult(recording_id=recording_id, task_id=task_id), False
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
    return UploadResult(recording_id=recording_id, task_id=task_id), False
