"""만료일 알림: 초안 생성(구간별 1회), 고객 언어, 승인 전 비공개, 보냄 기록, 관리 화면·고객 포털."""
import re
from datetime import date, timedelta

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM
from db.database import connect
from security.roles import Actor, PermissionDenied, Role
from tools import portal, reminders, schedule
from tools.client import create_client
from web.admin import create_admin_app
from web.app import create_app

AI = Actor(Role.AI, "agent")
ADMIN = Actor(Role.ADMIN, "김행정")
TODAY = date(2026, 12, 11)


def deadline(conn, days, lang="vi", name="Lan"):
    cid = create_client(conn, AI, name, language=lang, phone="010-0000-0000", consent=True)
    schedule.add_deadline(conn, ADMIN, cid, "체류기간 만료", (TODAY + timedelta(days=days)).isoformat())
    return cid


def test_drafts_once_per_bucket_in_client_language(conn):
    deadline(conn, 85, "vi")
    deadline(conn, 25, "zh", "Wang")
    deadline(conn, 200, "en", "Far")                      # 90일 밖: 아직 없음
    assert reminders.make_drafts(conn, ADMIN, TODAY, office="테스트 사무소", phone="02-000-0000") == 2
    assert reminders.make_drafts(conn, ADMIN, TODAY) == 0             # 같은 구간은 다시 만들지 않음
    rows = {r["name"]: r for r in reminders.listing(conn, ADMIN, "draft")}
    assert rows["Lan"]["bucket"] == 90 and "còn 85 ngày" in rows["Lan"]["body"] and "02-000-0000" in rows["Lan"]["body"]
    assert rows["Wang"]["bucket"] == 30 and "还剩25天" in rows["Wang"]["body"]
    # 시간이 지나 60일 구간에 들어가면 새 초안
    assert reminders.make_drafts(conn, ADMIN, TODAY + timedelta(days=30)) == 1


def test_messages_never_promise_approval():
    from security.output_guard import check_output
    for lang in reminders.TEMPLATES:
        body = reminders.render(lang, name="A", kind="체류기간 만료", due="2027-01-01", days=30, office="O", phone=None)
        assert not check_output(body)


def test_approve_skip_send_rules(conn):
    deadline(conn, 50)
    reminders.make_drafts(conn, ADMIN, TODAY)
    rid = reminders.listing(conn, ADMIN)[0]["id"]
    with pytest.raises(ValueError):
        reminders.mark_sent(conn, ADMIN, rid, "문자")           # 승인 전에는 보낼 수 없음
    with pytest.raises(ValueError):
        reminders.approve(conn, ADMIN, rid, "  ")
    with pytest.raises(PermissionDenied):
        reminders.approve(conn, AI, rid, "x")                   # AI는 승인 못 함
    reminders.approve(conn, ADMIN, rid, "고친 안내문")
    reminders.mark_sent(conn, ADMIN, rid, "카카오톡")
    r = reminders.listing(conn, ADMIN, "sent")[0]
    assert r["body"] == "고친 안내문" and r["sent_via"] == "카카오톡"
    with pytest.raises(ValueError):
        reminders.skip(conn, ADMIN, rid)
    actions = {a[0] for a in conn.execute("SELECT action FROM audit_log WHERE action LIKE 'reminder.%'")}
    assert actions == {"reminder.draft", "reminder.approve", "reminder.sent"}


def test_client_sees_only_own_approved(conn):
    me = deadline(conn, 40, name="Me")
    other = deadline(conn, 40, name="Other")
    reminders.make_drafts(conn, ADMIN, date.today())
    mine = conn.execute("SELECT id FROM reminders WHERE client_id = ?", (me,)).fetchone()[0]
    theirs = conn.execute("SELECT id FROM reminders WHERE client_id = ?", (other,)).fetchone()[0]
    actor = Actor(Role.CLIENT, "c", me)
    assert reminders.for_client(conn, actor) == []              # 초안은 안 보임
    reminders.approve(conn, ADMIN, mine, "내 안내")
    reminders.approve(conn, ADMIN, theirs, "남의 안내")
    assert [n["body"] for n in reminders.for_client(conn, actor)] == ["내 안내"]


def test_admin_page_and_portal(tmp_path):
    db = str(tmp_path / "r.db")
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Lan", phone="010-1", language="en", service_code="STAY_EXTENSION",
                              message="연장", consent=True)
    schedule.add_deadline(conn, ADMIN, r["client_id"], "체류기간 만료", (date.today() + timedelta(days=20)).isoformat())

    admin = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"),
                             llm_factory=lambda: ScriptedLLM([]), office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', admin.get("/login").get_data(as_text=True)).group(1)
    admin.post("/login", data={"password": "pw", "csrf": tok})
    home = admin.get("/").get_data(as_text=True)
    assert "보낼 만료 알림" in home
    page = admin.get("/reminders").get_data(as_text=True)
    assert "days left" in page and "테스트 사무소" in page
    rid = conn.execute("SELECT id FROM reminders").fetchone()[0]
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    admin.post(f"/reminders/{rid}", data={"csrf": tok, "action": "approve", "body": "Please renew soon."})
    page = admin.get("/reminders?status=approved").get_data(as_text=True)
    assert "복사" in page and "보냄으로 기록" in page

    client = create_app(db_path=db, llm_factory=lambda: ScriptedLLM([])).test_client()
    H = {"X-Requested-With": "fetch"}
    client.post("/api/start", json={"ack": True}, headers=H)
    notices = client.post("/api/login", json={"code": r["access_code"]}, headers=H).json["notices"]
    assert [n["body"] for n in notices] == ["Please renew soon."]
