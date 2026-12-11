"""결제 관리.

고객이 "입금했어요"라고 하면 report_payment 로 '확인 대기' 기록만 남깁니다.
실제 입금 확인(confirm_payment)은 행정사만 하며, 그때 사건번호가 붙습니다.
"""
from __future__ import annotations

import sqlite3

from db.database import now
from security import audit_log
from security.roles import Actor, Role, require
from tools import case as case_tool
from tools.contract import latest_quotation
from workflow.state_machine import State, TransitionError


def report_payment(conn: sqlite3.Connection, actor: Actor, case_id: int, amount: int, method: str,
                   reference: str | None = None) -> dict:
    require(actor, Role.CLIENT, Role.AI, Role.SYSTEM)
    with conn:
        case = case_tool.load(conn, case_id)
        case_tool.assert_access(actor, case)
        if State(case["state"]) is not State.CONTRACTED:
            raise TransitionError("계약 체결 후에만 입금을 접수할 수 있습니다.")
        if amount <= 0:
            raise ValueError("금액이 올바르지 않습니다.")
        cur = conn.execute(
            "INSERT INTO payments (case_id, amount, method, reference, created_at) VALUES (?, ?, ?, ?, ?)",
            (case_id, amount, method, reference, now()),
        )
        audit_log.record(conn, actor, "payment.report", f"payment:{cur.lastrowid}", {"amount": amount})
    return {"payment_id": cur.lastrowid, "status": "확인 대기"}


def check_payment(conn: sqlite3.Connection, actor: Actor, case_id: int) -> dict:
    """결제 상태 조회 (A등급). 확인된 입금만 '확인 완료'입니다."""
    case = case_tool.load(conn, case_id)
    case_tool.assert_access(actor, case)
    quote = latest_quotation(conn, case_id)
    rows = conn.execute("SELECT amount, confirmed_by FROM payments WHERE case_id = ?", (case_id,)).fetchall()
    confirmed = sum(r["amount"] for r in rows if r["confirmed_by"])
    reported = sum(r["amount"] for r in rows if not r["confirmed_by"])
    due = quote["total"] if quote else None
    if due is not None and confirmed >= due:
        status = "확인 완료"
    elif reported:
        status = "확인 대기"
    else:
        status = "입금 전"
    return {"status": status, "amount_due": due, "confirmed": confirmed, "awaiting_confirmation": reported}


def confirm_payment(conn: sqlite3.Connection, actor: Actor, payment_id: int) -> dict:
    """행정사가 통장·결제 기록을 보고 입금을 확정합니다 (D등급)."""
    require(actor, Role.ADMIN)
    with conn:
        row = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if row is None:
            raise LookupError(f"결제 {payment_id} 이(가) 없습니다.")
        if row["confirmed_by"]:
            raise TransitionError("이미 확인된 입금입니다.")
        quote = latest_quotation(conn, row["case_id"])
        if quote is None or row["amount"] != quote["total"]:
            raise ValueError(f"입금액 {row['amount']:,}원이 견적 합계와 다릅니다. 금액을 확인해 주세요.")
        conn.execute("UPDATE payments SET confirmed_by = ?, confirmed_at = ? WHERE id = ?",
                     (actor.actor_id, now(), payment_id))
        audit_log.record(conn, actor, "payment.confirm", f"payment:{payment_id}")
        case_tool.move(conn, actor, row["case_id"], State.PAID)
        case_tool.move(conn, case_tool.SYSTEM, row["case_id"], State.COLLECTING_DOCS)
    return case_tool.get_case_status(conn, actor, row["case_id"])
