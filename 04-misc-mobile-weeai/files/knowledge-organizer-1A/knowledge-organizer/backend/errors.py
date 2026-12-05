"""애플리케이션 오류 계층. API 계층은 이 오류를 {"detail": {"code", "message"}} 로 변환한다."""
from __future__ import annotations


class AppError(Exception):
    status_code = 400
    code = "BAD_REQUEST"

    def __init__(self, message: str, code: str | None = None, status_code: int | None = None, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.extra = extra or {}


class NotFound(AppError):
    status_code = 404
    code = "NOT_FOUND"


class Conflict(AppError):
    status_code = 409
    code = "CONFLICT"


class InvalidState(Conflict):
    code = "INVALID_STATE"


class Forbidden(AppError):
    status_code = 403
    code = "FORBIDDEN"


class PhaseNotSupported(AppError):
    status_code = 501
    code = "PHASE_NOT_SUPPORTED"
