"""사건 관리: 생성, 상태 이동, 진행상황 조회, 접수·결과 입력.

모든 상태 이동은 move() 를 거치며, move() 는 workflow.state_machine 규칙과 가드를 검사합니다.
공개 함수는 각각 하나의 트랜잭션입니다(실패하면 아무것도 저장되지 않습니다).
"""
from __future__ import annotations

import sqlite3
from datetime import date

from db.database import from_json, now, to_json
from security import audit_log
from security.roles import Actor, PermissionDenied, Role, require
from tools.service_catalog import get_card
from workflow.state_machine import State, TransitionError, check_transition

SYSTEM = Actor(Role.SYSTEM, "system")


class NotFound(Exception):
    pass


# ── 내부 도우미 (커밋하지 않음) ──────────────────────────────────────────

def _next_no(conn: sqlite3.Connection, prefix: str, column: str) -> str:
    year = date.today().year
    pattern = f"{prefix}-{year}-%"
    n = conn.execute(f"SELECT COUNT(*) FROM cases WHERE {column} LIKE ?", (pattern,)).fetchone()[0]
    return f"{prefix}-{year}-{n + 1:03d}"


def load(conn: sqlite3.Connection, case_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    if row is None:
        raise NotFound(f"사건 {case_id} 이(가) 없습니다.")
    return row


def assert_access(actor: Actor, case: sqlite3.Row) -> None:
    """고객은 자기 사건만 볼 수 있습니다."""
    if actor.role is Role.CLIENT and case["client_id"] != actor.client_id:
        raise PermissionDenied("다른 고객의 사건에는 접근할 수 없습니다.")


def build_context(conn: sqlite3.Connection, case: sqlite3.Row) -> dict:
    """가드 검사에 쓰는 사실들. 모두 DB에서 다시 읽습니다(AI 진술을 믿지 않습니다)."""
    cid = case["id"]
    q = lambda sql: conn.execute(sql, (cid,)).fetchone()[0]  # noqa: E731
    card = get_card(case["service_code"])
    accepted_or_submitted = {r[0] for r in conn.execute(
        "SELECT doc_type FROM documents WHERE case_id = ? AND status != 'rejected'", (cid,))}
    return {
        "has_quotation": q("SELECT COUNT(*) FROM quotations WHERE case_id = ?") > 0,
        "has_pending_approval": q("SELECT COUNT(*) FROM approvals WHERE case_id = ? AND status = 'pending'") > 0,
        "approval_approved": q("SELECT COUNT(*) FROM approvals WHERE case_id = ? AND status = 'approved'") > 0,
        "contract_signed": q("SELECT COUNT(*) FROM contracts WHERE case_id = ? AND signed_at IS NOT NULL") > 0,
        "payment_confirmed": q("SELECT COUNT(*) FROM payments WHERE case_id = ? AND confirmed_by IS NOT NULL") > 0,
        "documents_complete": set(card["documents"]) <= accepted_or_submitted,
        "receipt_no": case["receipt_no"],
        "result": case["result"],
    }


def move(conn: sqlite3.Connection, actor: Actor, case_id: int, target: State, note: str | None = None) -> None:
    case = load(conn, case_id)
    assert_access(actor, case)
    current = State(case["state"])
    check_transition(current, target, actor.role, build_context(conn, case))
    ts = now()
    if target is State.PAID and case["case_no"] is None:
        conn.execute("UPDATE cases SET case_no = ? WHERE id = ?", (_next_no(conn, "IM", "case_no"), case_id))
    conn.execute("UPDATE cases SET state = ?, updated_at = ? WHERE id = ?", (target.value, ts, case_id))
    conn.execute(
        "INSERT INTO case_events (case_id, from_state, to_state, actor_role, actor_id, note, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (case_id, current.value, target.value, actor.role.value, actor.actor_id, note, ts),
    )
    audit_log.record(conn, actor, "case.move", f"case:{case_id}",
                     {"from": current.value, "to": target.value, "note": note})


# 이 단계까지 온 사건은 끝난 것으로 보고, 같은 업무의 새 사건(예: 다음 연장)을 열 수 있게 합니다.
CLOSED_STATES = {State.REJECTED.value, State.CANCELLED.value, State.RESULT_NOTIFIED.value, State.AFTERCARE.value}


def active_case(conn: sqlite3.Connection, client_id: int, service_code: str) -> sqlite3.Row | None:
    marks = ",".join("?" * len(CLOSED_STATES))
    return conn.execute(
        f"SELECT * FROM cases WHERE client_id = ? AND service_code = ? AND state NOT IN ({marks}) ORDER BY id LIMIT 1",
        (client_id, service_code, *CLOSED_STATES)).fetchone()


# ── 공개 도구 ──────────────────────────────────────────────────────────

def open_case(conn: sqlite3.Connection, actor: Actor, client_id: int, service_code: str) -> dict:
    """새 상담 사건을 엽니다. 고객은 자기 이름으로만 열 수 있습니다."""
    require(actor, Role.AI, Role.SYSTEM, Role.ADMIN, Role.CLIENT)
    if actor.role is Role.CLIENT and actor.client_id != client_id:
        raise PermissionDenied("다른 고객 명의로 사건을 열 수 없습니다.")
    get_card(service_code)  # 등록된 업무인지 확인
    with conn:
        dup = active_case(conn, client_id, service_code)
        if dup is not None:
            raise TransitionError(
                f"이 고객에게는 같은 업무의 진행 중 사건 {dup['request_no']}(사건 ID {dup['id']}, {dup['state']})이"
                " 이미 있습니다. 새 사건을 만들지 말고 그 사건을 이어서 처리하세요.")
        ts = now()
        request_no = _next_no(conn, "REQ", "request_no")
        cur = conn.execute(
            "INSERT INTO cases (request_no, client_id, service_code, state, intake, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (request_no, client_id, service_code, State.INQUIRY.value, to_json({}), ts, ts),
        )
        case_id = cur.lastrowid
        conn.execute(
            "INSERT INTO case_events (case_id, from_state, to_state, actor_role, actor_id, created_at)"
            " VALUES (?, NULL, ?, ?, ?, ?)",
            (case_id, State.INQUIRY.value, actor.role.value, actor.actor_id, ts),
        )
        audit_log.record(conn, actor, "case.open", f"case:{case_id}", {"service_code": service_code})
    return {"case_id": case_id, "request_no": request_no, "state": State.INQUIRY.value}


def transition(conn: sqlite3.Connection, actor: Actor, case_id: int, target: State, note: str | None = None) -> dict:
    with conn:
        move(conn, actor, case_id, target, note)
    return get_case_status(conn, actor, case_id)


def save_intake(conn: sqlite3.Connection, actor: Actor, case_id: int, values: dict) -> dict:
    """상담에서 모은 정보를 사건에 합쳐 저장합니다. 문의 단계였다면 상담중으로 넘깁니다."""
    require(actor, Role.AI, Role.SYSTEM, Role.ADMIN)
    with conn:
        case = load(conn, case_id)
        if State(case["state"]) not in (State.INQUIRY, State.CONSULTING):
            raise TransitionError(f"'{case['state']}' 단계에서는 상담 정보를 바꿀 수 없습니다.")
        intake = from_json(case["intake"]) or {}
        intake.update(values)
        conn.execute("UPDATE cases SET intake = ?, updated_at = ? WHERE id = ?", (to_json(intake), now(), case_id))
        audit_log.record(conn, actor, "case.intake", f"case:{case_id}", {"fields": sorted(values)})
        if State(case["state"]) is State.INQUIRY:
            move(conn, actor, case_id, State.CONSULTING)
    return intake


def get_case_status(conn: sqlite3.Connection, actor: Actor, case_id: int) -> dict:
    """진행상황 조회 (A등급). 고객에게는 내부 담당자 정보를 빼고 보여 줍니다."""
    case = load(conn, case_id)
    assert_access(actor, case)
    events = conn.execute(
        "SELECT from_state, to_state, actor_role, actor_id, note, created_at FROM case_events"
        " WHERE case_id = ? ORDER BY id", (case_id,)).fetchall()
    timeline = []
    for e in events:
        item = {"state": e["to_state"], "at": e["created_at"]}
        if actor.role is not Role.CLIENT:
            item.update(actor_role=e["actor_role"], actor_id=e["actor_id"], note=e["note"])
        timeline.append(item)
    return {
        "case_id": case["id"],
        "request_no": case["request_no"],
        "case_no": case["case_no"],
        "service_code": case["service_code"],
        "state": case["state"],
        "receipt_no": case["receipt_no"],
        "result": case["result"],
        "timeline": timeline,
    }


def file_case(conn: sqlite3.Connection, actor: Actor, case_id: int, receipt_no: str) -> dict:
    """행정사가 출입국에 접수한 뒤 접수번호를 입력합니다 (D등급)."""
    require(actor, Role.ADMIN)
    if not receipt_no.strip():
        raise ValueError("접수번호가 비어 있습니다.")
    with conn:
        conn.execute("UPDATE cases SET receipt_no = ? WHERE id = ?", (receipt_no.strip(), case_id))
        move(conn, actor, case_id, State.FILED, f"접수번호 {receipt_no.strip()}")
        move(conn, actor, case_id, State.UNDER_EXAMINATION)
    return get_case_status(conn, actor, case_id)


def record_result(conn: sqlite3.Connection, actor: Actor, case_id: int, result: str,
                  permit_until: str | None = None) -> dict:
    """행정사가 실제 허가 결과를 입력합니다 (D등급). 허가기간이 있으면 사후관리로 넘깁니다."""
    require(actor, Role.ADMIN)
    if not result.strip():
        raise ValueError("결과가 비어 있습니다.")
    with conn:
        conn.execute("UPDATE cases SET result = ? WHERE id = ?", (result.strip(), case_id))
        move(conn, actor, case_id, State.RESULT_NOTIFIED, result.strip())
        if permit_until:
            case = load(conn, case_id)
            date.fromisoformat(permit_until)  # 형식 검사
            conn.execute(
                "INSERT INTO deadlines (client_id, case_id, kind, due_date, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (case["client_id"], case_id, "허가기간 만료", permit_until, result.strip(), now()),
            )
            move(conn, SYSTEM, case_id, State.AFTERCARE, "허가기간 관리 등록")
    return get_case_status(conn, actor, case_id)
