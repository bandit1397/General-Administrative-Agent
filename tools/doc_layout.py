"""서류 본문(글)을 인쇄·Word 모양으로 나눕니다.

위임장은 사무실 서식 모양을 따릅니다: 바탕체, 제목 가운데, '구분 | 내용' 표(회색 머리줄), 위임 문장 양쪽 맞춤,
날짜 가운데, '(서명)' 줄 오른쪽, '… 귀중' 가운데 굵게. 다른 서류는 첫 줄 제목, '■' 줄 굵게, 나머지는 그대로입니다.
"""
from __future__ import annotations

import re

DATE = re.compile(r"^\d{4}\s*[.년]\s*\d{1,2}\s*[.월]\s*\d{1,2}\s*[.일]?$")
ROW = re.compile(r"^([^|]{1,30}?)\s*\|\s*(.*)$")
HEAD = re.compile(r"^\[([^\]]{1,40})\]$")

# 서류 종류별 모양 (글꼴, 크기는 반 포인트 단위)
STYLES = {
    "poa": {"font": "Batang", "font_ko": "바탕", "body": 24, "title": 40, "table": 21, "to": 28},
    "default": {"font": "Malgun Gothic", "font_ko": "맑은 고딕", "body": 23, "title": 36, "table": 21, "to": 28},
}


def style_for(kind: str) -> dict:
    return STYLES.get(kind, STYLES["default"])


def blocks(body: str, kind: str = "") -> list[dict]:
    """[{'type': title|heading|table|para|blank, 'text', 'align', 'bold', 'rows'}]"""
    lines = body.replace("\r\n", "\n").split("\n")
    out: list[dict] = []
    first = True
    for line in lines:
        s = line.strip()
        if first and s:
            out.append({"type": "title", "text": s})
            first = False
            continue
        if not s:
            out.append({"type": "blank"})
            continue
        if kind == "poa":
            m = ROW.match(s)
            if m and HEAD.match(s) is None:
                if out and out[-1]["type"] == "table":
                    out[-1]["rows"].append((m.group(1).strip(), m.group(2).strip()))
                else:
                    out.append({"type": "table", "rows": [(m.group(1).strip(), m.group(2).strip())]})
                continue
            h = HEAD.match(s)
            if h:
                out.append({"type": "heading", "text": h.group(1)})
                continue
            if DATE.match(s):
                out.append({"type": "para", "text": s, "align": "center"})
            elif "(서명)" in s:
                out.append({"type": "para", "text": s, "align": "right"})
            elif s.endswith("귀중"):
                out.append({"type": "para", "text": s, "align": "center", "bold": True, "to": True})
            else:
                out.append({"type": "para", "text": s, "align": "both"})
            continue
        out.append({"type": "para", "text": line.rstrip(), "bold": s.startswith("■")})
    # 연속된 빈 줄은 하나로
    tidy: list[dict] = []
    for b in out:
        if b["type"] == "blank" and tidy and tidy[-1]["type"] == "blank":
            continue
        tidy.append(b)
    return tidy
