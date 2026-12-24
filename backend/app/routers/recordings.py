from fastapi import APIRouter, Request, UploadFile

from backend.app.models.schemas import UploadResult
from backend.app.services.recordings import upload

router = APIRouter(prefix="/recordings", tags=["录音"])


@router.post("", status_code=202)
async def create_recording(request: Request, file: UploadFile) -> UploadResult:
    state = request.app.state
    return await upload(state.pool, state.audio_dir, file, request.state.request_id)
