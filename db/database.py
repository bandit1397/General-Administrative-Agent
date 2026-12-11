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
    return conn


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def to_json(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def from_json(text: str | None):
    return None if text is None else json.loads(text)
