"""외부 AI 수동 모드: 프롬프트를 복사해 Claude·ChatGPT 대화창에 붙여 넣고, 답을 다시 붙여 넣습니다.

- API 요금 없이 행정사가 이미 쓰는 구독(claude.ai, ChatGPT 등)으로 AI를 씁니다.
- 프롬프트는 API 모드와 같은 지시문(knowledge/prompts/*.md)과 같은 자료로 만들고, 고유식별번호는 가립니다.
- 붙여 넣은 답은 API 답과 똑같이 처리합니다: 보장 표현 검사, 서류 이름 확인, 저장, 감사 기록.
- 모드: GAA_AI_MODE=manual 이면 항상 수동 모드 버튼을 보여 주고, 아니면 실제 AI가 연결되지 않았을 때만 보여 줍니다.
"""
from __future__ import annotations

import os

from agent.llm import LLMReply

MAX_PASTE = 20000

TASKS = {
    "translate_out": "행정사 메시지 번역 (한국어 → 고객 언어)",
    "translate_in": "메시지 번역",
    "questions": "확인 질문 초안",
    "guide": "절차·서류 안내문",
    "summary": "사건 요약",
    "draft": "서류 본문 초안",
}

STEPS = ("① '프롬프트 복사'를 누릅니다. ② claude.ai 나 ChatGPT 새 대화창에 붙여 넣고 보냅니다. "
         "③ AI의 답만 복사해 아래 칸에 붙여 넣고 '적용'을 누릅니다.")


class PastedLLM:
    """붙여 넣은 답을 AI 답처럼 돌려주는 LLM. 기존 처리(검사·저장)를 그대로 쓰기 위한 것입니다."""
    translates = True

    def __init__(self, text: str):
        self.text = (text or "").strip()[:MAX_PASTE]

    def reply(self, system, messages, tools) -> LLMReply:
        return LLMReply(content=[{"type": "text", "text": self.text}], text=self.text)


def enabled(llm) -> bool:
    if os.environ.get("GAA_AI_MODE", "").strip().lower() == "manual":
        return True
    return llm is None or not getattr(llm, "translates", True)


def clean(text: str) -> str:
    """붙여 넣은 답: 앞뒤 공백과 흔한 코드 블록 표시(```)만 걷어 냅니다."""
    text = (text or "").strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.strip("`").split("\n", 1)[-1].strip()
    if not text:
        raise ValueError("붙여 넣은 내용이 없습니다.")
    if len(text) > MAX_PASTE:
        raise ValueError(f"붙여 넣은 내용이 너무 깁니다({MAX_PASTE}자까지).")
    return text
