"""행정사 ⇄ 고객 대화창: 번역, 권한, 읽음, 종료 사건, 질문 제안, 관리 화면·고객 창구."""
import json
import re

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM, text_reply
from db.database import connect
from security.roles import Actor, PermissionDenied, Role
from tools import messages, portal
from web.admin import create_admin_app
from web.app import create_app

ADMIN = Actor(Role.ADMIN, "김행정")


def inquiry(conn, lang="vi", name="Lan"):
    r = portal.submit_inquiry(conn, name=name, phone="010-1111-2222", language=lang, service_code="D2_PARTTIME",
                              message="방학 알바 하고 싶어요", consent=True)
    return r, Actor(Role.CLIENT, f"client:{r['client_id']}", r["client_id"])


def fake_translator(calls):
    def tr(text, src, dst):
        calls.append((text, src, dst))
        return f"[{dst}] {text}"
    return tr


def test_admin_message_translated_for_client_and_reply_back(conn):
    r, client = inquiry(conn)
    calls = []
    messages.send(conn, ADMIN, r["case_id"], "몇 학년인가요? 여권 M12345678 확인했습니다.", fake_translator(calls))
    messages.send(conn, client, r["case_id"], "Năm 3", fake_translator(calls))
    assert [(c[1], c[2]) for c in calls] == [("ko", "vi"), ("vi", "ko")]

    seen_by_client = messages.thread(conn, client, r["case_id"])
    assert seen_by_client[0]["text"].startswith("[vi]") and seen_by_client[0]["original"].startswith("몇 학년")
    assert seen_by_client[1]["mine"] and seen_by_client[1]["text"] == "Năm 3"

    seen_by_admin = messages.thread(conn, ADMIN, r["case_id"])
    assert seen_by_admin[1]["text"] == "[ko] Năm 3" and seen_by_admin[1]["original"] == "Năm 3"
    assert seen_by_admin[0]["read"]                                 # 고객이 읽음
    assert messages.unread_for_admin(conn) == []                    # 행정사도 읽음


def test_translator_masks_ids_and_ignores_demo_llm():
    llm = ScriptedLLM([text_reply("Bạn học năm mấy?")])
    tr = messages.make_translator(llm)
    assert tr("여권 M12345678, 몇 학년?", "ko", "vi") == "Bạn học năm mấy?"
    assert "M12345678" not in json.dumps(llm.calls, ensure_ascii=False)

    class Demo:
        translates = False
    assert messages.make_translator(Demo()) is None and messages.make_translator(None) is None


def test_untranslated_when_no_ai_or_ai_fails(conn):
    r, client = inquiry(conn)
    out = messages.send(conn, ADMIN, r["case_id"], "학년을 알려 주세요")
    assert out == {"message_id": out["message_id"], "translated": False, "needs_translation": True}
    assert messages.thread(conn, ADMIN, r["case_id"], mark_read=False)[0]["sent_untranslated"]

    def broken(*_):
        raise RuntimeError("API down")
    messages.send(conn, client, r["case_id"], "Năm 3", broken)
    t = messages.thread(conn, ADMIN, r["case_id"])
    assert t[1]["text"] == "Năm 3" and t[1]["untranslated"]
    # 한국어 고객은 번역이 필요 없음
    r2, client2 = inquiry(conn, "ko", "김민수")
    assert not messages.send(conn, ADMIN, r2["case_id"], "안녕하세요")["needs_translation"]


def test_permissions_and_closed_cases(conn):
    r, client = inquiry(conn)
    _, other = inquiry(conn, name="Other")
    with pytest.raises(PermissionDenied):
        messages.send(conn, other, r["case_id"], "남의 사건")
    with pytest.raises(PermissionDenied):
        messages.thread(conn, other, r["case_id"])
    with pytest.raises(PermissionDenied):
        messages.send(conn, Actor(Role.AI, "agent"), r["case_id"], "AI는 고객에게 직접 보내지 않음")
    with pytest.raises(ValueError):
        messages.send(conn, client, r["case_id"], "   ")
    with pytest.raises(ValueError):
        messages.send(conn, client, r["case_id"], "x" * 2001)
    conn.execute("UPDATE cases SET state = '취소' WHERE id = ?", (r["case_id"],))
    with pytest.raises(ValueError):
        messages.send(conn, ADMIN, r["case_id"], "종료 후")
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'message.send'").fetchone()[0] == 0


