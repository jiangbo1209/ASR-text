from fastapi import FastAPI

from backend.app.errors import install_handlers
from backend.app.routers import recordings, tasks
from backend.app.services.summary_stream import SummaryStreams
from backend.app.startup import lifespan


def create_app() -> FastAPI:
    app = FastAPI(title="录音转写与智能摘要 API", version="0.1.0", lifespan=lifespan)
    app.state.streams = SummaryStreams()
    install_handlers(app)
    app.include_router(recordings.router, prefix="/v1")
    app.include_router(tasks.router, prefix="/v1")
    return app


app = create_app()
