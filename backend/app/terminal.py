"""交互终端的路径解析和展示，不依赖服务端或模型组件。"""

import os
import shlex
import sys
from pathlib import Path
from typing import Any

FORMATS = {".wav", ".mp3", ".m4a", ".aac"}
MAX_BYTES = 50 * 1024 * 1024
STAGES = {
    "pending": "排队中",
    "transcribing": "正在转写",
    "summarizing": "正在生成摘要",
    "done": "处理完成",
    "failed": "处理失败",
}
HELP = """输入或拖入录音文件、文件夹，然后按回车。每次一条路径，允许空格。
文件夹按文件名顺序处理，只读取当前层的非隐藏音频，不跟随符号链接。
/watch [任务 ID]  继续查看处理结果     /retry [任务 ID]  重试失败任务
/help  查看帮助    /quit  退出         省略 ID 时使用本次会话的最近任务
处理时按 Ctrl+C 可停止等待和剩余上传，已提交的任务会继续运行。"""


def accent(text: str) -> str:
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb":
        return f"\033[1;36m{text}\033[0m"
    return text


def _expand(raw: str) -> Path:
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError("无法展开用户目录，请使用完整路径。") from exc


def audio_files(raw: str) -> list[Path]:
    # 优先按原文访问，只有文件不存在时才解析 Finder 拖入的引号与反斜杠。
    path = _expand(raw)
    if not path.exists():
        try:
            words = shlex.split(raw)
        except ValueError:
            words = []
        if len(words) == 1:
            path = _expand(words[0])
    if path.is_dir():
        paths = sorted(
            (
                f
                for f in path.iterdir()
                if not f.name.startswith(".")
                and f.suffix.lower() in FORMATS
                and not f.is_symlink()
                and f.is_file()
            ),
            key=lambda f: (f.name.casefold(), f.name),
        )
        if not paths:
            raise ValueError("该目录没有可处理的录音，请检查文件格式或直接拖入录音文件。")
        return paths
    if not path.is_file():
        raise ValueError(f"找不到文件或目录：{path}")
    if path.suffix.lower() not in FORMATS:
        raise ValueError("仅支持 WAV、MP3、M4A、AAC 格式。")
    return [path]


def print_detail(detail: dict[str, Any]) -> None:
    result = detail["result"]
    if not detail.get("transcript") or not isinstance(result, dict):
        raise ValueError("录音详情缺少转写或摘要，请检查服务响应。")
    print(accent("\n  转写原文"))
    print(f"  {detail['transcript']}")
    print(accent("\n  一句话摘要"))
    print(f"  {result['summary']}")
    for key, title, bullet in (("key_points", "要点", "•"), ("todos", "待办", "[ ]")):
        print(accent(f"\n  {title}"))
        for item in result[key]:
            print(f"  {bullet} {item}")
        if not result[key]:
            print("  （无）")
    print()
