"""고객 창구: 상담 신청 접수와 포털 접속 코드.

- 상담 신청은 웹 양식(동의 체크박스 포함)으로만 들어옵니다. AI는 고객을 등록할 수 없습니다.
- 접속 코드는 고객이 자기 사건을 조회할 때 씁니다. DB에는 해시만 저장합니다.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3

from db.database import now, to_json
from security import audit_log
from security.masking import mask_text
from security.roles import Actor, Role, require
from tools import case as case_tool
from tools.client import create_client
from tools.service_catalog import get_card

WEB = Actor(Role.SYSTEM, "web")
LANGUAGES = {"ko", "en", "vi", "zh"}
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 헷갈리는 글자(0/O, 1/I) 제외


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().replace("-", "").encode()).hexdigest()


def _new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


def issue_token(conn: sqlite3.Connection, actor: Actor, client_id: int) -> str:
    """접속 코드를 새로 만듭니다. 이전 코드는 폐기합니다. 원문 코드는 이때 한 번만 보입니다."""
    require(actor, Role.ADMIN, Role.SYSTEM)
    if conn.execute("SELECT 1 FROM clients WHERE id = ?", (client_id,)).fetchone() is None:
        raise LookupError(f"고객 {client_id} 이(가) 없습니다.")
    code = _new_code()
    with conn:
        conn.execute("UPDATE portal_tokens SET revoked_at = ? WHERE client_id = ? AND revoked_at IS NULL",
                     (now(), client_id))
        conn.execute("INSERT INTO portal_tokens (client_id, token_hash, created_by, created_at) VALUES (?, ?, ?, ?)",
                     (client_id, _hash(code), actor.actor_id, now()))
        audit_log.record(conn, actor, "portal.issue_token", f"client:{client_id}")
    return code


def resolve_token(conn: sqlite3.Connection, code: str) -> int | None:
    if not code or len(code) > 40:
        return None
    row = conn.execute("SELECT client_id FROM portal_tokens WHERE token_hash = ? AND revoked_at IS NULL",
                       (_hash(code),)).fetchone()
    return row["client_id"] if row else None


def submit_inquiry(conn: sqlite3.Connection, *, name: str, phone: str, language: str, service_code: str,
                   message: str, consent: bool, nationality: str | None = None,
                   transcript: list[tuple[str, str]] | None = None, email: str | None = None) -> dict:
    """웹 상담 신청: 고객 등록 → 사건(문의) 생성 → 대화 기록 첨부 → 접속 코드 발급."""
    if not consent:
        raise ValueError("개인정보 수집·이용에 동의해야 신청할 수 있습니다.")
    name, phone, message = name.strip(), phone.strip(), message.strip()
    if not (1 <= len(name) <= 100) or not (5 <= len(phone) <= 30) or len(message) > 2000:
        raise ValueError("입력값을 확인해 주세요.")
    if language not in LANGUAGES:
        language = "ko"
    get_card(service_code)
    client_id = create_client(conn, WEB, name, nationality=(nationality or None), language=language,
                              phone=phone, consent=True, email=email)
    opened = case_tool.open_case(conn, WEB, client_id, service_code)
    with conn:
        rows = [("client", mask_text(message))] if message else []
        rows += [(who, mask_text(text)) for who, text in (transcript or [])][-40:]
        for speaker, text in rows:
            conn.execute("INSERT INTO consultations (case_id, speaker, message, extracted, created_at)"
                         " VALUES (?, ?, ?, ?, ?)",
                         (opened["case_id"], speaker, text[:4000], to_json({"channel": "web"}), now()))
    code = issue_token(conn, WEB, client_id)
    return {"request_no": opened["request_no"], "case_id": opened["case_id"], "client_id": client_id,
            "access_code": code}


def web_inquiries(conn: sqlite3.Connection, actor: Actor) -> list[dict]:
    """행정사용: 웹으로 들어와 아직 문의 단계인 사건."""
    require(actor, Role.ADMIN)
    rows = conn.execute(
        "SELECT c.id AS case_id, c.request_no, c.service_code, c.created_at, cl.name, cl.language, cl.phone,"
        " (SELECT message FROM consultations WHERE case_id = c.id ORDER BY id LIMIT 1) AS first_message"
        " FROM cases c JOIN clients cl ON cl.id = c.client_id"
        " WHERE c.state = '문의' AND EXISTS (SELECT 1 FROM consultations s WHERE s.case_id = c.id)"
        " ORDER BY c.id").fetchall()
    return [dict(r) for r in rows]
