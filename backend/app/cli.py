import argparse
import json
import mimetypes
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from backend.app import terminal

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
TERMINAL_STATUSES = {"done", "failed"}


class CliError(Exception):
    """面向用户的命令行错误，统一在 main 中转成退出码和中文提示。"""


SESSION_ERRORS = (CliError, httpx.HTTPError, OSError, ValueError, KeyError, TypeError)


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("需要填写正数") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("需要大于 0")
    return number


def _resolve_base_url(value: str | None) -> str:
    configured = value or os.environ.get("ASR_BASE_URL") or DEFAULT_BASE_URL
    configured = configured.strip().rstrip("/")
    if "://" not in configured:
        configured = f"http://{configured}"
    return configured


def _raise_for_status(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    try:
        payload = response.json()
    except ValueError:
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        text = (
            f"HTTP {response.status_code} {error.get('code', 'HTTP_ERROR')}: "
            f"{error.get('message') or '请求失败'}"
        )
        details = error.get("details")
        if details:
            parts = [
                f"{key}="
                + (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
                for key, value in details.items()
            ]
            text += f"（{', '.join(parts)}）"
        raise CliError(text)
    preview = response.text.strip().replace("\n", " ")[:200]
    if preview:
        raise CliError(f"HTTP {response.status_code}: {preview}")
    raise CliError(f"HTTP {response.status_code}")


def _expect_json(response: httpx.Response) -> dict[str, Any]:
    _raise_for_status(response)
    try:
        payload = response.json()
    except ValueError as exc:
        raise CliError(f"服务返回 HTTP {response.status_code}，但响应不是合法 JSON。") from exc
    if not isinstance(payload, dict):
        raise CliError("服务响应格式异常：期望 JSON 对象。")
    return payload


def _get_recording(client: httpx.Client, recording_id: str) -> dict[str, Any]:
    return _expect_json(client.get(f"/v1/recordings/{recording_id}"))


def _upload_path(client: httpx.Client, path: Path) -> dict[str, Any]:
    if not path.exists():
        raise CliError(f"文件不存在：{path}")
    if not path.is_file():
        raise CliError(f"路径不是普通文件：{path}")
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    try:
        with path.open("rb") as handle:
            response = client.post(
                "/v1/recordings",
                files={"file": (path.name, handle, content_type)},
            )
    except OSError as exc:
        raise CliError(f"无法读取文件 {path}：{exc.strerror or exc}") from exc
    payload = _expect_json(response)
    if response.headers.get("Idempotency-Replayed") == "true":
        print("  · 录音内容相同，复用已有录音和最新任务。", file=sys.stderr, flush=True)
    return payload


def wait_for_task(
    client: httpx.Client,
    task_id: str,
    *,
    poll_interval: float,
    wait_timeout: float,
    show_progress: bool,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + wait_timeout
    last_status: str | None = None
    while True:
        task = _expect_json(client.get(f"/v1/tasks/{task_id}"))
        status = str(task.get("status"))
        if status not in terminal.STAGES:
            raise CliError(f"无法识别的任务状态：{status}")
        if status != last_status:
            if on_status:
                on_status(status)
            elif show_progress:
                print(f"[任务 {task_id}] 状态: {status}", file=sys.stderr, flush=True)
            last_status = status
        if status in TERMINAL_STATUSES:
            return task
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CliError(
                f"等待任务 {task_id} 超时（{wait_timeout:g} 秒），当前状态为 {status}；"
                + (
                    "输入 /watch 继续查看。"
                    if on_status
                    else f"可稍后执行 `asr task {task_id} --watch` 继续查看。"
                )
            )
        time.sleep(min(poll_interval, remaining))


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _print_task(task: dict[str, Any]) -> None:
    print(f"任务 ID: {task['task_id']}")
    print(f"录音 ID: {task['recording_id']}")
    print(f"处理序号: {task['attempt_no']}")
    print(f"状态: {task['status']}")
    print(f"创建时间: {task['created_at']}")
    print(f"更新时间: {task['updated_at']}")
    error = task.get("error")
    if error:
        print(f"失败阶段: {error['stage']}")
        print(f"错误码: {error['code']}")
        print(f"失败原因: {error['message']}")


def _print_result(result: dict[str, Any]) -> None:
    print(f"摘要: {result['summary']}")
    print("要点:")
    key_points = result.get("key_points") or []
    if key_points:
        for point in key_points:
            print(f"  - {point}")
    else:
        print("  （无）")
    print("待办:")
    todos = result.get("todos") or []
    if todos:
        for todo in todos:
            print(f"  - {todo}")
    else:
        print("  （无）")


def _print_recording_detail(detail: dict[str, Any]) -> None:
    latest = detail["latest_task"]
    print(f"录音 ID: {detail['recording_id']}")
    print(f"文件名: {detail['original_name']}")
    print(f"大小: {detail['size_bytes']} bytes")
    print(f"创建时间: {detail['created_at']}")
    print(
        f"最新任务: {latest['task_id']} attempt_no={latest['attempt_no']} status={latest['status']}"
    )
    transcript = detail.get("transcript")
    print(f"转写: {transcript if transcript else '（暂无）'}")
    result = detail.get("result")
    if result:
        _print_result(result)
    else:
        print("摘要: （暂无）")


def cmd_upload(args: argparse.Namespace, client: httpx.Client) -> int:
    path = Path(args.path).expanduser()
    payload = _upload_path(client, path)
    if args.json:
        _print_json(payload)
    else:
        print(f"文件: {path}")
        print(f"recording_id: {payload['recording_id']}")
        print(f"task_id: {payload['task_id']}")
        print(f"status: {payload['status']}")
    return 0


def cmd_process(args: argparse.Namespace, client: httpx.Client) -> int:
    path = Path(args.path).expanduser()
    info = _upload_path(client, path)
    if args.json:
        task = wait_for_task(
            client,
            info["task_id"],
            poll_interval=args.poll_interval,
            wait_timeout=args.wait_timeout,
            show_progress=False,
        )
        output: dict[str, Any] = {
            "recording_id": info["recording_id"],
            "task_id": info["task_id"],
            "status": task["status"],
            "task": task,
        }
        if task["status"] == "done":
            output["recording"] = _get_recording(client, info["recording_id"])
        _print_json(output)
        return 0 if task["status"] == "done" else 1

    print(
        f"已上传 {path} -> recording_id={info['recording_id']} task_id={info['task_id']}",
        file=sys.stderr,
        flush=True,
    )
    task = wait_for_task(
        client,
        info["task_id"],
        poll_interval=args.poll_interval,
        wait_timeout=args.wait_timeout,
        show_progress=True,
    )
    if task["status"] == "failed":
        _print_task(task)
        print(
            f"\n处理失败。可执行：asr retry {info['task_id']} --wait",
            file=sys.stderr,
        )
        return 1
    detail = _get_recording(client, info["recording_id"])
    _print_recording_detail(detail)
    return 0


def cmd_task(args: argparse.Namespace, client: httpx.Client) -> int:
    if args.watch:
        task = wait_for_task(
            client,
            args.task_id,
            poll_interval=args.poll_interval,
            wait_timeout=args.wait_timeout,
            show_progress=not args.json,
        )
    else:
        task = _expect_json(client.get(f"/v1/tasks/{args.task_id}"))
    if args.json:
        _print_json(task)
    else:
        _print_task(task)
    if args.watch and task["status"] == "failed":
        return 1
    return 0


def cmd_retry(args: argparse.Namespace, client: httpx.Client) -> int:
    result = _expect_json(client.post(f"/v1/tasks/{args.task_id}/retry"))
    if args.json and not args.wait:
        _print_json(result)
        return 0
    if not args.wait:
        print(f"recording_id: {result['recording_id']}")
        print(f"task_id: {result['task_id']}")
        print(f"retry_of: {result['retry_of']}")
        print(f"status: {result['status']}")
        return 0

    if args.json:
        task = wait_for_task(
            client,
            result["task_id"],
            poll_interval=args.poll_interval,
            wait_timeout=args.wait_timeout,
            show_progress=False,
        )
        output: dict[str, Any] = {**result, "task": task}
        if task["status"] == "done":
            output["recording"] = _get_recording(client, result["recording_id"])
        _print_json(output)
        return 0 if task["status"] == "done" else 1

    print(
        f"已创建重试任务：task_id={result['task_id']} retry_of={result['retry_of']} "
        f"recording_id={result['recording_id']}",
        file=sys.stderr,
        flush=True,
    )
    task = wait_for_task(
        client,
        result["task_id"],
        poll_interval=args.poll_interval,
        wait_timeout=args.wait_timeout,
        show_progress=True,
    )
    if task["status"] == "failed":
        _print_task(task)
        return 1
    detail = _get_recording(client, result["recording_id"])
    _print_recording_detail(detail)
    return 0


def cmd_list(args: argparse.Namespace, client: httpx.Client) -> int:
    listing = _expect_json(
        client.get(
            "/v1/recordings",
            params={"page": args.page, "page_size": args.page_size},
        )
    )
    if args.json:
        _print_json(listing)
        return 0
    print(
        f"总计 {listing['total']} 条录音，第 {listing['page']} 页，每页 {listing['page_size']} 条"
    )
    if not listing["items"]:
        print("（无录音）")
        return 0
    for item in listing["items"]:
        latest = item["latest_task"]
        print(
            f"{item['recording_id']}  {item['original_name']}  "
            f"{item['size_bytes']} bytes  {item['created_at']}  "
            f"latest_task={latest['task_id']}#{latest['attempt_no']}"
            f"({latest['status']})"
        )
    return 0


def cmd_show(args: argparse.Namespace, client: httpx.Client) -> int:
    detail = _get_recording(client, args.recording_id)
    if args.json:
        _print_json(detail)
    else:
        _print_recording_detail(detail)
    return 0


def cmd_delete(args: argparse.Namespace, client: httpx.Client) -> int:
    response = client.delete(f"/v1/recordings/{args.recording_id}")
    _raise_for_status(response)
    if args.json:
        _print_json({"deleted": True, "recording_id": args.recording_id})
    else:
        print(f"已删除录音：{args.recording_id}")
    return 0


def _stream_interactive(
    client: httpx.Client, task: dict[str, Any], deadline: float, on_status: Callable[[str], None]
) -> None:
    """订阅到终态或连接中断，随后由任务接口确认最终状态。"""
    preview = terminal.SummaryPreview()
    try:
        path = f"/v1/recordings/{task['recording_id']}/summary/stream"
        with client.stream("GET", path, headers={"Accept": "text/event-stream"}) as response:
            mime = response.headers.get("content-type", "")
            if response.status_code != 200 or not mime.startswith("text/event-stream"):
                return
            event = ""
            for line in response.iter_lines():
                if time.monotonic() >= deadline:
                    raise CliError("等待超时，可输入 /watch 继续查看。")
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                data = json.loads(line[5:])
                if not isinstance(data, dict) or data.get("task_id") != task["task_id"]:
                    return
                kind, event = event, ""
                if kind == "retry":
                    preview.reset()
                    if data.get("status") in terminal.STAGES:
                        on_status(data["status"])
                elif "delta" in data:
                    preview.append(data["delta"])
                elif data.get("status") in TERMINAL_STATUSES or "code" in data:
                    return
                elif data.get("status") in terminal.STAGES:
                    on_status(data["status"])
    except (httpx.HTTPError, ValueError, TypeError):
        print("\n  实时连接中断，继续查询任务。")
    finally:
        preview.close()


def _watch_interactive(args: argparse.Namespace, client: httpx.Client, task_id: str) -> bool:
    print(f"  任务 ID  {task_id}", flush=True)
    deadline = time.monotonic() + args.wait_timeout
    previous = None

    def show_stage(status: str) -> None:
        nonlocal previous
        if status != previous:
            if status not in terminal.STAGES:
                raise CliError(f"无法识别的任务状态：{status}")
            print(f"  · {terminal.STAGES[status]}", flush=True)
            previous = status

    task = _expect_json(client.get(f"/v1/tasks/{task_id}"))
    show_stage(task["status"])
    if task["status"] not in TERMINAL_STATUSES:
        _stream_interactive(client, task, deadline, show_stage)
        task = wait_for_task(
            client,
            task_id,
            poll_interval=args.poll_interval,
            wait_timeout=max(0, deadline - time.monotonic()),
            show_progress=False,
            on_status=show_stage,
        )
    if task["status"] == "failed":
        error = task.get("error") or {}
        print(f"  {error.get('code', 'FAILED')}  {error.get('message', '任务失败')}")
        print(f"  重试此任务：/retry {task_id}")
        return False
    detail = _get_recording(client, task["recording_id"])
    terminal.print_detail(detail)
    return True


def _session_error(exc: Exception) -> None:
    if isinstance(exc, httpx.HTTPError):
        print(f"  请求失败：{exc}。请检查服务地址及网络，已提交的任务可用 /watch 查询。")
    elif isinstance(exc, (KeyError, TypeError)):
        print("  响应格式异常，请确认服务地址指向 ASR-text。")
    else:
        print(f"  错误：{exc}")


def cmd_shell(args: argparse.Namespace, client: httpx.Client) -> int:
    print(terminal.accent("\n  ASR-text   录音转写与智能摘要"))
    print(f"  服务地址  {client.base_url.copy_with(username=None, password=None)}")
    print("  拖入文件或文件夹，按回车上传。支持 WAV、MP3、M4A、AAC（每个 ≤ 50 MiB）。")
    print("  文件夹按文件名逐个处理，仅当前层。转写方式取决于服务端配置。")
    print("  /help 帮助   /watch 继续查看   /retry 重试   /quit 退出")
    last_task: str | None = None
    while True:
        try:
            raw = input(terminal.accent("\n录音路径 › ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not raw:
            continue
        if raw.lower() in {"/quit", "/exit", "quit", "exit", "q"}:
            return 0
        if raw.lower() in {"/help", "help", "?"}:
            print(terminal.HELP)
            continue

        try:
            command, *rest = raw.split(maxsplit=1)
            if command in {"/watch", "/retry"}:
                chosen = rest[0] if rest else last_task
                if not chosen:
                    print("  尚无任务，请先上传录音或在命令后填写任务 ID。")
                    continue
                try:
                    task_id = str(UUID(chosen))
                except ValueError:
                    print("  请输入有效的任务 ID。")
                    continue
                if command == "/retry":
                    task_id = _expect_json(client.post(f"/v1/tasks/{task_id}/retry"))["task_id"]
                last_task = task_id
                _watch_interactive(args, client, task_id)
                continue

            paths = terminal.audio_files(raw)
            completed = 0
            for index, path in enumerate(paths, 1):
                print(terminal.accent(f"\n  [{index}/{len(paths)}] {path.name}"), flush=True)
                try:
                    size = path.stat().st_size
                    if not 0 < size <= terminal.MAX_BYTES:
                        raise CliError("录音为空或超过 50 MiB，已跳过。")
                    print("  · 正在上传", flush=True)
                    info = _upload_path(client, path)
                    last_task = info["task_id"]
                    completed += _watch_interactive(args, client, last_task)
                except SESSION_ERRORS as exc:
                    _session_error(exc)
            if len(paths) > 1:
                print(
                    f"  本批共 {len(paths)} 个文件，成功 {completed}，未完成 {len(paths) - completed}。"
                )
        except KeyboardInterrupt:
            print("\n  已停止等待和剩余上传。已提交的任务仍在服务端运行。")
        except SESSION_ERRORS as exc:
            _session_error(exc)


def _add_common_options(parser: argparse.ArgumentParser, *, interactive: bool = False) -> None:
    parser.add_argument(
        "--base-url",
        default=None,
        help=f"ASR 服务地址，默认读取 ASR_BASE_URL 或 {DEFAULT_BASE_URL}",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=30.0,
        help="单次 HTTP 请求超时秒数（默认 30）",
    )
    if not interactive:
        parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")


def _add_wait_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--poll-interval",
        type=_positive_float,
        default=1.0,
        help="轮询间隔秒数（默认 1）",
    )
    parser.add_argument(
        "--wait-timeout",
        type=_positive_float,
        default=180.0,
        help="等待任务完成的最长秒数（默认 %(default)g）",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="asr",
        description="ASR 录音转写与智能摘要命令行工具：按本地路径上传、处理、查询、重试和删除录音。",
    )
    parser.add_argument("--version", action="version", version="asr 0.1.0")
    subparsers = parser.add_subparsers(dest="command", required=True)

    shell = subparsers.add_parser("shell", help="进入交互终端，按路径处理录音或文件夹（默认）")
    _add_common_options(shell, interactive=True)
    _add_wait_options(shell)
    shell.set_defaults(func=cmd_shell, wait_timeout=1800.0)

    upload = subparsers.add_parser(
        "upload",
        help="按文件路径上传音频，立即返回录音 ID 和任务 ID",
    )
    _add_common_options(upload)
    upload.add_argument("path", help="本地音频文件路径")
    upload.set_defaults(func=cmd_upload)

    process = subparsers.add_parser(
        "process",
        help="按文件路径上传音频并等待处理完成，输出转写和摘要",
    )
    _add_common_options(process)
    _add_wait_options(process)
    process.add_argument("path", help="本地音频文件路径")
    process.set_defaults(func=cmd_process)

    task = subparsers.add_parser("task", help="查询任务状态，可加 --watch 持续等待终态")
    _add_common_options(task)
    _add_wait_options(task)
    task.add_argument("task_id", help="任务 ID")
    task.add_argument("--watch", action="store_true", help="轮询直到 done 或 failed")
    task.set_defaults(func=cmd_task)

    retry = subparsers.add_parser(
        "retry",
        help="重试失败任务，可加 --wait 等待新任务完成",
    )
    _add_common_options(retry)
    _add_wait_options(retry)
    retry.add_argument("task_id", help="失败任务 ID")
    retry.add_argument("--wait", action="store_true", help="轮询新任务直到终态")
    retry.set_defaults(func=cmd_retry)

    listing = subparsers.add_parser("list", help="分页查看录音列表及最新任务状态")
    _add_common_options(listing)
    listing.add_argument("--page", type=int, default=1, help="页码，从 1 开始（默认 1）")
    listing.add_argument(
        "--page-size", type=int, default=20, help="每页条数，范围 1～100（默认 20）"
    )
    listing.set_defaults(func=cmd_list)

    show = subparsers.add_parser("show", help="查看录音详情和完整处理结果")
    _add_common_options(show)
    show.add_argument("recording_id", help="录音 ID")
    show.set_defaults(func=cmd_show)

    delete = subparsers.add_parser("delete", help="删除录音、音频文件及全部关联任务")
    _add_common_options(delete)
    delete.add_argument("recording_id", help="录音 ID")
    delete.set_defaults(func=cmd_delete)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    client: httpx.Client | None = None,
) -> int:
    parser = build_parser()
    options = list(sys.argv[1:] if argv is None else argv)
    if not options or options[0].split("=")[0] in {
        "--base-url",
        "--timeout",
        "--wait-timeout",
        "--poll-interval",
    }:
        options.insert(0, "shell")
    args = parser.parse_args(options)
    base_url = _resolve_base_url(args.base_url)
    owns_client = client is None
    active_client = client
    try:
        if active_client is None:
            active_client = httpx.Client(
                base_url=base_url,
                timeout=args.timeout,
                trust_env=False,
            )
        return args.func(args, active_client)
    except CliError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except httpx.TimeoutException:
        target = active_client.base_url if active_client is not None else base_url
        print(f"错误：请求 ASR 服务超时：{target}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        target = active_client.base_url if active_client is not None else base_url
        print(
            f"错误：无法访问 ASR 服务 {target}：{exc}。"
            "请确认服务已启动，或通过 --base-url / ASR_BASE_URL 指定服务地址。",
            file=sys.stderr,
        )
        return 1
    finally:
        if owns_client and active_client is not None:
            active_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
