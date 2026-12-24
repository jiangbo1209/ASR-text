from fastapi import FastAPI

from backend.app.startup import lifespan

app = FastAPI(title="录音转写与智能摘要 API", version="0.1.0", lifespan=lifespan)
