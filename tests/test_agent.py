"""1단계 AI 비서: 루프, 도구 권한, 마스킹, 출력 검사."""
import json
import pytest
import inspect
from types import SimpleNamespace

from agent.core import AI_ACTOR, Assistant
from agent.llm import ClaudeLLM, LLMReply, ScriptedLLM, parse_content, text_reply, tool_reply
from agent.toolsets import ADMIN_ONLY_FUNCTIONS, STAFF
from security.output_guard import check_output

from .conftest import NGUYEN_INTAKE


def _bot(conn, *replies):
    llm = ScriptedLLM(list(replies))
    return Assistant(conn, llm), llm


def test_loop_runs_tools_and_returns_report(conn):
    bot, llm = _bot(conn,
                    tool_reply(("check_eligibility", {"service_code": "D2_PARTTIME", "inputs": NGUYEN_INTAKE}),
                               ("get_service_info", {"service_code": "D2_PARTTIME"})),
                    text_reply("**요건 사전 검토** 종합: 확인 필요"))
    r = bot.ask("D-2 학생 상담 메모")
    assert r.text.startswith("**요건") and [t.name for t in r.tools] == ["check_eligibility", "get_service_info"]
    # 두 도구 결과가 하나의 user 메시지로, tool_use id 와 짝지어 전달됐는지
    results = llm.calls[1]["messages"][-1]["content"]
    ids = [b["id"] for b in llm.calls[1]["messages"][-2]["content"] if b["type"] == "tool_use"]
    assert [x["tool_use_id"] for x in results] == ids
    assert '"overall": "확인 필요"' in results[0]["content"]


def test_identifiers_masked_before_llm(conn):
    bot, llm = _bot(conn, text_reply("확인했습니다."))
    bot.ask("여권 C12345678, 등록번호 990101-5123456, 전화 010-1234-5678")
    sent = llm.calls[0]["messages"][0]["content"]
    assert "C12345678" not in sent and "5123456" not in sent and "1234-5678" not in sent


def test_no_admin_only_tool_exposed():
    names = set(STAFF.tools)
    assert not names & ADMIN_ONLY_FUNCTIONS
    handlers = " ".join(inspect.getsource(t.handler) if t.handler.__name__ == "<lambda>" else t.handler.__name__
                        for t in STAFF.tools.values())
    for fn in ADMIN_ONLY_FUNCTIONS:
        assert f".{fn}(" not in handlers


def test_unknown_tool_and_rule_violation_return_errors(conn):
    bot, llm = _bot(conn,
                    tool_reply(("approve_case", {"case_id": 1}),
                               ("find_clients", {"name_query": "x", "evil": 1})),
                    text_reply("행정사가 직접 승인해야 합니다."))
    r = bot.ask("승인까지 처리해 줘")
    assert all(t.is_error for t in r.tools)
    results = llm.calls[1]["messages"][-1]["content"]
    assert all(x["is_error"] for x in results)


def test_full_intake_flow_reaches_approval_box(conn, admin):
    from tools import approval
    bot, _ = _bot(conn,
                  tool_reply(("register_client", {"name": "Nguyen Van Minh", "consent_confirmed": True})),
                  tool_reply(("open_case", {"client_id": 1, "service_code": "D2_PARTTIME"})),
                  tool_reply(("save_intake", {"case_id": 1, "values": NGUYEN_INTAKE})),
                  tool_reply(("create_quotation", {"case_id": 1})),
                  tool_reply(("request_approval", {"case_id": 1, "summary": "요약"})),
                  tool_reply(("get_case_status", {"case_id": 1})),
                  text_reply("승인함에 올렸습니다."))
    r = bot.ask("수임 희망, 동의서 받음")
    assert not any(t.is_error for t in r.tools)
    box = approval.pending(conn, admin)
    assert len(box) == 1 and box[0]["eligibility"]["overall"] == "확인 필요"
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'agent.tool'").fetchone()[0] == 6


def test_register_without_consent_is_refused(conn):
    bot, _ = _bot(conn, tool_reply(("register_client", {"name": "A", "consent_confirmed": False})),
                  text_reply("동의를 먼저 받아 주세요."))
    r = bot.ask("등록해 줘")
    assert r.tools[0].is_error and "동의" in r.tools[0].result_preview


def test_skipping_steps_is_blocked(conn):
    bot, _ = _bot(conn,
                  tool_reply(("register_client", {"name": "A", "consent_confirmed": True})),
                  tool_reply(("open_case", {"client_id": 1, "service_code": "D2_PARTTIME"})),
                  tool_reply(("request_approval", {"case_id": 1, "summary": "견적 없이 승인 요청"})),
                  text_reply("견적이 먼저 필요합니다."))
    r = bot.ask("바로 승인 요청해")
    assert r.tools[-1].is_error and "견적" in r.tools[-1].result_preview


