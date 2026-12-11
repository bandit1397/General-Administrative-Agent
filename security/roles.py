"""행위자와 역할.

고객의 client_id는 로그인 세션에서 Python이 채웁니다. AI는 이 값을 지정할 수 없습니다.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Role(str, Enum):
    CLIENT = "client"   # 외국인 고객
    AI = "ai"           # 단일 AI Agent
    SYSTEM = "system"   # Python 자동 처리 (서명 완료 콜백, 일괄 작업 등)
    ADMIN = "admin"     # 행정사


@dataclass(frozen=True)
class Actor:
    role: Role
    actor_id: str | None = None
    client_id: int | None = None   # role == CLIENT 일 때만 의미 있음

    def __post_init__(self):
        if self.role is Role.CLIENT and self.client_id is None:
            raise ValueError("고객 행위자에는 세션의 client_id가 필요합니다.")


class PermissionDenied(Exception):
    """권한이 없는 행위자가 기능을 호출했을 때."""


def require(actor: Actor, *roles: Role) -> None:
    if actor.role not in roles:
        allowed = ", ".join(r.value for r in roles)
        raise PermissionDenied(f"{actor.role.value} 역할은 이 기능을 쓸 수 없습니다. 허용: {allowed}")
