"""LLM으로 보내기 전에 고유식별정보를 가립니다."""
from __future__ import annotations

import re

# 외국인등록번호·주민등록번호 형식: 6자리-7자리
_REG_NO = re.compile(r"\b(\d{6})[-\s]?(\d)\d{6}\b")
# 여권번호: 영문 1~2자 + 숫자 7~8자 (국가별로 다르므로 넓게 잡습니다)
_PASSPORT = re.compile(r"\b([A-Z]{1,2}\d{3})\d{4,5}\b")
# 전화번호: 010-1234-5678 등
_PHONE = re.compile(r"\b(01[016789])[-\s]?(\d{3,4})[-\s]?(\d{4})\b")


def mask_passport(value: str) -> str:
    value = value.strip()
    if len(value) <= 5:
        return "*" * len(value)
    return value[:5] + "*" * (len(value) - 5)


def mask_text(text: str) -> str:
    """자유 텍스트 안의 등록번호·여권번호·전화번호를 가립니다."""
    text = _REG_NO.sub(lambda m: f"{m.group(1)}-{m.group(2)}******", text)
    text = _PASSPORT.sub(lambda m: m.group(1) + "*" * (len(m.group(0)) - len(m.group(1))), text)
    text = _PHONE.sub(lambda m: f"{m.group(1)}-****-{m.group(3)}", text)
    return text