def test_output_guard():
    assert check_output("이 경우 허가를 보장합니다.") and check_output("100% 허가")
    assert check_output("무조건 승인") and not check_output("허가 여부는 관서가 판단합니다.")
    bot_text = "반드시 허가됩니다"
    assert check_output(bot_text)


def test_guard_warning_attached(conn):
    bot, _ = _bot(conn, text_reply("걱정 마세요, 무조건 허가됩니다."))
    assert bot.ask("가능할까요?").warnings


def test_refusal_and_step_limit(conn):
    bot, _ = _bot(conn, parse_content([], "refusal"))
    assert bot.ask("x").stop_reason == "refusal"
    loop = [tool_reply(("list_services", {})) for _ in range(3)]
    bot2 = Assistant(conn, ScriptedLLM(loop), max_steps=3)
    assert bot2.ask("x").stop_reason == "max_steps"


def test_claude_request_shape():
    captured = {}

    def create(**kw):
        captured.update(kw)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="안녕하세요")])

    fake_client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    reply = ClaudeLLM(client=fake_client).reply("SYS", [{"role": "user", "content": "hi"}], STAFF.schemas)
    assert isinstance(reply, LLMReply) and reply.text == "안녕하세요"
    assert captured["model"] == "claude-opus-5-5"
    assert captured["output_config"] == {"effort": "high"}
    assert captured["fallbacks"] == "default" and captured["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in captured and "temperature" not in captured
    assert {t["name"] for t in captured["tools"]} == set(STAFF.tools)


# ── 웹 신청 건: 기존 사건 이어서 처리 ─────────────────────────────────────

def test_open_case_refuses_duplicate_active_case(conn, ai, minh):
    from tools import case as case_tool
    from workflow.state_machine import TransitionError
    first = case_tool.open_case(conn, ai, minh, "D2_PARTTIME")
    with pytest.raises(TransitionError, match=first["request_no"]):
        case_tool.open_case(conn, ai, minh, "D2_PARTTIME")
    case_tool.open_case(conn, ai, minh, "STAY_EXTENSION")          # 다른 업무는 가능


def test_case_detail_tool_reads_web_inquiry_masked(conn):
    from tools import portal
    from agent.toolsets import STAFF
    r = portal.submit_inquiry(conn, name="Lan", phone="010-1234-5678", language="vi", service_code="D2_PARTTIME",
                              message="방학 알바 희망, 여권 M12345678", consent=True,
                              transcript=[("client", "알바 돼요?"), ("ai", "시간제취업 허가가 필요합니다.")])
    text, is_error = STAFF.run(conn, AI_ACTOR, "get_case_detail", {"case_id": r["case_id"]})
    assert not is_error
    data = json.loads(text)
    assert data["client"]["consent_given"] and data["state"] == "문의"
    assert any("방학 알바" in m["message"] for m in data["conversation"])
    assert "M12345678" not in text and "1234-5678" not in text


def test_ai_continues_existing_web_case_without_duplicate(conn):
    """스크립트 LLM이 지시대로 get_case_detail → save_intake → 견적 → 승인 요청을 하고, open_case 는 거부되는지."""
    from tools import portal
    r = portal.submit_inquiry(conn, name="Lan", phone="010-0000-0000", language="vi", service_code="D2_PARTTIME",
                              message="방학 알바", consent=True)
    cid = r["case_id"]
    llm = ScriptedLLM([
        tool_reply(("get_case_detail", {"case_id": cid})),
        tool_reply(("open_case", {"client_id": r["client_id"], "service_code": "D2_PARTTIME"})),   # 실수해도
        tool_reply(("save_intake", {"case_id": cid, "values": {"visa": "D-2-2", "year": 3}})),
        tool_reply(("create_quotation", {"case_id": cid})),
        tool_reply(("request_approval", {"case_id": cid, "summary": "3학년, 방학 근무"})),
        text_reply("승인함에 올렸습니다."),
    ])
    result = Assistant(conn, llm).ask(f"사건 ID {cid} 검토. 3학년 D-2-2. 수임 희망함.")
    assert [t.name for t in result.tools if t.is_error] == ["open_case"]
    assert conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 1
    from tools import case as case_tool
    assert case_tool.load(conn, cid)["state"] == "승인대기"


def test_staff_prompt_has_existing_case_rules():
    from agent.prompts import STAFF_SYSTEM
    assert "get_case_detail" in STAFF_SYSTEM and "새 고객·새 사건을 만들면 안 됩니다" in STAFF_SYSTEM
