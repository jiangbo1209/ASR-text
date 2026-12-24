from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio

from backend.app.config import MAX_FILE_BYTES
from backend.app.server import create_app

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def client(pool, tmp_path):
    app = create_app()
    app.state.pool = pool
    app.state.audio_dir = tmp_path
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    err = response.json()["error"]
    assert err["code"] == code
    assert response.headers["X-Request-ID"] == err["request_id"]


async def assert_empty(pool, directory):
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 0
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 0
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("suffix", ["WAV", "mp3", "m4a", "aac"])
async def test_upload_and_query(client, pool, tmp_path, suffix):
    resp = await client.post("/v1/recordings", files={"file": (f"../demo.{suffix}", b"test")})
    assert resp.status_code == 202, resp.text
    info = resp.json()
    assert info["status"] == "pending"
    row = await pool.fetchrow("SELECT * FROM recordings WHERE id=$1", UUID(info["recording_id"]))
    assert row["original_name"] == f"demo.{suffix}"
    assert row["storage_key"] == f"{info['recording_id']}.{suffix.lower()}"
    assert row["size_bytes"] == 4
    assert (tmp_path / row["storage_key"]).read_bytes() == b"test"

    task = await client.get("/v1/tasks/" + info["task_id"])
    assert task.status_code == 200
    assert task.json().items() >= info.items()
    assert task.json()["attempt_no"] == 1 and task.json()["error"] is None


@pytest.mark.parametrize(
    ("files", "code"),
    [
        ({}, "FILE_REQUIRED"),
        ({"file": ("empty.wav", b"")}, "FILE_REQUIRED"),
        ({"file": ("a", b"x")}, "INVALID_EXTENSION"),
        ({"file": ("a.flac", b"x")}, "INVALID_EXTENSION"),
        ({"file": ("a.wav.exe", b"x")}, "INVALID_EXTENSION"),
    ],
)
async def test_invalid_upload(client, pool, tmp_path, files, code):
    response = await client.post("/v1/recordings", files=files)
    assert_error(response, 400, code)
    await assert_empty(pool, tmp_path)


@pytest.mark.parametrize("delta", [-1, 0, 1])
async def test_limit(client, pool, tmp_path, delta):
    size = MAX_FILE_BYTES + delta
    response = await client.post("/v1/recordings", files={"file": ("a.wav", b"x" * size)})
    if delta > 0:
        assert_error(response, 413, "FILE_TOO_LARGE")
        await assert_empty(pool, tmp_path)
    else:
        assert response.status_code == 202
        assert await pool.fetchval("SELECT size_bytes FROM recordings") == size
        assert next(tmp_path.iterdir()).stat().st_size == size


async def test_rollback_second_insert(client, pool, tmp_path):
    await pool.execute("ALTER TABLE tasks ADD CONSTRAINT simulated_failure CHECK (false)")
    resp = await client.post("/v1/recordings", files={"file": ("a.mp3", b"test")})
    assert_error(resp, 500, "INTERNAL_ERROR")
    await assert_empty(pool, tmp_path)


async def test_disk_failure(client, pool, tmp_path):
    tmp_path.rmdir()
    response = await client.post("/v1/recordings", files={"file": ("a.aac", b"data")})
    assert_error(response, 500, "FILE_WRITE_FAILED")
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 0


async def test_task_errors(client):
    assert_error(await client.get("/v1/tasks/not-a-uuid"), 400, "INVALID_ID")
    assert_error(await client.get(f"/v1/tasks/{uuid4()}"), 404, "TASK_NOT_FOUND")
