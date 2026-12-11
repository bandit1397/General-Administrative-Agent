"""단일 AI Agent 루프 (직접 작성한 도구 호출 루프).

LLM이 도구를 요청하면 Python이 권한·규칙을 검사하며 실행하고, 결과를 다시 LLM에 돌려줍니다.
AI가 할 수 있는 일은 Toolset 에 있는 도구로만 제한됩니다.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from agent.llm import LLM
from agent.prompts import STAFF_SYSTEM
from agent.toolsets import STAFF, Toolset
from security.masking import mask_text
from security.output_guard import check_output
from security.roles import Actor, Role

AI_ACTOR = Actor(Role.AI, "agent")


@dataclass
class ToolLog:
    name: str
    args: dict
    is_error: bool
    result_preview: str


@dataclass
class TurnResult:
    text: str
    tools: list[ToolLog] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stop_reason: str = "end_turn"


class Assistant:
    def __init__(self, conn: sqlite3.Connection, llm: LLM, toolset: Toolset = STAFF,
                 system: str = STAFF_SYSTEM, actor: Actor = AI_ACTOR, max_steps: int = 15):
        self.conn = conn
        self.llm = llm
        self.toolset = toolset
        self.system = system
        self.actor = actor
        self.max_steps = max_steps
        self.messages: list[dict] = []

    def reset(self) -> None:
        self.messages = []

    def ask(self, user_text: str) -> TurnResult:
        # 고유식별정보는 LLM으로 보내기 전에 가립니다.
        self.messages.append({"role": "user", "content": mask_text(user_text)})
        logs: list[ToolLog] = []
        for _ in range(self.max_steps):
            reply = self.llm.reply(self.system, self.messages, self.toolset.schemas)
            self.messages.append({"role": "assistant", "content": reply.content})

            if reply.stop_reason == "refusal":
                return TurnResult("이 요청은 AI가 처리할 수 없습니다. 행정사가 직접 검토해 주세요.",
                                  logs, ["AI가 요청을 거절했습니다(refusal)."], "refusal")
            if reply.stop_reason == "pause_turn":
                continue
            if not reply.tool_calls:
                warnings = check_output(reply.text)
                if reply.stop_reason == "max_tokens":
                    warnings.append("답변이 길이 제한으로 잘렸습니다.")
                return TurnResult(reply.text, logs, warnings, reply.stop_reason)

            results = []
            for call in reply.tool_calls:
                text, is_error = self.toolset.run(self.conn, self.actor, call.name, call.input)
                logs.append(ToolLog(call.name, call.input, is_error, text[:200]))
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": text,
                                "is_error": is_error})
            # 한 응답의 도구 결과는 하나의 user 메시지로 함께 돌려줍니다.
            self.messages.append({"role": "user", "content": results})

        return TurnResult("도구 호출이 너무 많아 중단했습니다. 질문을 나누어 다시 요청해 주세요.",
                          logs, [f"최대 단계({self.max_steps})를 넘었습니다."], "max_steps")
