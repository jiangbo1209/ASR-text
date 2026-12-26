import json

import httpx

from backend.app import cli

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


def run_session(monkeypatch, handler, lines, options=()):
    commands = iter(lines)

    def read_line(prompt):
        line = next(commands, None)
        if line is None:
            raise EOFError
        return line

    monkeypatch.setattr("builtins.input", read_line)
    with make_client(handler) as client:
        assert cli.main(options, client=client) == 0


def test_shell_default_drag_drop_and_result(tmp_path, monkeypatch, capsys):
    audio = tmp_path / "团队 例会 (1).M4A"
    audio.write_bytes(b"demo-audio")
    statuses = iter(["pending", "transcribing", "summarizing", "done"])
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)

    def handler(request):
        if request.method == "POST":
            assert request.url.path == "/v1/recordings"
            assert b"demo-audio" in request.read()
            return httpx.Response(202, json=UPLOAD_RESULT)
        if request.url.path == "/v1/tasks/" + UPLOAD_RESULT["task_id"]:
            return httpx.Response(200, json={**UPLOAD_RESULT, "status": next(statuses)})
        if request.url.path.endswith("/summary/stream"):
            return httpx.Response(404)  # 旧版本 API 继续使用轮询
        assert request.url.path == "/v1/recordings/" + DETAIL["recording_id"]
        return httpx.Response(200, json=DETAIL)

    escaped = str(audio).replace(" ", r"\ ").replace("(", r"\(").replace(")", r"\)")
    run_session(monkeypatch, handler, [escaped + " ", "/help", "/quit"])
    out = capsys.readouterr().out
    assert audio.name in out and "排队中" in out and "正在转写" in out and "正在生成摘要" in out
    assert DETAIL["transcript"] in out
    assert DETAIL["result"]["summary"] in out
    assert "• 周五发布录音接口" in out and "[ ] 小林周四前" in out
    assert "/watch [任务 ID]" in out


