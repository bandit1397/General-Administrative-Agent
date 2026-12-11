"""법령·안내 자료 검색 (A등급 조회 도구).

결과에는 항상 인용 표기, 시행일(또는 확인일), 원문 출처가 붙습니다.
"""
from __future__ import annotations

import re

from rag.search import default_index

MAX_TEXT = 1500


def _view(score: float | None, c) -> dict:
    text = c.text if len(c.text) <= MAX_TEXT else c.text[:MAX_TEXT] + " …(이하 생략, get_article 로 전문 조회)"
    out = {"citation": c.citation, "kind": c.kind, "effective": c.effective, "source": c.source, "text": text}
    if c.context:
        out["context"] = c.context
    if score is not None:
        out["score"] = round(score, 2)
    return out


def search_law(query: str, k: int = 5, law: str | None = None) -> list[dict]:
    if not query.strip():
        raise ValueError("검색어가 비어 있습니다.")
    k = max(1, min(int(k), 10))
    return [_view(s, c) for s, c in default_index().search(query, k, law)]


def get_article(law: str, article: str) -> dict:
    """법령명과 조번호로 조문 전문을 가져옵니다. 예: ('출입국관리법 시행규칙', '제72조')."""
    article = article.strip().replace(" ", "")
    if re.fullmatch(r"\d+(의\d+)?", article):
        article = f"제{article}조" if "의" not in article else "제" + article.replace("의", "조의")
    law = law.strip()
    for c in default_index().chunks:
        if c.kind != "안내" and c.doc == law and c.ref == article:
            return {**_view(None, c), "text": c.text}
    docs = sorted({c.doc for c in default_index().chunks if c.kind != "안내"})
    raise LookupError(f"'{law} {article}'를 찾지 못했습니다. 등록된 법령: {', '.join(docs)}")
