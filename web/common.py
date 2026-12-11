"""고객 창구와 관리자 화면이 함께 쓰는 웹 설정."""
from __future__ import annotations

import os
import secrets

from flask import Flask


def configure(app: Flask, cookie_name: str) -> None:
    app.secret_key = os.environ.get("GAA_FLASK_SECRET") or secrets.token_hex(32)
    app.config.update(
        SESSION_COOKIE_NAME=cookie_name,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("GAA_HTTPS") == "1",
        MAX_CONTENT_LENGTH=64 * 1024,
    )

    @app.after_request
    def _headers(resp):
        # 화면별로 먼저 정한 값(예: 서류 파일 보기의 sandbox)이 있으면 그대로 둡니다.
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; "
                                                           "img-src 'self' data:; frame-ancestors 'none'")
        return resp
