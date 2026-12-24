import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

from backend.app import cli

ROOT = Path(__file__).resolve().parents[1]

UPLOAD_RESULT = {
    "recording_id": "11111111-1111-4111-8111-111111111111",
    "task_id": "22222222-2222-4222-8222-222222222222",
    "status": "pending",
}

DETAIL = {
    "recording_id": "11111111-1111-4111-8111-111111111111",
    "original_name": "meeting.wav",
    "size_bytes": 11,
    "created_at": "2026-12-24T02:00:00Z",
    "latest_task": {
        "task_id": "22222222-2222-4222-8222-222222222222",
        "attempt_no": 1,
        "status": "done",
    },
    "transcript": "今天确认周五发布录音接口。",
    "result": {
        "summary": "团队计划周五发布录音接口。",
        "key_points": ["周五发布录音接口"],
        "todos": ["小林周四前补齐上传边界测试"],
    },
}

FAILED_TASK = {
    "task_id": "22222222-2222-4222-8222-222222222222",
    "recording_id": "11111111-1111-4111-8111-111111111111",
    "attempt_no": 1,
    "status": "failed",
    "error": {
        "stage": "transcribing",
        "code": "ASR_MOCK_FAILED",
        "message": "模拟转写失败，可重试。",
    },
    "created_at": "2026-12-24T02:00:00Z",
    "updated_at": "2026-12-24T02:00:05Z",
}


def make_client(handler):
    return httpx.Client(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
    )


def write_audio(tmp_path):
    path = tmp_path / "meeting.wav"
    path.write_bytes(b"audio-bytes")
    return path


def test_cli_upload_sends_multipart_and_supports_json(tmp_path, capsys):
    path = write_audio(tmp_path)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/v1/recordings"
        assert request.headers["content-type"].startswith("multipart/form-data")
        body = request.read()
        assert b'filename="meeting.wav"' in body
        assert b"audio-bytes" in body
        return httpx.Response(202, json=UPLOAD_RESULT)

    with make_client(handler) as client:
        assert cli.main(["upload", str(path)], client=client) == 0
        out = capsys.readouterr().out
        assert "recording_id: 11111111-1111-4111-8111-111111111111" in out
        assert "task_id: 22222222-2222-4222-8222-222222222222" in out
        assert "status: pending" in out

        assert cli.main(["upload", str(path), "--json"], client=client) == 0
        out = capsys.readouterr().out
        assert json.loads(out) == UPLOAD_RESULT
    assert len(requests) == 2


def test_cli_process_polls_until_done_and_prints_result(tmp_path, capsys):
    path = write_audio(tmp_path)
    task_statuses = ["pending", "transcribing", "done"]
    task_polls = []

    def task_payload(status):
        payload = {
            "task_id": UPLOAD_RESULT["task_id"],
            "recording_id": UPLOAD_RESULT["recording_id"],
            "attempt_no": 1,
            "status": status,
            "error": None,
            "created_at": "2026-12-24T02:00:00Z",
            "updated_at": "2026-12-24T02:00:01Z",
        }
        if status == "done":
            payload["updated_at"] = "2026-12-24T02:00:08Z"
        return payload

    def handler(request):
        if request.method == "POST" and request.url.path == "/v1/recordings":
            return httpx.Response(202, json=UPLOAD_RESULT)
        if request.method == "GET" and request.url.path.startswith("/v1/tasks/"):
            status = task_statuses[min(len(task_polls), len(task_statuses) - 1)]
            task_polls.append(status)
            return httpx.Response(200, json=task_payload(status))
        if request.method == "GET" and request.url.path.endswith(UPLOAD_RESULT["recording_id"]):
            return httpx.Response(200, json=DETAIL)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with make_client(handler) as client:
        code = cli.main(
            ["process", str(path), "--poll-interval", "0.001", "--wait-timeout", "5"],
            client=client,
        )
    captured = capsys.readouterr()
    assert code == 0
    assert task_polls == ["pending", "transcribing", "done"]
    assert "转写: 今天确认周五发布录音接口。" in captured.out
    assert "摘要: 团队计划周五发布录音接口。" in captured.out
    assert "  - 周五发布录音接口" in captured.out
    assert "  - 小林周四前补齐上传边界测试" in captured.out
    assert "状态: pending" in captured.err
    assert "状态: done" in captured.err
    assert UPLOAD_RESULT["task_id"] in captured.err


