"""고유식별정보 암호화.

키는 환경변수 GAA_SECRET_KEY 에서 읽습니다(Fernet 키). 키는 저장소에 넣지 마세요.
새 키 만들기:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""
from __future__ import annotations

import os

from cryptography.fernet import Fernet

ENV_KEY = "GAA_SECRET_KEY"


def _fernet(key: str | bytes | None = None) -> Fernet:
    key = key or os.environ.get(ENV_KEY)
    if not key:
        raise RuntimeError(f"환경변수 {ENV_KEY} 가 설정되지 않았습니다.")
    return Fernet(key)


def encrypt(value: str | None, key: str | bytes | None = None) -> str | None:
    if value is None:
        return None
    return _fernet(key).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(token: str | None, key: str | bytes | None = None) -> str | None:
    if token is None:
        return None
    return _fernet(key).decrypt(token.encode("ascii")).decode("utf-8")
