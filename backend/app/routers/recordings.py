import json
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, UploadFile

from backend.app.errors import APIError
from backend.app.models.schemas import (
    LatestTask,
    RecordingDetail,
    RecordingList,
    RecordingListItem,
    SummaryResult,
    UploadResult,
)
from backend.app.services import store
from backend.app.services.recordings import delete_recording, upload

router = APIRouter(prefix="/recordings", tags=["录音"])


@router.post("", status_code=202)
async def create_recording(request: Request, file: UploadFile) -> UploadResult:
    state = request.app.state
    return await upload(state.pool, state.audio_dir, file, request.state.request_id)


@router.get("")
async def list_recordings(
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> RecordingList:
    total, rows = await store.list_recordings(
        request.app.state.pool, page=page, page_size=page_size
    )
    items = [
        RecordingListItem(
            recording_id=row["recording_id"],
            original_name=row["original_name"],
            size_bytes=row["size_bytes"],
            created_at=row["created_at"],
            latest_task=LatestTask(
                task_id=row["task_id"],
                attempt_no=row["attempt_no"],
                status=row["status"],
            ),
        )
        for row in rows
    ]
    return RecordingList(page=page, page_size=page_size, total=total, items=items)


@router.delete("/{recording_id}", status_code=204)
async def remove_recording(recording_id: UUID, request: Request) -> Response:
    state = request.app.state
    await delete_recording(
        state.pool, state.audio_dir, recording_id, request.state.request_id
    )
    return Response(status_code=204)


@router.get("/{recording_id}")
async def get_recording(recording_id: UUID, request: Request) -> RecordingDetail:
    row = await store.get_recording_detail(request.app.state.pool, recording_id)
    if row is None:
        raise APIError(404, "RECORDING_NOT_FOUND", "未找到该录音。")
    transcript = None
    result = None
    if row["status"] == "done":
        transcript = row["transcript"]
        summary = row["summary_json"]
        if isinstance(summary, str):
            summary = json.loads(summary)
        result = SummaryResult.model_validate(summary)
    return RecordingDetail(
        recording_id=row["recording_id"],
        original_name=row["original_name"],
        size_bytes=row["size_bytes"],
        created_at=row["created_at"],
        latest_task=LatestTask(
            task_id=row["task_id"],
            attempt_no=row["attempt_no"],
            status=row["status"],
        ),
        transcript=transcript,
        result=result,
    )
