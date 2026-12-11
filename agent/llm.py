"""LLM 공급자 계층.

Agent 루프(core.py)는 reply(system, messages, tools) 하나만 사용합니다.
- ClaudeLLM: Anthropic Claude API (기본)
- ScriptedLLM: 미리 정한 응답을 차례로 돌려주는 가짜 LLM (테스트·오프라인 데모용)
다른 공급자(예: 로컬 Ollama)는 같은 reply() 를 구현하는 클래스를 추가하면 됩니다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "high"          # 법적 요건 검토가 포함된 업무라 high 로 둡니다.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMReply:
    content: Any                  # 대화 기록에 그대로 다시 붙일 원본 content
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"


class LLM(Protocol):
    def reply(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply: ...


def _get(block, key):
    return block[key] if isinstance(block, dict) else getattr(block, key)


def parse_content(content, stop_reason: str) -> LLMReply:
    text = "".join(_get(b, "text") for b in content if _get(b, "type") == "text")
    calls = [ToolCall(_get(b, "id"), _get(b, "name"), dict(_get(b, "input") or {}))
             for b in content if _get(b, "type") == "tool_use"]
    return LLMReply(content=content, text=text, tool_calls=calls, stop_reason=stop_reason)


class ClaudeLLM:
    """Claude API. 자격 증명은 ANTHROPIC_API_KEY 또는 `ant auth login` 프로필에서 읽습니다."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = DEFAULT_EFFORT, client=None):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.effort = effort

    def reply(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        resp = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=messages,
            **({"tools": tools} if tools else {}),
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},   # 고정된 지침·도구 목록을 캐시
            # 안전 분류기가 요청을 거절하면 서버가 기본 대체 모델로 다시 시도합니다.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        # 응답 content 는 thinking 블록까지 그대로 기록에 붙여야 하므로 원본을 유지합니다.
        return parse_content(resp.content, resp.stop_reason)


class ScriptedLLM:
    """테스트·데모용 가짜 LLM. 받은 요청을 calls 에 기록합니다."""

    def __init__(self, replies: list[LLMReply]):
        self._replies = list(replies)
        self.calls: list[dict] = []

    def reply(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        self.calls.append({"system": system, "messages": [dict(m) for m in messages], "tools": tools})
        if not self._replies:
            raise RuntimeError("ScriptedLLM: 준비된 응답이 더 없습니다.")
        return self._replies.pop(0)


def tool_reply(*calls: tuple[str, dict], text: str = "") -> LLMReply:
    """ScriptedLLM 용: 도구 호출 응답을 만듭니다."""
    content = [{"type": "text", "text": text}] if text else []
    for i, (name, args) in enumerate(calls):
        content.append({"type": "tool_use", "id": f"toolu_{name}_{i}_{id(args)}", "name": name, "input": args})
    return parse_content(content, "tool_use")


def text_reply(text: str) -> LLMReply:
    return parse_content([{"type": "text", "text": text}], "end_turn")