def test_cli_process_failed_task_returns_nonzero_and_json(tmp_path, capsys):
    path = write_audio(tmp_path)

    def handler(request):
        if request.method == "POST" and request.url.path == "/v1/recordings":
            return httpx.Response(202, json=UPLOAD_RESULT)
        if request.method == "GET" and request.url.path.startswith("/v1/tasks/"):
            return httpx.Response(200, json=FAILED_TASK)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with make_client(handler) as client:
        code = cli.main(["process", str(path), "--poll-interval", "0.001"], client=client)
    captured = capsys.readouterr()
    assert code == 1
    assert "错误码: ASR_MOCK_FAILED" in captured.out
    assert "处理失败" in captured.err
    assert "asr retry 22222222-2222-4222-8222-222222222222 --wait" in captured.err

    with make_client(handler) as client:
        code = cli.main(
            ["process", str(path), "--json", "--poll-interval", "0.001"],
            client=client,
        )
    captured = capsys.readouterr()
    assert code == 1
    payload = json.loads(captured.out)
    assert payload["status"] == "failed"
    assert payload["task"] == FAILED_TASK
    assert "recording" not in payload


def test_cli_retry_conflict_and_wait(capsys):
    old_task = "22222222-2222-4222-8222-222222222222"
    new_task = "33333333-3333-4333-8333-333333333333"
    recording_id = UPLOAD_RESULT["recording_id"]

    def conflict_handler(request):
        assert request.method == "POST"
        assert request.url.path == f"/v1/tasks/{old_task}/retry"
        return httpx.Response(
            409,
            json={
                "error": {
                    "code": "TASK_ALREADY_RETRIED",
                    "message": "该失败任务已有后续任务，请查询新的任务。",
                    "request_id": "req-1",
                    "details": {"task_id": new_task},
                }
            },
        )

    with make_client(conflict_handler) as client:
        assert cli.main(["retry", old_task], client=client) == 1
    captured = capsys.readouterr()
    assert "HTTP 409 TASK_ALREADY_RETRIED" in captured.err
    assert new_task in captured.err

    retry_result = {
        "recording_id": recording_id,
        "task_id": new_task,
        "retry_of": old_task,
        "status": "pending",
    }
    done_task = {
        "task_id": new_task,
        "recording_id": recording_id,
        "attempt_no": 2,
        "status": "done",
        "error": None,
        "created_at": "2026-12-24T02:01:00Z",
        "updated_at": "2026-12-24T02:01:10Z",
    }

    def wait_handler(request):
        if request.method == "POST":
            return httpx.Response(202, json=retry_result)
        if request.method == "GET" and request.url.path == f"/v1/tasks/{new_task}":
            return httpx.Response(200, json=done_task)
        if request.method == "GET" and request.url.path == f"/v1/recordings/{recording_id}":
            return httpx.Response(200, json=DETAIL)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with make_client(wait_handler) as client:
        code = cli.main(
            ["retry", old_task, "--wait", "--poll-interval", "0.001"],
            client=client,
        )
    captured = capsys.readouterr()
    assert code == 0
    assert f"task_id={new_task}" in captured.err
    assert "摘要: 团队计划周五发布录音接口。" in captured.out


