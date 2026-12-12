"""사무소 설정 파일(office.env) 읽기.

- 프로그램 폴더의 office.env 에 `이름=값` 줄로 사무소 정보를 적어 둡니다. '#' 줄은 설명입니다.
- 사무소 정보 항목만 받습니다. 암호화 키·비밀번호 같은 비밀 값은 이 파일에 넣어도 읽지 않습니다(환경변수로만).
- 이미 환경변수로 정한 값이 있으면 그 값이 우선합니다.
- office.env 는 GitHub 에 올라가지 않습니다(.gitignore). 예시는 office.env.example 을 보세요.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "office.env"
ALLOWED = {
    "GAA_OFFICE_NAME": "사무소 이름",
    "GAA_OFFICE_ADDRESS": "사무소 주소",
    "GAA_OFFICE_PHONE": "사무소 전화",
    "GAA_AGENT_REG_NO": "행정사 등록번호",
    "GAA_IMMIGRATION_OFFICE": "기본 관할 출입국·외국인관서",
    "GAA_ADMIN_ID": "행정사 이름(감사 기록·위임장)",
    "GAA_AI_MODE": "AI 모드(manual 이면 외부 AI 수동 모드)",
}


def load(path: Path | str | None = None) -> dict:
    """설정 파일을 읽어 환경변수에 넣습니다. {'applied': [...], 'ignored': [...]} 를 돌려줍니다."""
    p = Path(path) if path else DEFAULT_PATH
    result = {"applied": [], "ignored": []}
    try:
        text = p.read_text(encoding="utf-8-sig")       # 메모장이 붙이는 BOM 도 괜찮게
    except OSError:
        return result
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (s.strip() for s in line.split("=", 1))
        value = value.strip('"').strip("'")
        if key not in ALLOWED:
            result["ignored"].append(key)
            continue
        if value and not os.environ.get(key):
            os.environ[key] = value
            result["applied"].append(key)
    return result
