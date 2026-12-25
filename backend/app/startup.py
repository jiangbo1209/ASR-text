import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.config import Settings
from backend.app.services import store
from backend.app.services.asr import create_asr
from backend.app.services.llm import SummaryClient
from backend.app.services.pipeline import WorkerPool
from backend.app.services.recordings import backfill_upload_hashes, cleanup_pending_deletions

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    pool = await store.create_pool(settings)
    workers = None
    llm = None
    try:
        await store.initialize(pool)
        audio_dir = settings.audio_dir.resolve()
        app.state.pool = pool
        app.state.audio_dir = audio_dir
        cleaned, cleanup_failed = await cleanup_pending_deletions(pool, audio_dir)
        if cleaned or cleanup_failed:
            log.info(
                "event=deletions_recovered cleaned=%d failed=%d",
                cleaned,
                cleanup_failed,
            )
        indexed = await backfill_upload_hashes(pool, audio_dir)
        if indexed:
            log.info("event=upload_hashes_indexed count=%d", indexed)
        recovered = await store.recover_claims(pool)
        if recovered:
            log.info("event=claims_recovered count=%d", recovered)
        if not settings.llm_configured:
            log.warning(
                "event=llm_not_configured message=请设置 LLM_BASE_URL、LLM_MODEL 和 LLM_API_KEY；"
                "未配置时任务会在摘要阶段失败。"
            )
        else:
            log.info(
                "event=llm_configured model=%s timeout_seconds=%s",
                settings.llm_model.strip(),
                settings.llm_timeout_seconds,
            )
        asr = create_asr(settings)
        if settings.asr_backend == "mock":
            log.info("event=asr_configured backend=mock failure_rate=0.20")
        elif settings.asr_backend == "bailian_realtime":
            if not settings.asr_api_key.get_secret_value().strip():
                log.warning("event=asr_not_configured 请填写百炼 ASR_API_KEY 并重启 API。")
            else:
                log.info(
                    "event=asr_configured backend=bailian_realtime model=%s language=%s",
                    settings.asr_model,
                    settings.asr_language or "auto",
                )
        else:
            log.info(
                "event=asr_configured backend=%s model=%s device=%s compute_type=%s language=%s",
                settings.asr_backend,
                settings.asr_model,
                settings.asr_device,
                settings.asr_compute_type,
                settings.asr_language or "auto",
            )
        llm = SummaryClient.from_settings(settings)
        workers = WorkerPool(
            pool=pool,
            audio_dir=audio_dir,
            asr=asr,
            llm=llm,
            streams=app.state.streams,
            concurrency=settings.worker_concurrency,
            poll_seconds=settings.worker_poll_seconds,
        )
        app.state.asr = asr
        app.state.llm = llm
        app.state.workers = workers
        await workers.start()
        yield
    finally:
        if workers is not None:
            await workers.stop()
        if llm is not None:
            await llm.aclose()
        await pool.close()
