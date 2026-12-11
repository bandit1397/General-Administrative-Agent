"""서류 파일 보관.

- PDF·JPG·PNG만 받습니다. 확장자가 아니라 파일 앞부분(시그니처)으로 형식을 확인합니다.
- 파일은 GAA_SECRET_KEY 로 암호화해 업로드 폴더(GAA_UPLOAD_DIR, 기본 uploads/)에 저장합니다.
- 고객은 자기 사건에만, 서류수집 단계에서만 올릴 수 있습니다(document.submit_document 규칙).
- 파일을 열어 본 기록도 감사 로그에 남깁니다.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
from pathlib import Path

from db.database import now
from security import audit_log
from security.crypto import _fernet
from security.roles import Actor, Role, require
from tools import case as case_tool
from tools import document

MAX_BYTES = 10 * 1024 * 1024
SIGNATURES = (
    (b"%PDF-", "application/pdf", "pdf"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
)
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "uploads"


class FileRejected(ValueError):
    """형식·크기가 맞지 않는 파일."""


def upload_dir() -> Path:
    return Path(os.environ.get("GAA_UPLOAD_DIR") or DEFAULT_DIR)


def detect(data: bytes) -> tuple[str, str]:
    for magic, mime, ext in SIGNATURES:
        if data.startswith(magic):
            return mime, ext
    raise FileRejected("PDF, JPG, PNG 파일만 올릴 수 있습니다.")


def _clean_name(name: str | None) -> str:
    name = os.path.basename((name or "").replace("\\", "/"))
    name = re.sub(r"[\x00-\x1f]", "", name).strip()
    return name[:120] or "file"


def store(conn: sqlite3.Connection, actor: Actor, case_id: int, doc_type: str, filename: str | None,
          data: bytes) -> dict:
    """파일을 검사·암호화해 저장하고 서류 제출로 기록합니다. 실패하면 파일도 남기지 않습니다."""
    require(actor, Role.CLIENT, Role.ADMIN)
    if not data:
        raise FileRejected("빈 파일입니다.")
    if len(data) > MAX_BYTES:
        raise FileRejected("파일이 10MB보다 큽니다.")
    mime, _ext = detect(data)
    folder = upload_dir() / str(int(case_id))
    folder.mkdir(parents=True, exist_ok=True)
    stored = secrets.token_hex(16)
    path = folder / f"{stored}.bin"
    path.write_bytes(_fernet().encrypt(data))
    try:
        result = document.submit_document(conn, actor, case_id, doc_type, f"upload:{stored}")
        with conn:
            conn.execute(
                "INSERT INTO uploads (case_id, doc_type, stored_name, original_name, content_type, size, sha256,"
                " actor_role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (case_id, doc_type, stored, _clean_name(filename), mime, len(data),
                 hashlib.sha256(data).hexdigest(), actor.role.value, now()))
            audit_log.record(conn, actor, "document.upload", f"case:{case_id}",
                             {"doc_type": doc_type, "size": len(data), "type": mime})
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return result


def latest_uploads(conn: sqlite3.Connection, case_id: int) -> dict[str, dict]:
    """서류 종류별 가장 최근 업로드 정보."""
    rows = conn.execute("SELECT * FROM uploads WHERE case_id = ? ORDER BY id", (case_id,)).fetchall()
    return {r["doc_type"]: dict(r) for r in rows}


def open_file(conn: sqlite3.Connection, actor: Actor, case_id: int, stored_name: str) -> tuple[bytes, dict]:
    """파일을 복호화해 돌려줍니다. 행정사 또는 사건 당사자만 열 수 있습니다."""
    require(actor, Role.ADMIN, Role.CLIENT)
    case_tool.assert_access(actor, case_tool.load(conn, case_id))
    row = conn.execute("SELECT * FROM uploads WHERE case_id = ? AND stored_name = ?",
                       (case_id, stored_name)).fetchone()
    if row is None:
        raise LookupError("파일이 없습니다.")
    data = _fernet().decrypt((upload_dir() / str(int(case_id)) / f"{row['stored_name']}.bin").read_bytes())
    with conn:
        audit_log.record(conn, actor, "document.view", f"case:{case_id}", {"doc_type": row["doc_type"]})
    return data, dict(row)
