"""감사 기록: 모든 쓰기 행동을 남깁니다."""
from __future__ import annotations

import sqlite3

from db.database import now, to_json
from security.roles import Actor


def record(conn: sqlite3.Connection, actor: Actor, action: str, target: str | None = None,
           detail: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor_role, actor_id, action, target, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (actor.role.value, actor.actor_id, action, target, to_json(detail), now()),
    )
