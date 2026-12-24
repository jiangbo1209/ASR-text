from uuid import uuid4

import httpx
import pytest_asyncio

from backend.app.config import Settings
from backend.app.server import create_app
from backend.app.services import store


@pytest_asyncio.fixture
async def pool():
    """每个用例只写随机命名的独立 schema，退出时只删除该 schema。"""
    schema = "test_" + uuid4().hex
    pool = await store.create_pool(Settings(), schema=schema)
    try:
        await pool.execute(f"CREATE SCHEMA {schema}")
        await store.initialize(pool)
        yield pool
    finally:
        await pool.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await pool.close()


@pytest_asyncio.fixture
async def client(pool, tmp_path):
    app = create_app()
    app.state.pool = pool
    app.state.audio_dir = tmp_path
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
