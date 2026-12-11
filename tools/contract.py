"""견적과 위임계약서."""
from __future__ import annotations

import sqlite3

from db.database import from_json, now, to_json
from security import audit_log
from security.roles import Actor, PermissionDenied, Role, require
from tools import case as case_tool
from tools.fee import format_won, get_fee
from workflow.state_machine import State, TransitionError

NO_GUARANTEE = "출입국·외국인관서의 허가 결과를 보장하지 않습니다."


def create_quotation(conn: sqlite3.Connection, actor: Actor, case_id: int) -> dict:
    """요금표로 견적을 만들고 사건을 견적발송 단계로 넘깁니다 (금액은 AI가 정하지 않습니다)."""
    require(actor, Role.AI, Role.SYSTEM, Role.ADMIN)
    with conn:
        case = case_tool.load(conn, case_id)
        if State(case["state"]) is not State.CONSULTING:
            raise TransitionError("상담중 단계에서만 견적을 만들 수 있습니다.")
        fee = get_fee(case["service_code"])
        cur = conn.execute(
            "INSERT INTO quotations (case_id, service_fee, vat, total, gov_fee_note, scope, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (case_id, fee["service_fee"], fee["vat"], fee["total"], fee["gov_fee_note"],
             to_json(fee["scope"]), now()),
        )
        audit_log.record(conn, actor, "quotation.create", f"quotation:{cur.lastrowid}", {"total": fee["total"]})
        case_tool.move(conn, actor, case_id, State.QUOTED)
    return {"quotation_id": cur.lastrowid, **fee}


def latest_quotation(conn: sqlite3.Connection, case_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM quotations WHERE case_id = ? ORDER BY id DESC LIMIT 1",
                        (case_id,)).fetchone()


def generate_contract(conn: sqlite3.Connection, actor: Actor, case_id: int, office_name: str) -> dict:
    """행정사 승인이 끝난 사건에 대해서만 위임계약서를 만듭니다."""
    require(actor, Role.AI, Role.SYSTEM, Role.ADMIN)
    with conn:
        case = case_tool.load(conn, case_id)
        if State(case["state"]) is not State.APPROVED:
            raise TransitionError("행정사 수임 승인 전에는 계약서를 만들 수 없습니다.")
        quote = latest_quotation(conn, case_id)
        client = conn.execute("SELECT name FROM clients WHERE id = ?", (case["client_id"],)).fetchone()
        scope = ", ".join(from_json(quote["scope"]) or [])
        body = "\n".join([
            "행정업무 위임계약서",
            f"위임인: {client['name']}",
            f"수임인: {office_name}",
            f"위임 업무: {get_fee(case['service_code'])['service_name']}",
            f"업무 범위: {scope}",
            f"수임료: {format_won(quote['total'])} (대행 보수 {format_won(quote['service_fee'])},"
            f" 부가세 {format_won(quote['vat'])})",
            f"정부 수수료: {quote['gov_fee_note']}",
            f"유의사항: {NO_GUARANTEE}",
        ])
        cur = conn.execute(
            "INSERT INTO contracts (case_id, quotation_id, body, created_at) VALUES (?, ?, ?, ?)",
            (case_id, quote["id"], body, now()),
        )
        audit_log.record(conn, actor, "contract.generate", f"contract:{cur.lastrowid}")
    return {"contract_id": cur.lastrowid, "body": body}


def sign_contract(conn: sqlite3.Connection, actor: Actor, contract_id: int) -> dict:
    """고객 서명(0단계에서는 서명 완료 기록만). 서명되면 시스템이 계약완료로 넘깁니다."""
    require(actor, Role.CLIENT, Role.SYSTEM)
    with conn:
        row = conn.execute(
            "SELECT ct.*, c.client_id FROM contracts ct JOIN cases c ON c.id = ct.case_id WHERE ct.id = ?",
            (contract_id,)).fetchone()
        if row is None:
            raise LookupError(f"계약서 {contract_id} 이(가) 없습니다.")
        if actor.role is Role.CLIENT and actor.client_id != row["client_id"]:
            raise PermissionDenied("본인의 계약서만 서명할 수 있습니다.")
        if row["signed_at"]:
            raise TransitionError("이미 서명된 계약서입니다.")
        conn.execute("UPDATE contracts SET signed_at = ? WHERE id = ?", (now(), contract_id))
        audit_log.record(conn, actor, "contract.sign", f"contract:{contract_id}")
        case_tool.move(conn, case_tool.SYSTEM, row["case_id"], State.CONTRACTED, "전자서명 완료")
    return case_tool.get_case_status(conn, actor, row["case_id"])