def test_shell_directory_order_skip_invalid_and_continue(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "会议 文件夹"
    folder.mkdir()
    for name in ["b.mp3", "A.WAV", "c.aac", ".private.wav", "notes.txt"]:
        (folder / name).write_bytes(name.encode())
    (folder / "empty.wav").touch()
    (folder / "child").mkdir()
    (folder / "child" / "skip.wav").write_bytes(b"nested")
    (folder / "link.wav").symlink_to(folder / "A.WAV")
    seen = []

    def handler(request):
        if request.method == "POST":
            seen.append(request.read().split(b'filename="')[1].split(b'"')[0])
            if len(seen) == 1:
                raise httpx.ConnectError("offline", request=request)
            return httpx.Response(202, json=UPLOAD_RESULT)
        if "/tasks/" in request.url.path:
            task = FAILED_TASK if len(seen) == 2 else {**UPLOAD_RESULT, "status": "done"}
            return httpx.Response(200, json=task)
        return httpx.Response(200, json=DETAIL)

    run_session(monkeypatch, handler, [f'"{folder}"', "exit"], ["shell"])
    out = capsys.readouterr().out
    assert seen == [b"A.WAV", b"b.mp3", b"c.aac"]
    assert "offline" in out and "ASR_MOCK_FAILED" in out and "已跳过" in out
    assert "共 4 个文件，成功 1" in out


def test_shell_retry_and_watch_without_reupload(tmp_path, monkeypatch, capsys):
    path = write_audio(tmp_path)
    new_id = "33333333-3333-4333-8333-333333333333"
    posted = []

    def handler(request):
        if request.method == "POST":
            posted.append(request.url.path)
            if request.url.path.endswith("/retry"):
                return httpx.Response(202, json={**UPLOAD_RESULT, "task_id": new_id})
            return httpx.Response(202, json=UPLOAD_RESULT)
        if request.url.path.endswith(UPLOAD_RESULT["task_id"]):
            return httpx.Response(200, json=FAILED_TASK)
        if request.url.path.endswith(new_id):
            return httpx.Response(200, json={**UPLOAD_RESULT, "task_id": new_id, "status": "done"})
        return httpx.Response(200, json=DETAIL)

    run_session(monkeypatch, handler, [str(path), "/retry", "/watch", "q"])
    out = capsys.readouterr().out
    assert posted == ["/v1/recordings", f"/v1/tasks/{UPLOAD_RESULT['task_id']}/retry"]
    assert "ASR_MOCK_FAILED" in out and out.count(DETAIL["transcript"]) == 2


def test_shell_invalid_paths_and_eof(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "empty").mkdir()
    (tmp_path / "x.txt").write_text("hello")
    with (tmp_path / "big.wav").open("wb") as f:
        f.truncate(50 * 1024 * 1024 + 1)

    def reject(request):
        raise AssertionError("invalid input should stay local")

    run_session(
        monkeypatch, reject, ["", "/watch", "/retry bad", "none", "x.txt", "empty", "big.wav"]
    )
    out = capsys.readouterr().out
    for hint in ["尚无任务", "有效的任务 ID", "找不到文件", "仅支持", "没有可处理", "超过 50 MiB"]:
        assert hint in out


def test_shell_interrupt_batch_and_resume(tmp_path, monkeypatch, capsys):
    write_audio(tmp_path)
    (tmp_path / "other.wav").write_bytes(b"second")
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.method == "POST":
            return httpx.Response(202, json=UPLOAD_RESULT)
        if len(calls) == 2:
            raise KeyboardInterrupt
        if "/tasks/" in request.url.path:
            return httpx.Response(200, json={**UPLOAD_RESULT, "status": "done"})
        return httpx.Response(200, json=DETAIL)

    run_session(monkeypatch, handler, [str(tmp_path), "/watch", "q"])
    assert calls.count("/v1/recordings") == 1
    out = capsys.readouterr().out
    assert "已停止等待" in out and DETAIL["transcript"] in out


def test_shell_stream_preview_then_validated_result(tmp_path, monkeypatch, capsys):
    path = write_audio(tmp_path)
    statuses = iter(["pending", "done"])

    def handler(request):
        if request.method == "POST":
            return httpx.Response(202, json=UPLOAD_RESULT)
        if "/tasks/" in request.url.path:
            return httpx.Response(200, json={**UPLOAD_RESULT, "status": next(statuses)})
        if request.url.path.endswith("/summary/stream"):
            events = [
                ("status", {"status": "summarizing"}),
                ("delta", {"delta": '{"summary":"今天'}),
                ("delta", {"delta": '开会","key_points":[],"todos":[]}'}),
                ("done", {"status": "done"}),
            ]
            text = "".join(
                f"event: {kind}\ndata: " + json.dumps({"task_id": UPLOAD_RESULT["task_id"], **obj}) + "\n\n"
                for kind, obj in events
            )
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=DETAIL)

    run_session(monkeypatch, handler, [str(path), "q"])
    output = capsys.readouterr().out
    assert "摘要预览  今天开会" in output
    assert DETAIL["result"]["summary"] in output and "key_points" not in output


def test_shell_stream_resets_preview_on_auto_retry(tmp_path, monkeypatch, capsys):
    path = write_audio(tmp_path)
    statuses = iter(["pending", "done"])

    def handler(request):
        if request.method == "POST":
            return httpx.Response(202, json=UPLOAD_RESULT)
        if "/tasks/" in request.url.path:
            return httpx.Response(200, json={**UPLOAD_RESULT, "status": next(statuses)})
        if request.url.path.endswith("/summary/stream"):
            events = [
                ("status", {"status": "summarizing"}),
                ("delta", {"delta": '{"summary":"旧片段'}),
                ("retry", {"status": "summarizing", "auto_retry_count": 1}),
                ("delta", {"delta": '{"summary":"新片段","key_points":[],"todos":[]}'}),
                ("done", {"status": "done"}),
            ]
            text = "".join(
                f"event: {kind}\ndata: " + json.dumps({"task_id": UPLOAD_RESULT["task_id"], **obj}) + "\n\n"
                for kind, obj in events
            )
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=DETAIL)

    run_session(monkeypatch, handler, [str(path), "q"])
    output = capsys.readouterr().out
    assert "摘要预览  旧片段\n" in output
    assert "摘要预览  新片段" in output
    assert "旧片段新片段" not in output
    assert DETAIL["result"]["summary"] in output


def test_cli_upload_replay_keeps_json_clean(tmp_path, capsys):
    path = write_audio(tmp_path)
    result = {**UPLOAD_RESULT, "status": "done"}

    def handler(request):
        return httpx.Response(200, json=result, headers={"Idempotency-Replayed": "true"})

    with make_client(handler) as client:
        assert cli.main(["upload", str(path), "--json"], client=client) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == result
    assert "复用已有录音" in output.err
