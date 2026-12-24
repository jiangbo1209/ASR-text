import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.config import Settings
from backend.app.services import store
from backend.app.services.asr import MockASR
from backend.app.services.pipeline import WorkerPool

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    pool = await store.create_pool(settings)
    workers = None
    try:
        await store.initialize(pool)
        audio_dir = settings.audio_dir.resolve()
        app.state.pool = pool
        app.state.audio_dir = audio_dir
        recovered = await store.recover_claims(pool)
        if recovered:
            log.info("event=claims_recovered count=%d", recovered)
        asr = MockASR()
        workers = WorkerPool(
            pool=pool,
            audio_dir=audio_dir,
            asr=asr,
            concurrency=settings.worker_concurrency,
            poll_seconds=settings.worker_poll_seconds,
        )
        app.state.asr = asr
        app.state.workers = workers
        await workers.start()
        yield
    finally:
        if workers is not None:
            await workers.stop()
        await pool.close()
