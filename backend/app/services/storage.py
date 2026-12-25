import hashlib
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from backend.app.config import MAX_FILE_BYTES
from backend.app.errors import APIError

ALLOWED_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac"}
CHUNK_SIZE = 1024 * 1024


def resolve_audio_path(directory: Path, storage_key: str) -> Path | None:
    """把数据库中的相对路径限制在音频根目录内。非法路径返回 None。"""
    if not storage_key or "\x00" in storage_key:
        return None
    root = directory.resolve()
    candidate = (root / storage_key).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        return None
    return candidate


def delete_audio(directory: Path, storage_key: str) -> None:
    """仅在工作线程中调用。只删除音频根目录内的系统生成文件。"""
    path = resolve_audio_path(directory, storage_key)
    if path is None:
        raise OSError("invalid storage key")
    path.unlink(missing_ok=True)


def save_audio(directory: Path, recording_id: UUID, filename: str, stream: BinaryIO):
    """仅在工作线程中调用。客户端文件名只用于展示，不参与目录拼接。"""
    name = filename.replace("\\", "/").split("/")[-1].strip()
    if not name or "\x00" in name:
        raise APIError(400, "FILE_REQUIRED", "请提供有效的文件名。")
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise APIError(400, "INVALID_EXTENSION", "只支持 wav、mp3、m4a 和 aac。")

    target = directory / f"{recording_id}{ext}"
    temp = directory / f"{recording_id}.part"
    size = 0
    digest = hashlib.sha256()
    try:
        with temp.open("xb") as out:
            while chunk := stream.read(CHUNK_SIZE):
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise APIError(413, "FILE_TOO_LARGE", "文件大小不能超过 50 MB。")
                out.write(chunk)
                digest.update(chunk)
        if not size:
            raise APIError(400, "FILE_REQUIRED", "文件内容不能为空。")
        temp.replace(target)
        return name, target, size, digest.digest()
    finally:
        temp.unlink(missing_ok=True)


def audio_digest(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def reuse_audio(candidate: Path, original: Path) -> None:
    """调用者已锁定录音行。同内容文件可补回意外丢失的源文件。"""
    if original.is_file():
        candidate.unlink()
    else:
        candidate.replace(original)
