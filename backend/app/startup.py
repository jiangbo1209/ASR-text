from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.config import Settings
from backend.app.services import store


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    pool = await store.create_pool(settings)
    try:
        await store.initialize(pool)
        app.state.pool = pool
        app.state.audio_dir = settings.audio_dir.resolve()
        yield
    finally:
        await pool.close()
