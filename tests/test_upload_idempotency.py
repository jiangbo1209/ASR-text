import asyncio
import hashlib
from uuid import UUID, uuid4

import pytest

from backend.app.services import recordings, store

pytestmark = pytest.mark.asyncio


async def send(client, name="meeting.wav", content=b"same file"):
    return await client.post("/v1/recordings", files={"file": (name, content)})


async def test_parallel_renamed_uploads_are_one_operation(client, pool, tmp_path):
    content = b"x" * (1024 * 1024) + b"last byte"
    responses = await asyncio.gather(
        *(send(client, f"meeting-{n}.wav", content) for n in range(12))
    )
    assert sorted(r.status_code for r in responses) == [200] * 11 + [202]
    original = next(r for r in responses if r.status_code == 202)
    for response in responses:
        assert response.json() == original.json()
        assert (response.headers.get("Idempotency-Replayed") == "true") == (
            response.status_code == 200
        )
    row = await pool.fetchrow("SELECT * FROM recordings")
    assert await pool.fetchval("SELECT count(*) FROM recordings") == 1
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 1
    assert row["content_sha256"] == hashlib.sha256(content).digest()
    assert row["id"] == UUID(original.json()["recording_id"])
    assert list(tmp_path.iterdir()) == [tmp_path / row["storage_key"]]
    assert (tmp_path / row["storage_key"]).read_bytes() == content


async def test_same_name_different_content_and_invalid_extension(client, pool, tmp_path):
    first = await send(client, content=b"one")
    second = await send(client, content=b"two")
    assert first.status_code == second.status_code == 202
    assert first.json()["recording_id"] != second.json()["recording_id"]
    assert (await send(client, "bad.exe", b"one")).status_code == 400
    assert (await send(client, "renamed.MP3", b"one")).json() == first.json()
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 2
    assert len(list(tmp_path.iterdir())) == 2


async def test_replay_latest_attempt_in_all_stages(client, pool, tmp_path):
    original = (await send(client)).json()
    tid = UUID(original["task_id"])
    rid = UUID(original["recording_id"])
    claim = (await store.claim_task(pool))["claim_id"]
    assert (await send(client)).json() == {**original, "status": "transcribing"}
    assert await store.mark_failed(pool, rid, tid, claim, "transcribing", "TEST", "测试失败")
    assert (await send(client)).json() == {**original, "status": "failed"}
    retry = (await client.post(f"/v1/tasks/{tid}/retry")).json()
    tid = UUID(retry["task_id"])
    expected = {**original, "task_id": str(tid)}
    assert (await send(client)).json() == expected
    claim = (await store.claim_task(pool))["claim_id"]
    assert await store.mark_summarizing(pool, rid, tid, claim, "转写文本")
    assert (await send(client)).json() == {**expected, "status": "summarizing"}
    result = {"summary": "本次已完成。", "key_points": [], "todos": []}
    assert await store.mark_done(pool, rid, tid, claim, result)
    assert (await send(client)).json() == {**expected, "status": "done"}
    assert (await client.get(f"/v1/recordings/{rid}")).json()["result"] == result
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 2
    assert len(list(tmp_path.iterdir())) == 1


async def test_replay_delete_and_reupload(client, pool, tmp_path):
    original = (await send(client)).json()
    rid = UUID(original["recording_id"])
    await store.mark_recording_deleting(pool, rid)
    response = await send(client)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RECORDING_DELETING"
    assert len(list(tmp_path.iterdir())) == 1
    assert (await client.delete(f"/v1/recordings/{rid}")).status_code == 204
    assert not list(tmp_path.iterdir())
    fresh = await send(client)
    assert fresh.status_code == 202
    assert fresh.json()["recording_id"] != str(rid)
    assert fresh.json()["task_id"] != original["task_id"]


async def test_replay_repairs_missing_source_without_new_task(client, pool, tmp_path):
    original = (await send(client)).json()
    source = next(tmp_path.iterdir())
    source.unlink()
    assert (await send(client, "renamed.wav")).json() == original
    assert source.read_bytes() == b"same file"
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 1


async def test_upgrade_preserves_historical_duplicates_and_prefers_newest(client, pool, tmp_path):
    await pool.execute("ALTER TABLE recordings DROP COLUMN content_sha256")
    ids = []
    for n in range(2):
        rid, tid = uuid4(), uuid4()
        ids.append(rid)
        key = f"{rid}.wav"
        (tmp_path / key).write_bytes(b"same file")
        await pool.execute(
            """INSERT INTO recordings (id,original_name,storage_key,size_bytes,created_at)
               VALUES ($1,'meeting.wav',$2,9,to_timestamp($3))""",
            rid,
            key,
            float(n + 1),
        )
        await pool.execute("INSERT INTO tasks (id,recording_id) VALUES ($1,$2)", tid, rid)
    await store.initialize(pool)
    assert await recordings.backfill_upload_hashes(pool, tmp_path) == 2
    await store.initialize(pool)
    assert await recordings.backfill_upload_hashes(pool, tmp_path) == 0
    hit = await send(client)
    assert hit.status_code == 200
    assert hit.json()["recording_id"] == str(ids[1])
    assert await pool.fetchval("SELECT count(*) FROM tasks") == 2
    assert len(list(tmp_path.iterdir())) == 2
    await client.delete(f"/v1/recordings/{ids[1]}")
    assert (await send(client)).json()["recording_id"] == str(ids[0])
