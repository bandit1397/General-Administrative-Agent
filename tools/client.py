"""고객 관리. 고유식별정보는 암호화해 저장하고, 조회 시에는 가린 값만 돌려줍니다."""
from __future__ import annotations

import sqlite3

from db.database import now
from security import audit_log, crypto
from security.masking import mask_passport
from security.roles import Actor, PermissionDenied, Role, require


def create_client(conn: sqlite3.Connection, actor: Actor, name: str, *, nationality: str | None = None,
                  language: str = "ko", phone: str | None = None, passport_no: str | None = None,
                  alien_reg_no: str | None = None, consent: bool = False) -> int:
    require(actor, Role.AI, Role.SYSTEM, Role.ADMIN)
    if not consent:
        raise ValueError("개인정보 수집·이용 동의 없이 고객을 등록할 수 없습니다.")
    if not name.strip():
        raise ValueError("이름이 비어 있습니다.")
    with conn:
        ts = now()
        cur = conn.execute(
            "INSERT INTO clients (name, nationality, language, phone, passport_no_enc, alien_reg_no_enc,"
            " consent_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (name.strip(), nationality, language, phone, crypto.encrypt(passport_no),
             crypto.encrypt(alien_reg_no), ts, ts),
        )
        audit_log.record(conn, actor, "client.create", f"client:{cur.lastrowid}")
    return cur.lastrowid


def get_client(conn: sqlite3.Connection, actor: Actor, client_id: int) -> dict:
    """고객 정보 조회. 여권번호는 가려서 돌려줍니다(원문 복호화는 이 함수가 하지 않습니다)."""
    if actor.role is Role.CLIENT and actor.client_id != client_id:
        raise PermissionDenied("다른 고객의 정보에는 접근할 수 없습니다.")
    row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if row is None:
        raise LookupError(f"고객 {client_id} 이(가) 없습니다.")
    passport = crypto.decrypt(row["passport_no_enc"])
    return {
        "id": row["id"],
        "name": row["name"],
        "nationality": row["nationality"],
        "language": row["language"],
        "passport_no_masked": mask_passport(passport) if passport else None,
        "has_alien_reg_no": row["alien_reg_no_enc"] is not None,
        "consent_at": row["consent_at"],
    }
