"""Stable errors shared by chat, visual search and session persistence."""

from fastapi import HTTPException
from fastapi.responses import JSONResponse


class SessionError(HTTPException):
    code = "session_error"
    status = 500
    message = "Không thể xử lý phiên chat."

    def __init__(self, detail=None):
        super().__init__(status_code=self.status, detail=detail or self.message)


class SessionStoreUnavailable(SessionError, RuntimeError):
    code = "session_store_unavailable"
    status = 503
    message = "Dịch vụ phiên chat tạm thời chưa truy cập được. Vui lòng thử lại."


class SessionInvalid(SessionError):
    code = "session_invalid"
    status = 401
    message = "Phiên không còn hợp lệ hoặc đã hết hạn."


async def session_error_response(request, exc: SessionError):
    from app.core.observability import record_failure
    record_failure("session", exc.code)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": exc.code},
        headers=exc.headers,
    )