def test_unread_counts(conn):
    r, client = inquiry(conn)
    messages.send(conn, client, r["case_id"], "질문 1")
    messages.send(conn, client, r["case_id"], "질문 2")
    messages.send(conn, ADMIN, r["case_id"], "답변")
    assert messages.unread_for_admin(conn)[0]["n"] == 2
    assert messages.unread_for_client(conn, r["client_id"]) == {r["case_id"]: 1}


def test_suggest_questions_default_and_ai(conn):
    r, _ = inquiry(conn)
    base = messages.suggest_questions(conn, ADMIN, r["case_id"])
    assert base["by"] == "기본" and "학년" in base["text"] and "TOPIK" in base["text"]
    llm = ScriptedLLM([text_reply("안녕하세요. 학년과 TOPIK 급수를 알려 주세요.")])
    ai = messages.suggest_questions(conn, ADMIN, r["case_id"], llm)
    assert ai == {"text": "안녕하세요. 학년과 TOPIK 급수를 알려 주세요.", "by": "AI"}
    assert "아직 없는 정보" in llm.calls[0]["messages"][0]["content"]
    # 보장 표현이 들어가면 버리고 기본 질문
    bad = messages.suggest_questions(conn, ADMIN, r["case_id"], ScriptedLLM([text_reply("100% 허가됩니다. 학년은?")]))
    assert bad["by"] == "기본"
    with pytest.raises(PermissionDenied):
        messages.suggest_questions(conn, Actor(Role.CLIENT, "c", r["client_id"]), r["case_id"])


def test_staff_ai_reads_conversation(conn):
    from agent.core import AI_ACTOR
    from agent.toolsets import STAFF
    r, client = inquiry(conn)
    messages.send(conn, ADMIN, r["case_id"], "학년은요?")
    messages.send(conn, client, r["case_id"], "3학년이에요")
    text, err = STAFF.run(conn, AI_ACTOR, "get_case_detail", {"case_id": r["case_id"]})
    data = json.loads(text)
    assert not err and [m["from"] for m in data["messages_with_client"]] == ["행정사", "고객"]


def login_admin(db):
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"),
                           llm_factory=lambda: ScriptedLLM([text_reply("Bạn học năm mấy?"), text_reply("Bạn học năm mấy?")]),
                           office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    return app, tok


def test_web_round_trip(tmp_path):
    db = str(tmp_path / "m.db")
    conn = connect(db)
    r, _ = inquiry(conn)
    admin, tok = login_admin(db)

    page = admin.get(f"/cases/{r['case_id']}").get_data(as_text=True)
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)       # 로그인 후 새 토큰
    assert "고객과 대화" in page and "아직 없는 상담 정보" in page and "Vui lòng đăng nhập" in page
    admin.post(f"/cases/{r['case_id']}/suggest", data={"csrf": tok})
    page = admin.get(f"/cases/{r['case_id']}").get_data(as_text=True)
    assert re.search(r'<textarea name="text"[^>]*>[^<]*Bạn học năm mấy\?', page)     # AI 초안이 입력칸에 들어감
    admin.post(f"/cases/{r['case_id']}/messages", data={"csrf": tok, "text": "몇 학년인가요?"})

    client = create_app(db_path=db, llm_factory=lambda: ScriptedLLM([text_reply("[ko] 3학년입니다")])).test_client()
    H = {"X-Requested-With": "fetch"}
    client.post("/api/start", json={"ack": True}, headers=H)
    cases = client.post("/api/login", json={"code": r["access_code"]}, headers=H).json["cases"]
    talk = cases[0]["talk"]
    assert talk[0]["text"] == "Bạn học năm mấy?" and talk[0]["original"] == "몇 학년인가요?"
    res = client.post("/api/messages", json={"case_id": r["case_id"], "text": "Năm 3"}, headers=H)
    assert res.status_code == 200 and res.json["cases"][0]["talk"][-1]["mine"]
    assert client.post("/api/messages", json={"case_id": r["case_id"], "text": ""}, headers=H).status_code == 400
    assert client.post("/api/messages", json={"case_id": r["case_id"], "text": "x"}).status_code == 403   # CSRF

    home = admin.get("/").get_data(as_text=True)
    assert "새 고객 메시지" in home and "[ko] 3학년입니다" in home


