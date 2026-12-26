import json
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio

from backend.app.config import MAX_FILE_BYTES
from backend.app.server import create_app
from backend.app.services import store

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


async def test_root_opens_swagger_without_adding_business_endpoint(client):
    response = await client.get("/", follow_redirects=True)
    assert response.url.path == "/docs"
    assert response.status_code == 200 and "SwaggerUIBundle" in response.text
    assert "/" not in (await client.get("/openapi.json")).json()["paths"]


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


async def create_recording_record(pool, directory, name="detail.wav", size=4):
    recording_id, task_id = uuid4(), uuid4()
    storage_key = f"{recording_id}.wav"
    (directory / storage_key).write_bytes(b"x" * size)
    async with pool.acquire() as conn, conn.transaction():
        await store.create_recording(conn, recording_id, task_id, name, storage_key, size)
    return recording_id, task_id


async def test_recording_detail_five_states(client, pool, tmp_path):
    summary = {
        "summary": "团队计划周五发布录音接口。",
        "key_points": ["周五发布录音接口", "暂不开发前端页面"],
        "todos": ["小林周四前补齐上传边界测试"],
    }
    transcript = "今天确认周五发布录音接口。"

    recording_id, task_id = await create_recording_record(pool, tmp_path, "pending.wav")
    response = await client.get(f"/v1/recordings/{recording_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["recording_id"] == str(recording_id)
    assert body["original_name"] == "pending.wav"
    assert body["size_bytes"] == 4
    assert body["created_at"]
    assert body["latest_task"] == {
        "task_id": str(task_id),
        "attempt_no": 1,
        "status": "pending",
    }
    assert body["transcript"] is None and body["result"] is None

    await pool.execute(
        """UPDATE tasks SET status='transcribing', claim_id=$2,
           started_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
        uuid4(),
    )
    body = (await client.get(f"/v1/recordings/{recording_id}")).json()
    assert body["latest_task"]["status"] == "transcribing"
    assert body["transcript"] is None and body["result"] is None
    task_body = (await client.get(f"/v1/tasks/{task_id}")).json()
    assert task_body["status"] == "transcribing" and task_body["error"] is None

    await pool.execute(
        """UPDATE tasks SET status='summarizing', transcript=$2,
           updated_at=now() WHERE id=$1""",
        task_id,
        transcript,
    )
    body = (await client.get(f"/v1/recordings/{recording_id}")).json()
    assert body["latest_task"]["status"] == "summarizing"
    assert body["transcript"] is None and body["result"] is None

    await pool.execute(
        """UPDATE tasks SET status='failed', failed_stage='summarizing',
           error_code='LLM_TIMEOUT', error_message='摘要生成超时，可重试。',
           finished_at=now(), updated_at=now(), claim_id=NULL WHERE id=$1""",
        task_id,
    )
    body = (await client.get(f"/v1/recordings/{recording_id}")).json()
    assert body["latest_task"]["status"] == "failed"
    assert body["transcript"] is None and body["result"] is None
    task_body = (await client.get(f"/v1/tasks/{task_id}")).json()
    assert task_body["status"] == "failed"
    assert task_body["error"] == {
        "stage": "summarizing",
        "code": "LLM_TIMEOUT",
        "message": "摘要生成超时，可重试。",
    }

    await pool.execute(
        """UPDATE tasks SET status='done', transcript=$2, summary_json=$3::jsonb,
           failed_stage=NULL, error_code=NULL, error_message=NULL,
           finished_at=now(), updated_at=now() WHERE id=$1""",
        task_id,
        transcript,
        json.dumps(summary, ensure_ascii=False),
    )
    body = (await client.get(f"/v1/recordings/{recording_id}")).json()
    assert body["latest_task"]["status"] == "done"
    assert body["transcript"] == transcript
    assert body["result"] == summary
    task_body = (await client.get(f"/v1/tasks/{task_id}")).json()
    assert task_body["status"] == "done" and task_body["error"] is None


async def test_recording_detail_uses_latest_attempt(client, pool, tmp_path):
    summary = {
        "summary": "重试后成功。",
        "key_points": ["完成重试"],
        "todos": [],
    }
    recording_id, first_task = await create_recording_record(pool, tmp_path)
    await pool.execute(
        """UPDATE tasks SET status='failed', failed_stage='summarizing',
           transcript='第一次转写', error_code='LLM_INVALID_JSON',
           error_message='摘要结果不是有效的 JSON。',
           finished_at=now(), updated_at=now() WHERE id=$1""",
        first_task,
    )
    second_task = uuid4()
    await pool.execute(
        """INSERT INTO tasks (id, recording_id, attempt_no, retry_of, status,
               transcript, summary_json, started_at, finished_at, updated_at)
           VALUES ($1, $2, 2, $3, 'done', $4, $5::jsonb, now(), now(), now())""",
        second_task,
        recording_id,
        first_task,
        "第二次转写",
        json.dumps(summary, ensure_ascii=False),
    )

    body = (await client.get(f"/v1/recordings/{recording_id}")).json()
    assert body["latest_task"] == {
        "task_id": str(second_task),
        "attempt_no": 2,
        "status": "done",
    }
    assert body["transcript"] == "第二次转写"
    assert body["result"] == summary

    old = await client.get(f"/v1/tasks/{first_task}")
    assert old.status_code == 200
    assert old.json()["status"] == "failed"
    assert old.json()["error"]["code"] == "LLM_INVALID_JSON"


async def test_recording_detail_errors(client, pool, tmp_path):
    assert_error(await client.get("/v1/recordings/not-a-uuid"), 400, "INVALID_ID")
    assert_error(
        await client.get(f"/v1/recordings/{uuid4()}"), 404, "RECORDING_NOT_FOUND"
    )
    recording_id, task_id = await create_recording_record(pool, tmp_path)
    await pool.execute(
        "UPDATE recordings SET deleting_at=now() WHERE id=$1", recording_id
    )
    assert_error(
        await client.get(f"/v1/recordings/{recording_id}"),
        404,
        "RECORDING_NOT_FOUND",
    )
    assert_error(await client.get(f"/v1/tasks/{task_id}"), 404, "TASK_NOT_FOUND")
