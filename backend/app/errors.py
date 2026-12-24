import logging
from uuid import uuid4

import asyncpg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

log = logging.getLogger("uvicorn.error")


class APIError(Exception):
    def __init__(
        self, status: int, code: str, message: str, details: dict | None = None
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def install_handlers(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(APIError)
    async def error(request: Request, exc: APIError):
        rid = request.state.request_id
        log.log(
            logging.ERROR if exc.status >= 500 else logging.INFO,
            "event=request_failed request_id=%s code=%s",
            rid,
            exc.code,
        )
        return JSONResponse(
            status_code=exc.status,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "request_id": rid,
                    "details": exc.details or {},
                }
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        locations = [e["loc"] for e in exc.errors()]
        if ("body", "file") in locations:
            return await error(request, APIError(400, "FILE_REQUIRED", "请上传 file 文件。"))
        if ("path", "task_id") in locations:
            return await error(request, APIError(400, "INVALID_ID", "任务 ID 必须为 UUID。"))
        if ("path", "recording_id") in locations:
            return await error(request, APIError(400, "INVALID_ID", "录音 ID 必须为 UUID。"))
        if any(
            loc and loc[0] == "query" and loc[-1] in {"page", "page_size"}
            for loc in locations
        ):
            return await error(
                request,
                APIError(
                    400,
                    "INVALID_PAGE",
                    "分页参数无效：page 需大于等于 1，page_size 需在 1～100 之间。",
                ),
            )
        return await error(request, APIError(400, "INVALID_REQUEST", "请求参数有误。"))

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        response = await error(request, APIError(exc.status_code, "HTTP_ERROR", str(exc.detail)))
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        if isinstance(exc, (asyncpg.PostgresConnectionError, ConnectionError, TimeoutError)):
            return await error(request, APIError(503, "DB_UNAVAILABLE", "数据库暂不可用。"))
        return await error(request, APIError(500, "INTERNAL_ERROR", "服务器内部错误。"))
