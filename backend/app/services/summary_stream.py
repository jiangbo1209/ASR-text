"""单进程 SSE 广播。只缓存活跃任务的片段，数据库决定最终状态。"""

import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID
from weakref import WeakValueDictionary

import asyncpg

from backend.app.services import store


class SummaryFeed:
    def __init__(self, recording_id: UUID):
        self.recording_id = recording_id
        self.parts: list[str] = []
        self.changed = asyncio.Event()
        self.revision = 0
        self.generation = 0
        self.auto_retry_count = 0
        self.deleted = False

    def _wake(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    def append(self, text: str) -> None:
        if not self.deleted:
            self.parts.append(text)
            self._wake()

    def refresh(self) -> None:
        self.revision += 1
        self._wake()

    def reset(self, *, auto_retry_count: int) -> None:
        if self.deleted:
            return
        self.parts.clear()
        self.auto_retry_count = auto_retry_count
        self.generation += 1
        self.refresh()


class SummaryStreams:
    def __init__(self):
        # 生产者及在线订阅者持有强引用，最后一个退出后自动释放。
        self._feeds: WeakValueDictionary[UUID, SummaryFeed] = WeakValueDictionary()

    def get(self, task_id: UUID, recording_id: UUID) -> SummaryFeed:
        feed = self._feeds.get(task_id)
        if feed is None:
            feed = SummaryFeed(recording_id)
            self._feeds[task_id] = feed
        return feed

    def deleted(self, recording_id: UUID) -> None:
        for feed in list(self._feeds.values()):
            if feed.recording_id == recording_id:
                feed.deleted = True
                feed.parts.clear()
                feed.refresh()


def _event(kind: str, task_id: UUID, **fields: object) -> str:
    payload = json.dumps({"task_id": str(task_id), **fields}, ensure_ascii=False)
    return f"event: {kind}\ndata: {payload}\n\n"


async def summary_events(
    pool: asyncpg.Pool, row: asyncpg.Record, feed: SummaryFeed
) -> AsyncIterator[str]:
    task_id = row["task_id"]
    live = row["status"] not in ("done", "failed")
    cursor = 0
    generation = feed.generation
    revision = -1
    previous = None
    loop = asyncio.get_running_loop()
    heartbeat = loop.time() + 10
    while True:
        if row is None or feed.deleted:
            yield _event("deleted", task_id, code="RECORDING_NOT_FOUND")
            return
        status = row["status"]
        if feed.generation != generation:
            generation = feed.generation
            cursor = 0
            previous = status
            yield _event(
                "retry",
                task_id,
                status=status,
                auto_retry_count=feed.auto_retry_count,
            )
        if not feed.parts and status != previous and status not in ("done", "failed"):
            yield _event("status", task_id, status=status)
            previous = status
        # 先排空已收到的增量，再发持久化的终态。慢客户端不会阻塞生成。
        while live and cursor < len(feed.parts) and not feed.deleted:
            if feed.generation != generation:
                break
            if previous != "summarizing":
                yield _event("status", task_id, status="summarizing")
                previous = "summarizing"
                continue
            yield _event("delta", task_id, delta=feed.parts[cursor])
            cursor += 1
        if feed.generation != generation:
            continue
        if feed.deleted:
            continue
        if status == "done":
            result = row["summary_json"]
            if isinstance(result, str):
                result = json.loads(result)
            yield _event("done", task_id, status="done", result=result)
            return
        if status == "failed":
            error = {
                "stage": row["failed_stage"],
                "code": row["error_code"],
                "message": row["error_message"],
            }
            yield _event("failed", task_id, status="failed", error=error)
            return
        if loop.time() >= heartbeat:
            heartbeat = loop.time() + 10
            yield ": keep-alive\n\n"
            continue

        if revision == feed.revision:
            try:
                async with asyncio.timeout(2):
                    await feed.changed.wait()
                if revision == feed.revision:
                    continue
            except TimeoutError:
                pass
        # 仅在阶段切换或空闲时检查数据库，不按 token 查库，不持有长事务。
        revision = feed.revision
        row = await store.summary_state(pool, feed.recording_id, task_id)
