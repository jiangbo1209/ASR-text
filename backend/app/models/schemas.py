from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

TaskStatus = Literal["pending", "transcribing", "summarizing", "done", "failed"]


class UploadResult(BaseModel):
    recording_id: UUID
    task_id: UUID
    status: Literal["pending"] = "pending"


class TaskError(BaseModel):
    stage: str
    code: str
    message: str


class TaskInfo(BaseModel):
    task_id: UUID
    recording_id: UUID
    attempt_no: int
    status: TaskStatus
    error: TaskError | None = None
    created_at: datetime
    updated_at: datetime


class LatestTask(BaseModel):
    task_id: UUID
    attempt_no: int
    status: TaskStatus


class SummaryResult(BaseModel):
    summary: str
    key_points: list[str]
    todos: list[str]


class RecordingDetail(BaseModel):
    recording_id: UUID
    original_name: str
    size_bytes: int
    created_at: datetime
    latest_task: LatestTask
    transcript: str | None = None
    result: SummaryResult | None = None


class RecordingListItem(BaseModel):
    recording_id: UUID
    original_name: str
    size_bytes: int
    created_at: datetime
    latest_task: LatestTask


class RecordingList(BaseModel):
    page: int
    page_size: int
    total: int
    items: list[RecordingListItem]


class RetryResult(BaseModel):
    recording_id: UUID
    task_id: UUID
    retry_of: UUID
    status: Literal["pending"] = "pending"
