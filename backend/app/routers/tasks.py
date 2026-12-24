from uuid import UUID

from fastapi import APIRouter, Request

from backend.app.errors import APIError
from backend.app.models.schemas import RetryResult, TaskError, TaskInfo
from backend.app.services import store
from backend.app.services.tasks import retry

router = APIRouter(prefix="/tasks", tags=["任务"])


@router.post("/{task_id}/retry", status_code=202)
async def retry_task(task_id: UUID, request: Request) -> RetryResult:
    state = request.app.state
    return await retry(
        state.pool, state.audio_dir, task_id, request.state.request_id
    )


@router.get("/{task_id}")
async def get_task(task_id: UUID, request: Request) -> TaskInfo:
    row = await store.get_task(request.app.state.pool, task_id)
    if row is None:
        raise APIError(404, "TASK_NOT_FOUND", "未找到该任务。")
    error = None
    if row["status"] == "failed":
        error = TaskError(
            stage=row["failed_stage"], code=row["error_code"], message=row["error_message"]
        )
    return TaskInfo(**dict(row), error=error)
