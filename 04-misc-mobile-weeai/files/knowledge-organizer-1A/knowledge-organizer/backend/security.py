"""로컬 세션 보안: 루프백 Host 검증(DNS 리바인딩 방어) + Origin 검증 + 세션 토큰."""
from __future__ import annotations

import secrets

from fastapi import Request

from backend.config import AppConfig
from backend.errors import AppError


class LocalSessionSecurity:
    def __init__(self, config: AppConfig):
        self.config = config
        self.session_token = secrets.token_urlsafe(32)

    def check_host_origin(self, request: Request) -> None:
        host = (request.headers.get("host") or "").strip().lower()
        if host not in self.config.allowed_hosts:
            raise AppError("허용되지 않은 Host 헤더입니다.", code="INVALID_HOST", status_code=403)
        origin = (request.headers.get("origin") or "").strip().lower()
        if origin and origin not in self.config.allowed_origins:
            raise AppError("허용되지 않은 Origin 입니다.", code="INVALID_ORIGIN", status_code=403)

    def verify(self, request: Request) -> None:
        self.check_host_origin(request)
        supplied = request.headers.get("x-session-token") or ""
        if not supplied or not secrets.compare_digest(supplied, self.session_token):
            raise AppError("유효한 로컬 세션 토큰이 필요합니다. 페이지를 새로고침하세요.",
                           code="UNAUTHORIZED_SESSION", status_code=401)
