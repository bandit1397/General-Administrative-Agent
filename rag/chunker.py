"""지식 문서를 검색 단위(조각)로 나눕니다.

- 법령(knowledge/laws/<법령명>/<종류>.md): 조문 하나가 한 조각입니다. 부칙은 제외합니다.
- 안내 문서(knowledge/guides/*.md): '## ' 제목 하나가 한 조각입니다.
모든 조각에는 출처와 시행일(또는 확인일)이 붙습니다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"

_ARTICLE = re.compile(r"^#{3,6}\s*(제\d+조(?:의\d+)?)\s*(?:\((.*?)\))?\s*$")
_CHAPTER = re.compile(r"^##\s+(.*?)\s*(?:<.*>)?\s*$")
_SECTION = re.compile(r"^###\s+(제\d+절.*?)\s*(?:<.*>)?\s*$")


@dataclass(frozen=True)
class Chunk:
    doc: str          # 법령명(예: '출입국관리법 시행규칙') 또는 안내 문서 제목
    kind: str         # 법률 / 시행령 / 시행규칙 / 안내
    ref: str          # 조번호(예: '제72조') 또는 소제목
    title: str        # 조문 제목 또는 소제목
    text: str
    effective: str    # 시행일 또는 확인일
    source: str       # 원문 URL
    context: str = "" # 장·절

    @property
    def citation(self) -> str:
        if self.kind == "안내":
            return f"{self.doc} — {self.title}"
        return f"{self.doc} {self.ref}" + (f"({self.title})" if self.title else "")


def split_front_matter(text: str) -> tuple[dict, str]:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            return yaml.safe_load(text[3:end]) or {}, text[end + 4:]
    return {}, text


def chunk_law(path: Path) -> list[Chunk]:
    meta, body = split_front_matter(path.read_text(encoding="utf-8"))
    doc = meta.get("제목") or path.parent.name
    kind = path.stem
    effective = str(meta.get("시행일자", ""))
    source = str(meta.get("출처", ""))
    chunks: list[Chunk] = []
    chapter = section = ""
    cur: dict | None = None

    def flush():
        if cur and cur["lines"]:
            text = "\n".join(cur["lines"]).strip()
            if text and not text.startswith("삭제"):
                chunks.append(Chunk(doc, kind, cur["ref"], cur["title"], text, effective, source,
                                    " > ".join(x for x in (cur["chapter"], cur["section"]) if x)))

    for line in body.splitlines():
        if line.startswith("## "):
            flush()
            cur = None
            if line.strip().startswith("## 부칙"):
                break                                    # 부칙은 검색 대상에서 제외
            m = _CHAPTER.match(line)
            chapter, section = (m.group(1) if m else line[3:].strip()), ""
            continue
        m = _SECTION.match(line)
        if m:
            flush()
            cur = None
            section = m.group(1)
            continue
        m = _ARTICLE.match(line)
        if m:
            flush()
            cur = {"ref": m.group(1), "title": (m.group(2) or "").strip(), "lines": [],
                   "chapter": chapter, "section": section}
            continue
        if cur is not None:
            cur["lines"].append(line)
    flush()
    return chunks


def chunk_guide(path: Path) -> list[Chunk]:
    meta, body = split_front_matter(path.read_text(encoding="utf-8"))
    doc = meta.get("제목") or path.stem
    effective = str(meta.get("확인일", ""))
    source = str(meta.get("출처", ""))
    chunks, title, lines = [], None, []
    for line in body.splitlines() + ["## "]:
        if line.startswith("## "):
            if title and "\n".join(lines).strip():
                chunks.append(Chunk(doc, "안내", title, title, "\n".join(lines).strip(), effective, source))
            title, lines = line[3:].strip(), []
        elif title is not None:
            lines.append(line)
    return chunks


def load_chunks(base: Path = KNOWLEDGE_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted((base / "laws").glob("*/*.md")):
        chunks.extend(chunk_law(path))
    for path in sorted((base / "guides").glob("*.md")):
        chunks.extend(chunk_guide(path))
    return chunks
