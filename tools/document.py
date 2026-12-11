"""제출 서류 관리. 필수 서류가 모두 모이면 시스템이 행정사검토 단계로 넘깁니다."""
from __future__ import annotations

import sqlite3

from db.database import now
from security import audit_log
from security.roles import Actor, Role, require
from tools import case as case_tool
from tools.service_catalog import get_card
from workflow.state_machine import State, TransitionError


def check_documents(conn: sqlite3.Connection, actor: Actor, case_id: int) -> dict:
    """서류 제출 현황 (A등급)."""
    case = case_tool.load(conn, case_id)
    case_tool.assert_access(actor, case)
    required = get_card(case["service_code"])["documents"]
    rows = {r["doc_type"]: r for r in conn.execute(
        "SELECT doc_type, status, note FROM documents WHERE case_id = ?", (case_id,))}
    items = []
    for doc in required:
        r = rows.get(doc)
        items.append({"doc_type": doc, "status": r["status"] if r else "미제출",
                      "note": r["note"] if r else None})
    done = sum(1 for i in items if i["status"] in ("submitted", "accepted"))
    return {"items": items, "submitted": done, "required": len(required),
            "percent": round(done * 100 / len(required)) if required else 100,
            "missing": [i["doc_type"] for i in items if i["status"] not in ("submitted", "accepted")]}


def submit_document(conn: sqlite3.Connection, actor: Actor, case_id: int, doc_type: str,
                    file_path: str | None = None) -> dict:
    require(actor, Role.CLIENT, Role.AI, Role.ADMIN)
    with conn:
        case = case_tool.load(conn, case_id)
        case_tool.assert_access(actor, case)
        if State(case["state"]) is not State.COLLECTING_DOCS:
            raise TransitionError("서류수집 단계에서만 서류를 받을 수 있습니다.")
        if doc_type not in get_card(case["service_code"])["documents"]:
            raise ValueError(f"이 업무의 필요 서류가 아닙니다: {doc_type}")
        conn.execute(
            "INSERT INTO documents (case_id, doc_type, file_path, status, created_at) VALUES (?, ?, ?, 'submitted', ?)"
            " ON CONFLICT(case_id, doc_type) DO UPDATE SET file_path = excluded.file_path,"
            " status = 'submitted', note = NULL, created_at = excluded.created_at",
            (case_id, doc_type, file_path, now()),
        )
        audit_log.record(conn, actor, "document.submit", f"case:{case_id}", {"doc_type": doc_type})
        if case_tool.build_context(conn, case)["documents_complete"]:
            case_tool.move(conn, case_tool.SYSTEM, case_id, State.REVIEW, "필수 서류 제출 완료")
    return check_documents(conn, actor, case_id)


def reject_document(conn: sqlite3.Connection, actor: Actor, case_id: int, doc_type: str, note: str) -> dict:
    """행정사가 부적합 서류를 반려합니다. 검토 단계였다면 서류수집으로 되돌립니다."""
    require(actor, Role.ADMIN)
    with conn:
        cur = conn.execute("UPDATE documents SET status = 'rejected', note = ? WHERE case_id = ? AND doc_type = ?",
                           (note, case_id, doc_type))
        if cur.rowcount == 0:
            raise LookupError(f"제출되지 않은 서류입니다: {doc_type}")
        audit_log.record(conn, actor, "document.reject", f"case:{case_id}", {"doc_type": doc_type, "note": note})
        if State(case_tool.load(conn, case_id)["state"]) is State.REVIEW:
            case_tool.move(conn, actor, case_id, State.COLLECTING_DOCS, f"서류 보완: {doc_type}")
    return check_documents(conn, actor, case_id)
