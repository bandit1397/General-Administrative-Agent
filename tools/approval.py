"""행정사 승인 요청과 결정.

AI는 request_approval 만 할 수 있습니다. decide 는 행정사(D등급) 전용입니다.
AI 없이 행정사가 직접 상담한 경우에는 행정사도 request_approval 로 승인함에 올릴 수 있습니다.
"""
from __future__ import annotations

import sqlite3

from db.database import from_json, now, to_json
from security import audit_log
from security.roles import Actor, Role, require
from tools import case as case_tool
from tools.visa_check import check_eligibility
from workflow.state_machine import State, TransitionError

DECISIONS = {"approve": ("approved", State.APPROVED),
             "revise": ("revise", State.CONSULTING),
             "reject": ("rejected", State.REJECTED)}


def request_approval(conn: sqlite3.Connection, actor: Actor, case_id: int, summary: str) -> dict:
    """견적까지 끝난 사건을 행정사 승인함에 올립니다. 요건 검토 결과를 함께 붙입니다."""
    require(actor, Role.AI, Role.SYSTEM, Role.ADMIN)
    if not summary.strip():
        raise ValueError("상담 요약이 비어 있습니다.")
    with conn:
        case = case_tool.load(conn, case_id)
        if State(case["state"]) is not State.QUOTED:
            raise TransitionError("견적을 안내한 뒤에만 승인을 요청할 수 있습니다.")
        eligibility = check_eligibility(case["service_code"], from_json(case["intake"]) or {})
        cur = conn.execute(
            "INSERT INTO approvals (case_id, summary, eligibility, requested_at) VALUES (?, ?, ?, ?)",
            (case_id, summary.strip(), to_json(eligibility), now()),
        )
        audit_log.record(conn, actor, "approval.request", f"approval:{cur.lastrowid}")
        case_tool.move(conn, actor, case_id, State.APPROVAL_PENDING)
    return {"approval_id": cur.lastrowid, "eligibility_overall": eligibility["overall"]}


def pending(conn: sqlite3.Connection, actor: Actor) -> list[dict]:
    """행정사 승인함."""
    require(actor, Role.ADMIN)
    rows = conn.execute(
        "SELECT a.id, a.case_id, a.summary, a.eligibility, a.requested_at, c.request_no, c.service_code,"
        " cl.name AS client_name FROM approvals a JOIN cases c ON c.id = a.case_id"
        " JOIN clients cl ON cl.id = c.client_id WHERE a.status = 'pending' ORDER BY a.id").fetchall()
    return [{**dict(r), "eligibility": from_json(r["eligibility"])} for r in rows]


def decide(conn: sqlite3.Connection, actor: Actor, approval_id: int, decision: str, note: str | None = None) -> dict:
    require(actor, Role.ADMIN)
    if decision not in DECISIONS:
        raise ValueError(f"decision 은 {sorted(DECISIONS)} 중 하나여야 합니다.")
    status, target = DECISIONS[decision]
    with conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        if row is None:
            raise LookupError(f"승인 요청 {approval_id} 이(가) 없습니다.")
        if row["status"] != "pending":
            raise TransitionError("이미 처리된 승인 요청입니다.")
        conn.execute(
            "UPDATE approvals SET status = ?, decided_by = ?, decision_note = ?, decided_at = ? WHERE id = ?",
            (status, actor.actor_id, note, now(), approval_id),
        )
        audit_log.record(conn, actor, f"approval.{decision}", f"approval:{approval_id}", {"note": note})
        case_tool.move(conn, actor, row["case_id"], target, note)
    return case_tool.get_case_status(conn, actor, row["case_id"])
