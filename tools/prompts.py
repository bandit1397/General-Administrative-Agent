"""AI 지시문(프롬프트) 파일: knowledge/prompts/*.md

- 행정사가 문구를 고칠 수 있도록 지시문을 파일로 둡니다. 파일의 `---` 줄 아래가 지시문이고, 위쪽은 사람용 설명입니다.
- 파일이 없거나 지시문이 비어 있으면 프로그램에 들어 있는 기본 지시문을 씁니다.
- API 모드(실제 Claude)와 수동 모드(외부 AI에 복사해 쓰기)가 같은 지시문을 씁니다.
"""
from __future__ import annotations

from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "knowledge" / "prompts"
SEPARATOR = "\n---\n"


def get(name: str, default: str, directory: Path | None = None) -> str:
    path = (directory or PROMPTS_DIR) / f"{name}.md"
    try:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError:
        return default
    body = text.split(SEPARATOR, 1)[1] if SEPARATOR in text else ""
    return body.strip() or default


def combine(system: str, user: str, label: str = "자료") -> str:
    """수동 모드: 외부 AI 대화창에 한 번에 붙여 넣을 글."""
    return f"{system.strip()}\n\n──────── {label} ────────\n{user.strip()}\n"
