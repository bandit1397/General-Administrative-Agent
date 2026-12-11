"""한국어 키워드 검색 (BM25).

한국어는 조사가 붙어 단어 형태가 바뀌므로(예: '체류자격을', '체류자격의') 한글은 두 글자씩 잘라(bigram)
비교합니다. 'D-2', 'F-6' 같은 체류자격 코드는 하이픈 없이 한 단어(d2, f6)로 봅니다.
외부 모델을 내려받지 않아도 동작합니다. 의미 검색(임베딩)은 나중에 같은 search() 로 바꿀 수 있습니다.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache

from rag.chunker import Chunk, load_chunks

_CODE = re.compile(r"\b([A-Za-z])\s*-\s*(\d{1,2})(?:\s*-\s*(\d{1,2}))?\b")
_TOKEN = re.compile(r"[가-힣]+|[A-Za-z]+\d*|\d+")
STOP = {"것", "등", "및", "또는", "그", "이", "수", "때", "경우", "하는", "있는", "한다"}


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for m in _CODE.finditer(text):            # D-2-2 → d2, d22
        base = (m.group(1) + m.group(2)).lower()
        tokens.append(base)
        if m.group(3):
            tokens.append(base + m.group(3))
    text = _CODE.sub(" ", text)
    for t in _TOKEN.findall(text):
        if t[0] >= "가":                       # 한글
            if t in STOP:
                continue
            if len(t) == 1:
                tokens.append(t)
            tokens.extend(t[i:i + 2] for i in range(len(t) - 1))
        else:
            tokens.append(t.lower())
    return tokens


class BM25Index:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        # 제목·법령명은 두 번 넣어 가중치를 높입니다.
        self.docs = [Counter(tokenize(f"{c.doc} {c.ref} {c.title} {c.title} {c.context} {c.text}"))
                     for c in chunks]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg = sum(self.lengths) / max(len(self.docs), 1)
        df = Counter(t for d in self.docs for t in d)
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 5, doc_filter: str | None = None) -> list[tuple[float, Chunk]]:
        q = Counter(tokenize(query))
        scored = []
        for i, d in enumerate(self.docs):
            c = self.chunks[i]
            if doc_filter and doc_filter not in c.doc:
                continue
            s = 0.0
            norm = self.k1 * (1 - self.b + self.b * self.lengths[i] / self.avg)
            for t, qf in q.items():
                f = d.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + norm)
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        return scored[:k]


@lru_cache(maxsize=1)
def default_index() -> BM25Index:
    return BM25Index(load_chunks())