def test_cli_list_show_task_delete_and_errors(tmp_path, capsys):
    path = write_audio(tmp_path)
    recording_id = UPLOAD_RESULT["recording_id"]
    task_id = UPLOAD_RESULT["task_id"]
    calls = []

    listing = {
        "page": 2,
        "page_size": 5,
        "total": 6,
        "items": [
            {
                "recording_id": recording_id,
                "original_name": "meeting.wav",
                "size_bytes": 11,
                "created_at": "2026-12-24T02:00:00Z",
                "latest_task": {
                    "task_id": task_id,
                    "attempt_no": 1,
                    "status": "failed",
                },
            }
        ],
    }

    def handler(request):
        calls.append((request.method, request.url.path, dict(request.url.params)))
        if request.method == "GET" and request.url.path == "/v1/recordings":
            assert request.url.params["page"] == "2"
            assert request.url.params["page_size"] == "5"
            return httpx.Response(200, json=listing)
        if request.method == "GET" and request.url.path == f"/v1/recordings/{recording_id}":
            return httpx.Response(200, json=DETAIL)
        if request.method == "GET" and request.url.path == f"/v1/tasks/{task_id}":
            return httpx.Response(200, json=FAILED_TASK)
        if request.method == "DELETE" and request.url.path == f"/v1/recordings/{recording_id}":
            return httpx.Response(204)
        if request.method == "POST" and request.url.path == "/v1/recordings":
            body = request.read()
            assert b"audio-bytes" in body
            return httpx.Response(
                503,
                json={
                    "error": {
                        "code": "DB_UNAVAILABLE",
                        "message": "数据库暂不可用。",
                        "request_id": "req-err",
                        "details": {},
                    }
                },
            )
        if request.method == "GET" and request.url.path == "/v1/tasks/bad":
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "INVALID_ID",
                        "message": "任务 ID 必须为 UUID。",
                        "request_id": "req-bad",
                        "details": {},
                    }
                },
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with make_client(handler) as client:
        assert cli.main(["list", "--page", "2", "--page-size", "5"], client=client) == 0
        out = capsys.readouterr().out
        assert "总计 6 条录音，第 2 页，每页 5 条" in out
        assert f"{recording_id}  meeting.wav  11 bytes" in out
        assert f"latest_task={task_id}#1(failed)" in out

        assert (
            cli.main(
                ["list", "--page", "2", "--page-size", "5", "--json"],
                client=client,
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out) == listing

        assert cli.main(["show", recording_id], client=client) == 0
        out = capsys.readouterr().out
        assert "转写: 今天确认周五发布录音接口。" in out
        assert "摘要: 团队计划周五发布录音接口。" in out

        assert cli.main(["task", task_id], client=client) == 0
        out = capsys.readouterr().out
        assert "状态: failed" in out
        assert "错误码: ASR_MOCK_FAILED" in out

        assert cli.main(["delete", recording_id], client=client) == 0
        assert f"已删除录音：{recording_id}" in capsys.readouterr().out

        assert cli.main(["delete", recording_id, "--json"], client=client) == 0
        assert json.loads(capsys.readouterr().out) == {
            "deleted": True,
            "recording_id": recording_id,
        }

        assert cli.main(["upload", str(path)], client=client) == 1
        assert "HTTP 503 DB_UNAVAILABLE" in capsys.readouterr().err

        assert cli.main(["task", "bad"], client=client) == 1
        assert "HTTP 400 INVALID_ID" in capsys.readouterr().err
    assert len(calls) == 8


def test_cli_missing_file_network_error_and_base_url(tmp_path, capsys, monkeypatch):
    missing = tmp_path / "missing.wav"

    def should_not_call(request):
        raise AssertionError("missing file should not send request")

    with make_client(should_not_call) as client:
        assert cli.main(["process", str(missing)], client=client) == 1
    assert "文件不存在" in capsys.readouterr().err

    path = write_audio(tmp_path)

    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with make_client(refuse) as client:
        assert cli.main(["upload", str(path)], client=client) == 1
    err = capsys.readouterr().err
    assert "无法访问 ASR 服务" in err
    assert "ASR_BASE_URL" in err

    monkeypatch.delenv("ASR_BASE_URL", raising=False)
    assert cli._resolve_base_url(None) == "http://127.0.0.1:8000"
    assert cli._resolve_base_url("127.0.0.1:9000/") == "http://127.0.0.1:9000"
    monkeypatch.setenv("ASR_BASE_URL", "https://example.test/")
    assert cli._resolve_base_url(None) == "https://example.test"
    assert cli._resolve_base_url("http://override.test") == "http://override.test"


def test_repo_asr_launcher_runs_cli_and_preserves_working_directory(tmp_path):
    env = {**os.environ, "ASR_PYTHON": sys.executable}
    launcher = str(ROOT / "asr")

    helped = subprocess.run(
        [launcher, "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert helped.returncode == 0, helped.stderr
    assert "usage: asr" in helped.stdout
    assert "process" in helped.stdout

    missing = subprocess.run(
        [launcher, "process", "missing.wav"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 1
    assert "文件不存在：missing.wav" in missing.stderr
