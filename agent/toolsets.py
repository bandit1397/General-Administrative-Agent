"""AI에게 주는 업무 도구 목록.

도구는 등급별로 나뉩니다 (A 조회 · B 초안 · C 상태 변경). D등급(행정사 전용: 수임 승인, 입금 확정,
접수, 결과 입력)은 어떤 목록에도 넣지 않습니다. AI가 그 기능을 부를 방법 자체가 없습니다.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Callable

from security import audit_log
from security.masking import mask_text
from security.roles import Actor, PermissionDenied, Role, require
from tools import approval, case, contract, document, payment, service_catalog
from tools.case import NotFound
from tools.client import create_client, get_client
from tools.fee import get_fee
from tools.law_search import get_article, search_law
from tools.visa_check import check_eligibility
from workflow.state_machine import TERMINAL, TransitionError

EXPECTED_ERRORS = (PermissionDenied, TransitionError, NotFound, ValueError, KeyError, LookupError)


@dataclass(frozen=True)
class Tool:
    name: str
    level: str                     # A / B / C
    description: str
    properties: dict
    required: tuple[str, ...]
    handler: Callable              # (conn, actor, **args) -> dict | list

    def schema(self) -> dict:
        return {"name": self.name, "description": f"[{self.level}등급] {self.description}",
                "input_schema": {"type": "object", "properties": self.properties,
                                 "required": list(self.required)}}


S = {"type": "string"}
I = {"type": "integer"}
OBJ = {"type": "object", "description": "필드명: 값. 필드명은 get_service_info 의 required_inputs 를 따릅니다."}


# ── 도구 구현 ──────────────────────────────────────────────────────────

def _service_info(conn, actor, service_code):
    card = service_catalog.get_card(service_code)
    return {"code": card["code"], "name_ko": card["name_ko"], "verified": card.get("verified", False),
            "required_inputs": card["required_inputs"], "documents": card["documents"],
            "escalate_if": card.get("escalate_if", []), "sources": card.get("sources", []),
            "fee": get_fee(service_code)}


def _find_clients(conn, actor, name_query):
    rows = conn.execute("SELECT id, name, nationality, language FROM clients WHERE name LIKE ? ORDER BY id LIMIT 10",
                        (f"%{name_query.strip()}%",)).fetchall()
    return [dict(r) for r in rows]


def _register_client(conn, actor, name, consent_confirmed, nationality=None, language="ko"):
    cid = create_client(conn, actor, name, nationality=nationality, language=language, consent=bool(consent_confirmed))
    return {"client_id": cid}


def _case_detail(conn, actor, case_id):
    """사건 하나의 모든 상담 정보: 고객(가린 값), 신청 내용·대화 기록, 저장된 입력값, 견적, 승인 요청."""
    from db.database import from_json
    row = case.load(conn, case_id)
    status = case.get_case_status(conn, actor, case_id)
    client = get_client(conn, actor, row["client_id"])
    msgs = conn.execute("SELECT speaker, message, created_at FROM consultations WHERE case_id = ?"
                        " ORDER BY id DESC LIMIT 60", (case_id,)).fetchall()
    quote = contract.latest_quotation(conn, case_id)
    pending = conn.execute("SELECT id, status, summary FROM approvals WHERE case_id = ? ORDER BY id DESC LIMIT 1",
                           (case_id,)).fetchone()
    return {
        "case_id": row["id"], "request_no": row["request_no"], "case_no": row["case_no"],
        "service_code": row["service_code"], "state": row["state"],
        "client": {"client_id": client["id"], "name": client["name"], "nationality": client["nationality"],
                   "language": client["language"], "consent_given": bool(client["consent_at"])},
        "intake": from_json(row["intake"]) or {},
        "conversation": [{"speaker": m["speaker"], "message": m["message"], "at": m["created_at"][:16]}
                         for m in reversed(msgs)],
        "messages_with_client": [
            {"from": "행정사" if m["sender"] == "admin" else "고객", "text": mask_text(m["t"]), "at": m["created_at"][:16]}
            for m in conn.execute("SELECT sender, COALESCE(body_ko, body) AS t, created_at FROM case_messages"
                                  " WHERE case_id = ? ORDER BY id DESC LIMIT 60", (case_id,)).fetchall()[::-1]],
        "quotation_total": quote["total"] if quote else None,
        "last_approval": dict(pending) if pending else None,
        "timeline": [s["state"] for s in status["timeline"]],
    }


def _open_cases(conn, actor):
    terminal = tuple(s.value for s in TERMINAL)
    rows = conn.execute(
        "SELECT c.id AS case_id, c.request_no, c.case_no, c.service_code, c.state, cl.name AS client_name"
        " FROM cases c JOIN clients cl ON cl.id = c.client_id"
        f" WHERE c.state NOT IN ({','.join('?' * len(terminal))}) ORDER BY c.id", terminal).fetchall()
    return [dict(r) for r in rows]


STAFF_TOOLS: tuple[Tool, ...] = (
    Tool("list_services", "A", "사무실에 등록된 업무 목록(업무 코드와 이름)을 봅니다.", {}, (),
         lambda conn, actor: service_catalog.list_services()),
    Tool("get_service_info", "A",
         "업무 하나의 필요 입력값, 필요 서류, 요금, 기준 검증 여부, 출처를 봅니다.",
         {"service_code": S}, ("service_code",), _service_info),
    Tool("check_eligibility", "B",
         "입력값을 등록된 기준과 비교해 요건을 사전 검토합니다. 결과는 초안이며 허가 여부 판단이 아닙니다.",
         {"service_code": S, "inputs": OBJ}, ("service_code", "inputs"),
         lambda conn, actor, service_code, inputs: check_eligibility(service_code, inputs)),
    Tool("find_clients", "A", "이름 일부로 기존 고객을 찾습니다.", {"name_query": S}, ("name_query",), _find_clients),
    Tool("register_client", "C",
         "새 고객을 등록합니다. 개인정보 수집·이용 동의를 받은 경우에만 consent_confirmed=true 로 호출하세요.",
         {"name": S, "nationality": S, "language": {"type": "string", "description": "ISO 언어 코드 (예: vi, zh, en, ko)"},
          "consent_confirmed": {"type": "boolean"}},
         ("name", "consent_confirmed"), _register_client),
    Tool("open_case", "C", "고객의 새 상담 사건을 엽니다.", {"client_id": I, "service_code": S},
         ("client_id", "service_code"),
         lambda conn, actor, client_id, service_code: case.open_case(conn, actor, client_id, service_code)),
    Tool("save_intake", "C", "상담에서 확인한 입력값을 사건에 저장합니다.", {"case_id": I, "values": OBJ},
         ("case_id", "values"),
         lambda conn, actor, case_id, values: case.save_intake(conn, actor, case_id, values)),
    Tool("create_quotation", "C", "요금표로 견적을 만들고 사건을 견적발송 단계로 넘깁니다.", {"case_id": I}, ("case_id",),
         lambda conn, actor, case_id: contract.create_quotation(conn, actor, case_id)),
    Tool("request_approval", "C",
         "견적까지 끝난 사건을 행정사 승인함에 올립니다. summary 에 상담 요약을 2~4문장으로 넣으세요.",
         {"case_id": I, "summary": S}, ("case_id", "summary"),
         lambda conn, actor, case_id, summary: approval.request_approval(conn, actor, case_id, summary)),
    Tool("get_case_detail", "A",
         "사건 하나의 상담 내용 전체를 봅니다: 고객(가린 값, 동의 여부), 웹 신청 내용과 고객·AI·행정사 대화 기록,"
         " 행정사와 고객이 대화창에서 주고받은 메시지(한국어), 이미 저장된 입력값, 견적, 승인 요청."
         " 사건 번호가 주어지면 가장 먼저 이 도구로 읽습니다.",
         {"case_id": I}, ("case_id",), _case_detail),
    Tool("get_case_status", "A", "사건의 현재 단계와 이력을 봅니다.", {"case_id": I}, ("case_id",),
         lambda conn, actor, case_id: case.get_case_status(conn, actor, case_id)),
    Tool("check_documents", "A", "사건의 서류 제출 현황을 봅니다.", {"case_id": I}, ("case_id",),
         lambda conn, actor, case_id: document.check_documents(conn, actor, case_id)),
    Tool("list_open_cases", "A", "진행 중인(종료되지 않은) 사건 목록을 봅니다.", {}, (), _open_cases),
    Tool("search_law", "A",
         "출입국관리법·국적법(법률·시행령·시행규칙)과 안내 문서를 검색합니다. 결과마다 인용 표기, 시행일, 출처가 있습니다. "
         "law 에 '출입국관리법 시행규칙'처럼 법령명을 넣으면 그 법령 안에서만 찾습니다.",
         {"query": S, "k": {"type": "integer", "description": "결과 수 (1~10, 기본 5)"}, "law": S}, ("query",),
         lambda conn, actor, query, k=5, law=None: search_law(query, k, law)),
    Tool("get_article", "A", "법령명과 조번호로 조문 전문을 봅니다. 예: law='출입국관리법 시행규칙', article='제72조'.",
         {"law": S, "article": S}, ("law", "article"),
         lambda conn, actor, law, article: get_article(law, article)),
)


class Toolset:
    def __init__(self, tools: tuple[Tool, ...]):
        self.tools = {t.name: t for t in tools}

    @property
    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def run(self, conn: sqlite3.Connection, actor: Actor, name: str, args: dict) -> tuple[str, bool]:
        """도구를 실행하고 (LLM에 돌려줄 텍스트, 오류 여부)를 돌려줍니다."""
        tool = self.tools.get(name)
        if tool is None:
            return f"오류: '{name}' 도구는 없거나 사용할 권한이 없습니다.", True
        args = dict(args or {})
        missing = [k for k in tool.required if k not in args]
        unknown = [k for k in args if k not in tool.properties]
        if missing or unknown:
            return f"오류: 입력값 확인 필요 (누락 {missing}, 알 수 없음 {unknown})", True
        try:
            result = tool.handler(conn, actor, **args)
            ok = True
        except EXPECTED_ERRORS as e:
            result, ok = f"오류: {e}", False
        except Exception as e:  # 예상하지 못한 오류도 루프를 멈추지 않고 AI에게 알립니다.
            result, ok = f"오류: 처리 중 문제가 발생했습니다 ({type(e).__name__}). 행정사에게 알려 주세요.", False
        with conn:
            audit_log.record(conn, actor, "agent.tool", name, {"ok": ok, "args": sorted(args)})
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
        return mask_text(text), not ok


STAFF = Toolset(STAFF_TOOLS)


# ── 고객 창구용 도구 ─────────────────────────────────────────────────────
# 방문자(VISITOR): 일반 안내만. 접속 코드로 들어온 고객(CLIENT): 자기 사건 조회까지.
# 고객 쪽 도구에는 쓰기 기능이 하나도 없습니다. 상담 신청은 웹 양식(동의 체크)으로만 받습니다.

def _my_cases(conn, actor):
    require(actor, Role.CLIENT)
    rows = conn.execute("SELECT id AS case_id, request_no, case_no, service_code, state, updated_at FROM cases"
                        " WHERE client_id = ? ORDER BY id", (actor.client_id,)).fetchall()
    return [{**dict(r), "service_name": service_catalog.get_card(r["service_code"])["name_ko"]} for r in rows]


def _public_service_info(conn, actor, service_code):
    info = _service_info(conn, actor, service_code)
    info.pop("escalate_if", None)
    return info


_by_name = {t.name: t for t in STAFF_TOOLS}
VISITOR_TOOLS: tuple[Tool, ...] = (
    _by_name["list_services"],
    Tool("get_service_info", "A", "업무 하나의 필요 정보, 필요 서류, 요금(대행 보수와 정부 수수료), 근거를 봅니다.",
         {"service_code": S}, ("service_code",), _public_service_info),
    _by_name["check_eligibility"],
    _by_name["search_law"],
    _by_name["get_article"],
)
CLIENT_TOOLS: tuple[Tool, ...] = VISITOR_TOOLS + (
    Tool("get_my_cases", "A", "로그인한 고객 본인의 사건 목록을 봅니다.", {}, (), _my_cases),
    Tool("get_case_status", "A", "고객 본인 사건의 현재 단계와 이력을 봅니다.", {"case_id": I}, ("case_id",),
         lambda conn, actor, case_id: case.get_case_status(conn, actor, case_id)),
    Tool("check_documents", "A", "고객 본인 사건의 서류 제출 현황을 봅니다.", {"case_id": I}, ("case_id",),
         lambda conn, actor, case_id: document.check_documents(conn, actor, case_id)),
    Tool("check_payment", "A", "고객 본인 사건의 결제 확인 상태를 봅니다.", {"case_id": I}, ("case_id",),
         lambda conn, actor, case_id: payment.check_payment(conn, actor, case_id)),
)
VISITOR = Toolset(VISITOR_TOOLS)
CLIENT = Toolset(CLIENT_TOOLS)

# 행정사 전용(D등급) 기능 이름. 어떤 Toolset 에도 들어가면 안 됩니다(테스트로 검사).
ADMIN_ONLY_FUNCTIONS = {"decide", "confirm_payment", "file_case", "record_result", "reject_document",
                        "pending", "add_deadline", "due_within"}