def test_admin_thread_auto_refresh(tmp_path):
    """대화창 자동 불러오기: 말풍선만 돌려주고, 새 고객 메시지가 보이며 읽음 처리, 로그인 없으면 막힘."""
    db = str(tmp_path / "t.db")
    conn = connect(db)
    r, client_actor = inquiry(conn)
    admin, _ = login_admin(db)
    page = admin.get(f"/cases/{r['case_id']}").get_data(as_text=True)
    assert f'data-poll="/cases/{r["case_id"]}/thread"' in page
    messages.send(conn, client_actor, r["case_id"], "Tôi đã nộp rồi")
    res = admin.get(f"/cases/{r['case_id']}/thread")
    html = res.get_data(as_text=True)
    assert res.status_code == 200 and res.headers["Cache-Control"] == "no-store"
    assert "Tôi đã nộp rồi" in html and "<html" not in html and "사건 목록" not in html
    assert conn.execute("SELECT COUNT(*) FROM case_messages WHERE sender='client' AND read_at IS NULL").fetchone()[0] == 0
    assert admin.get("/cases/9999/thread").status_code == 404
    anon = create_admin_app(db_path=db, password_hash=generate_password_hash("pw")).test_client()
    assert anon.get(f"/cases/{r['case_id']}/thread").status_code in (302, 401)


def test_dashboard_live_refresh_keeps_idle_logout_and_flash(tmp_path):
    """오늘 할 일 자동 새로고침: 새 메시지 반영, 화면 메시지(flash)를 먹지 않음, 자리 비움 로그아웃 유지."""
    import time
    db = str(tmp_path / "d.db")
    conn = connect(db)
    r, client_actor = inquiry(conn)
    admin, _ = login_admin(db)
    page = admin.get("/").get_data(as_text=True)
    assert 'data-live="/?live=1"' in page
    messages.send(conn, client_actor, r["case_id"], "Xin chào lần nữa")
    res = admin.get("/?live=1", headers={"X-Poll": "1"})
    assert res.headers["Cache-Control"] == "no-store" and "Xin chào lần nữa" in res.get_data(as_text=True)

    with admin.session_transaction() as s:                       # 다른 화면에서 남긴 안내 메시지
        s["_flashes"] = [("ok", "보냈습니다-표시")]
    assert "보냈습니다-표시" not in admin.get("/?live=1", headers={"X-Poll": "1"}).get_data(as_text=True)
    assert "보냈습니다-표시" in admin.get("/").get_data(as_text=True)  # 사람이 연 화면에는 그대로 보임

    with admin.session_transaction() as s:
        s["seen"] = time.time() - 29 * 60
    admin.get("/?live=1", headers={"X-Poll": "1"})
    admin.get(f"/cases/{r['case_id']}/thread", headers={"X-Poll": "1"})
    with admin.session_transaction() as s:
        assert time.time() - s["seen"] > 28 * 60                # 자동 불러오기는 사용 시간으로 치지 않음
        s["seen"] = time.time() - 31 * 60
    res = admin.get("/?live=1", headers={"X-Poll": "1"})
    assert res.status_code == 302 and "/login" in res.headers["Location"]
