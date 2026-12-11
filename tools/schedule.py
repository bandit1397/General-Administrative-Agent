"""기한 관리: 체류 만료일, 허가기간 등."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from db.database import now
from security import audit_log
from security.roles import Actor, Role, require

ALERT_DAYS = (90, 60, 30)


def add_deadline(conn: sqlite3.Connection, actor: Actor, client_id: int, kind: str, due_date: str,
                 case_id: int | None = None, note: str | None = None) -> int:
    require(actor, Role.ADMIN, Role.SYSTEM)
    date.fromisoformat(due_date)
    with conn:
        cur = conn.execute(
            "INSERT INTO deadlines (client_id, case_id, kind, due_date, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (client_id, case_id, kind, due_date, note, now()),
        )
        audit_log.record(conn, actor, "deadline.add", f"deadline:{cur.lastrowid}", {"due": due_date})
    return cur.lastrowid


def due_within(conn: sqlite3.Connection, actor: Actor, days: int = 90, today: date | None = None) -> list[dict]:
    """만료일 캘린더: 오늘부터 days 일 안에 돌아오는 기한. 알림 구간(90/60/30일)을 붙입니다."""
    require(actor, Role.ADMIN, Role.SYSTEM)
    today = today or date.today()
    until = today + timedelta(days=days)
    rows = conn.execute(
        "SELECT d.*, c.name AS client_name FROM deadlines d JOIN clients c ON c.id = d.client_id"
        " WHERE d.due_date BETWEEN ? AND ? ORDER BY d.due_date",
        (today.isoformat(), until.isoformat())).fetchall()
    out = []
    for r in rows:
        left = (date.fromisoformat(r["due_date"]) - today).days
        bucket = next((d for d in sorted(ALERT_DAYS) if left <= d), None)
        out.append({"id": r["id"], "client_name": r["client_name"], "kind": r["kind"],
                    "due_date": r["due_date"], "days_left": left, "alert_bucket": bucket,
                    "case_id": r["case_id"]})
    return out
