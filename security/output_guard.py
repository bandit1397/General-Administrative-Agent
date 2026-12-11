"""AI 답변에서 허가를 보장·단정하는 표현을 찾아냅니다.

답변을 몰래 고치지 않고, 찾은 표현을 경고로 함께 보여 줍니다. 행정사가 보고 판단합니다.
"""
from __future__ import annotations

import re

_PATTERNS = [
    (re.compile(r"허가\s*(를|가)?\s*보장"), "허가 보장"),
    (re.compile(r"100\s*%\s*(허가|승인|가능)"), "100% 단정"),
    (re.compile(r"무조건\s*(허가|승인|가능|됩니다)"), "무조건 단정"),
    (re.compile(r"(반드시|틀림없이|확실히)\s*(허가|승인)\s*(됩|받|나옵)"), "허가 단정"),
    (re.compile(r"guarantee", re.IGNORECASE), "guarantee"),
]


def check_output(text: str) -> list[str]:
    found = []
    for pattern, label in _PATTERNS:
        if pattern.search(text):
            found.append(f"금지 표현 의심: {label}")
    return found
