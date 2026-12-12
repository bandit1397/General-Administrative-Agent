"""AI 직원 수동 모드: 도구 블록 읽기, 행정사 확인 후 실행(AI 권한), 이어서 보낼 글."""
import json
import re

import pytest
from werkzeug.security import generate_password_hash

from agent import manual_staff
from agent.prompts import STAFF_SYSTEM
from db.database import connect
from tools import portal
from web.admin import create_admin_app


def block(name, **inp):
    return "```도구\n" + json.dumps({"name": name, "input": inp}, ensure_ascii=False) + "\n```"


def test_parse_blocks():
    raw = "사건을 확인하겠습니다.\n" + block("get_case_detail", case_id=1) + "\n" + block("list_services")
    text, calls, problems = manual_staff.parse(raw)
    assert text == "사건을 확인하겠습니다." and [c.name for c in calls] == ["get_case_detail", "list_services"]
    assert not problems
    _, calls, problems = manual_staff.parse("```도구\n{name: x}\n```\n" + block("decide", approval_id=1))
    assert calls == [] and len(problems) == 2 and "decide" in problems[1]      # 행정사 전용 기능은 없음
    _, calls, problems = manual_staff.parse("\n".join(block("list_services") for _ in range(12)))
    assert len(calls) == 10 and "앞의 10개" in problems[0]


def test_session_flow(conn):
    r = portal.submit_inquiry(conn, name="Lan", phone="010-1111-2222", language="vi", service_code="D2_PARTTIME",
                              message="알바", consent=True)
    ms = manual_staff.Session()
    with pytest.raises(ValueError):
        ms.paste("답")                                                    # 보낼 글이 아직 없음
    ms.say(f"사건 {r['case_id']} 검토. 여권 M12345678")
    first = ms.prompt(STAFF_SYSTEM)
    assert first.startswith(STAFF_SYSTEM.strip()[:30]) and "```도구" in first and "- get_case_detail(" in first
    assert "M12345678" not in first and "decide(" not in first

    ms.paste("먼저 사건을 봅니다.\n" + block("get_case_detail", case_id=r["case_id"]))
    assert [c.name for c in ms.pending] == ["get_case_detail"] and not ms.unsent()
    with pytest.raises(ValueError):
        ms.say("다른 질문")                                                # 도구 결정 전에는 메시지 불가
    items = ms.run(conn)
    assert not items[0]["error"] and "Lan" in items[0]["text"]
    nxt = ms.prompt(STAFF_SYSTEM)
    assert nxt.startswith("[도구 결과]") and STAFF_SYSTEM[:20] not in nxt         # 이어서 보낼 글: 결과만
    full = ms.prompt(STAFF_SYSTEM, full=True)
    assert "지금까지의 대화" in full and "먼저 사건을 봅니다." in full and "[도구 결과]" in full
    actor = conn.execute("SELECT actor_role, actor_id FROM audit_log WHERE action = 'agent.tool'").fetchone()
    assert tuple(actor) == ("ai", "agent")                                    # AI 권한으로 실행

    ms.paste("보고: 상담 정보가 부족합니다. 반드시 허가됩니다.")
    assert ms.entries[-1]["warnings"] and not ms.pending                       # 보장 표현 경고
    ms.say("견적도 만들어 줘")
    ms.paste(block("create_quotation", case_id=r["case_id"]))
    ms.skip()
    assert "실행하지 않기로" in ms.entries[-1]["items"][0]["text"]


def test_admin_page_manual_mode(tmp_path):
    class DemoLLM:
        translates = False
    db = str(tmp_path / "s.db")
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Lan", phone="010-1111-2222", language="vi", service_code="D2_PARTTIME",
                              message="알바", consent=True)
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"), llm_factory=DemoLLM,
                           office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    page = app.get(f"/assistant?case={r['case_id']}").get_data(as_text=True)
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert "외부 AI 수동 모드" in page and "get_case_detail 로 확인" in page

    app.post("/assistant", data={"csrf": tok, "action": "say", "message": "사건 검토해 줘"})
    page = app.get("/assistant").get_data(as_text=True)
    assert "프롬프트 복사" in page and "도구 목록" in page
    app.post("/assistant", data={"csrf": tok, "action": "paste",
                                 "result": "확인합니다.\n" + block("get_case_detail", case_id=r["case_id"])})
    page = app.get("/assistant").get_data(as_text=True)
    assert "실행할 도구 1개" in page and "get_case_detail" in page
    app.post("/assistant", data={"csrf": tok, "action": "run"})
    page = app.get("/assistant").get_data(as_text=True)
    assert "보낼 글 복사" in page and "[도구 결과]" in page and "전체 대화 복사" in page
    app.post("/assistant", data={"csrf": tok, "action": "reset"})
    assert "대화가 없습니다" in app.get("/assistant").get_data(as_text=True)
