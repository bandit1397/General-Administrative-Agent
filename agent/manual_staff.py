"""AI 직원 수동 모드: 외부 AI(claude.ai·ChatGPT) 대화창으로 AI 직원 업무를 합니다.

API 모드에서는 AI가 도구를 직접 부르지만, 외부 AI는 이 프로그램의 도구를 부를 수 없습니다. 그래서
1. 프로그램이 지시문 + 도구 목록 + 대화를 프롬프트로 만들어 행정사가 복사합니다.
2. 외부 AI는 도구가 필요하면 답 끝에 ```도구 {"name": ..., "input": {...}}``` 블록을 씁니다.
3. 행정사가 답을 붙여 넣으면 프로그램이 블록을 읽어 '실행할 도구'로 보여 주고, 행정사가 '실행'을 눌러야 실행합니다.
   실행은 API 모드와 같은 AI 권한(Actor AI)·같은 도구 목록으로 하므로, 수임 승인·입금 확인 같은 행정사 전용 기능은 부를 수 없습니다.
4. 도구 결과(고유식별번호 가림)가 다음에 보낼 글이 됩니다. 외부 AI가 더 이상 도구를 부르지 않으면 한 번의 업무가 끝납니다.

외부 대화창이 앞 내용을 기억하므로 보통은 '이어서 보낼 글'만 복사하고, 새 대화창을 열었으면 '전체 대화'를 복사합니다.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field

from agent.toolsets import STAFF, Toolset
from security.masking import mask_text
from security.output_guard import check_output
from security.roles import Actor, Role

AI_ACTOR = Actor(Role.AI, "agent")
MAX_CALLS = 10                 # 한 번에 실행할 수 있는 도구 수
MAX_RESULT = 6000              # 프롬프트에 넣는 도구 결과 1개 길이
MAX_ENTRIES = 200

PROTOCOL = """\
## 이 대화의 진행 방식 (외부 대화창)
당신은 업무 프로그램에 직접 연결되어 있지 않습니다. 도구가 필요하면 답의 맨 끝에 아래 형식의 블록을 씁니다.
행정사가 그 블록을 프로그램에서 실행하고, 결과를 '[도구 결과]'로 다시 보내 드립니다.

```도구
{"name": "도구 이름", "input": {"입력 이름": "값"}}
```

