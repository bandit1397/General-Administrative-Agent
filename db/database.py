"""SQLite 연결과 공통 유틸리티."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
DEFAULT_DB_PATH = Path(__file__).with_name("office.db")


def connect(path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """DB에 연결하고 스키마를 적용합니다. 테스트에서는 ':memory:'를 씁니다."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """이전 버전 DB에 새 열을 더합니다 (CREATE TABLE IF NOT EXISTS 는 기존 표를 바꾸지 않으므로)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(clients)")}
    if "email" not in cols:
        conn.execute("ALTER TABLE clients ADD COLUMN email TEXT")
        conn.commit()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(case_messages)")}
    if cols and "kind" not in cols:
        conn.execute("ALTER TABLE case_messages ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat'")
        conn.execute("ALTER TABLE case_messages ADD COLUMN docs TEXT")
        conn.commit()


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def to_json(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def from_json(text: str | None):
    return None if text is None else json.loads(text)