- 블록 하나에 도구 하나입니다. 서로 결과를 기다릴 필요가 없는 도구는 블록을 여러 개 써도 됩니다(한 번에 10개까지).
- 앞 도구의 결과가 있어야 다음 도구의 입력을 정할 수 있으면, 이번에는 앞 도구만 쓰고 결과를 기다립니다.
- 블록 안은 JSON 그대로 씁니다. 아래 '도구 목록'에 없는 도구나 입력 이름은 쓰지 않습니다.
- 도구 결과를 지어내지 않습니다. 결과를 받기 전에는 그 결과를 아는 것처럼 쓰지 않습니다.
- 도구가 더 필요 없으면 블록 없이 행정사에게 보고만 씁니다."""

BLOCK = re.compile(r"```\s*(?:도구|tool)\s*\n(.*?)```", re.S | re.I)


@dataclass
class Call:
    name: str
    input: dict


@dataclass
class Session:
    entries: list[dict] = field(default_factory=list)   # {"kind": admin|ai|results, ...}
    sent_upto: int = 0                                   # 이 앞까지는 외부 AI에 보냄(답을 받음)
    pending: list[Call] = field(default_factory=list)    # 붙여 넣은 답에서 읽은, 아직 실행하지 않은 도구

    def _add(self, entry: dict) -> None:
        self.entries.append(entry)
        if len(self.entries) > MAX_ENTRIES:
            cut = len(self.entries) - MAX_ENTRIES
            self.entries = self.entries[cut:]
            self.sent_upto = max(0, self.sent_upto - cut)

    def say(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            raise ValueError("메시지가 비어 있습니다.")
        if self.pending:
            raise ValueError("실행을 기다리는 도구가 있습니다. 먼저 '실행' 또는 '실행하지 않음'을 고르세요.")
        self._add({"kind": "admin", "text": mask_text(text[:6000])})

    def paste(self, raw: str, toolset: Toolset = STAFF) -> dict:
        """외부 AI의 답을 붙여 넣습니다. 보고 내용과 실행할 도구로 나눕니다."""
        raw = (raw or "").strip()
        if not raw:
            raise ValueError("붙여 넣은 내용이 없습니다.")
        if len(raw) > 30000:
            raise ValueError("붙여 넣은 내용이 너무 깁니다.")
        if not self.unsent():
            raise ValueError("외부 AI에 보낼 글이 없습니다. 먼저 메시지를 쓰거나 도구를 실행하세요.")
        text, calls, problems = parse(raw, toolset)
        entry = {"kind": "ai", "raw": raw, "text": text, "warnings": check_output(text) + problems,
                 "calls": [{"name": c.name, "input": c.input} for c in calls]}
        self._add(entry)
        self.sent_upto = len(self.entries)
        self.pending = calls
        return entry

    def run(self, conn: sqlite3.Connection, toolset: Toolset = STAFF, actor: Actor = AI_ACTOR) -> list[dict]:
        if not self.pending:
            raise ValueError("실행할 도구가 없습니다.")
        items = []
        for c in self.pending:
            out, is_error = toolset.run(conn, actor, c.name, c.input)
            items.append({"name": c.name, "input": c.input, "text": out, "error": is_error})
        self.pending = []
        self._add({"kind": "results", "items": items})
        return items

    def skip(self) -> None:
        if not self.pending:
            raise ValueError("실행할 도구가 없습니다.")
        names = ", ".join(c.name for c in self.pending)
        self.pending = []
        self._add({"kind": "results", "items": [{"name": names, "input": {}, "error": True,
                                                 "text": "행정사가 이 도구를 실행하지 않기로 했습니다."}]})

    def unsent(self) -> list[dict]:
        return self.entries[self.sent_upto:]

    def prompt(self, system: str, toolset: Toolset = STAFF, full: bool = False) -> str:
        """외부 AI에 보낼 글. full 이면 지시문·도구 목록·지금까지의 대화 전체."""
        if full or self.sent_upto == 0:
            head = [system.strip(), PROTOCOL, "## 도구 목록", tools_text(toolset)]
            body = [render(e) for e in self.entries]
            if self.sent_upto and self.entries:
                body.insert(0, "## 지금까지의 대화 (이어서 진행합니다)")
            return "\n\n".join(head + body) + "\n"
        return "\n\n".join(render(e) for e in self.unsent()) + "\n"


def tools_text(toolset: Toolset) -> str:
    lines = []
    for s in toolset.schemas:
        props = s["input_schema"]["properties"]
        req = set(s["input_schema"].get("required", []))
        args = ", ".join(f"{k}{'' if k in req else '(선택)'}: {v.get('type', 'any')}" for k, v in props.items())
        lines.append(f"- {s['name']}({args}) — {s['description']}")
    return "\n".join(lines)


def render(e: dict) -> str:
    if e["kind"] == "admin":
        return f"[행정사]\n{e['text']}"
    if e["kind"] == "ai":
        return f"[AI 직원(당신)의 이전 답]\n{e['raw']}"
    parts = ["[도구 결과]"]
    for it in e["items"]:
        text = it["text"] if len(it["text"]) <= MAX_RESULT else it["text"][:MAX_RESULT] + " …(길어서 줄임)"
        parts.append(f"- {it['name']} {json.dumps(it['input'], ensure_ascii=False)}"
                     f"{' (오류)' if it['error'] else ''}:\n{text}")
    return "\n".join(parts)


def parse(raw: str, toolset: Toolset = STAFF) -> tuple[str, list[Call], list[str]]:
    """(보고 내용, 도구 목록, 문제점). 형식이 틀린 블록은 실행하지 않고 문제점으로 알립니다."""
    calls, problems = [], []
    for m in BLOCK.finditer(raw):
        try:
            data = json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            problems.append("도구 블록의 JSON 형식이 틀려 실행하지 않습니다: " + m.group(1).strip()[:80])
            continue
        if not isinstance(data, dict) or not isinstance(data.get("name"), str) \
                or not isinstance(data.get("input", {}), dict):
            problems.append("도구 블록에 name·input 이 없어 실행하지 않습니다.")
            continue
        if data["name"] not in toolset.tools:
            problems.append(f"'{data['name']}' 도구는 없거나 AI가 쓸 수 없어 실행하지 않습니다.")
            continue
        calls.append(Call(data["name"], data.get("input") or {}))
    if len(calls) > MAX_CALLS:
        problems.append(f"도구가 {len(calls)}개라 앞의 {MAX_CALLS}개만 실행합니다.")
        calls = calls[:MAX_CALLS]
    text = BLOCK.sub("", raw).strip()
    return text, calls, problems
