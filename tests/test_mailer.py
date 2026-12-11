"""이메일: 대화창 메시지를 메일로 보내고, 고객 답장을 확인해 대화창으로 가져옴 (가짜 메일 서버로 시험)."""
import re
from email.message import EmailMessage

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM
from db.database import connect
from security.roles import Actor, Role
from tools import mailer, messages, portal
from web.admin import create_admin_app

ADMIN = Actor(Role.ADMIN, "김행정")
OFFICE = "office@gmail.com"


class FakeMail:
    address = OFFICE

    def __init__(self):
        self.sent, self.inbox, self.seen = [], [], []
        self.fail = False

    def send(self, msg):
        if self.fail:
            raise OSError("smtp down")
        self.sent.append(msg)

    def fetch_unseen(self):
        items = [(str(i).encode(), m.as_bytes()) for i, m in enumerate(self.inbox) if i not in self.seen]
        return items, lambda uid: self.seen.append(int(uid))


def reply(to, sender, body, subject="Re: 새 메시지"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, subject
    m.set_content(body)
    return m


@pytest.fixture
def case(conn):
    return portal.submit_inquiry(conn, name="Lan", phone="010-1111-2222", language="vi", service_code="D2_PARTTIME",
                                 message="알바", consent=True, email="Lan@Example.com")


def test_email_saved_lowercase_and_validated(conn, case):
    assert conn.execute("SELECT email FROM clients WHERE id = ?", (case["client_id"],)).fetchone()[0] == "lan@example.com"
    with pytest.raises(ValueError):
        portal.submit_inquiry(conn, name="X", phone="010-1111-3333", language="ko", service_code="D2_PARTTIME",
                              message="", consent=True, email="not-an-email")


def test_send_message_by_email_in_client_language(conn, case):
    mail = FakeMail()
    out = messages.send(conn, ADMIN, case["case_id"], "몇 학년인가요?", lambda t, s, d: "Bạn học năm mấy?")
    to = mailer.email_message(conn, ADMIN, case["case_id"], out["message_id"], mail, "테스트 사무소")
    msg = mail.sent[0]
    assert to == "lan@example.com" and msg["To"] == "lan@example.com"
    body = msg.get_content()
    assert body.startswith("Bạn học năm mấy?") and "몇 학년인가요?" in body and "Trả lời email này" in body
    assert msg["Reply-To"] == mailer.reply_address(OFFICE, case["case_id"])
    assert re.fullmatch(rf"office\+c{case['case_id']}-[0-9a-f]{{10}}@gmail\.com", msg["Reply-To"])
    assert conn.execute("SELECT status FROM mail_log").fetchone()[0] == "sent"


def test_send_failures_are_reported_and_logged(conn, case):
    mail = FakeMail()
    mail.fail = True
    out = messages.send(conn, ADMIN, case["case_id"], "안녕하세요")
    with pytest.raises(mailer.MailError):
        mailer.email_message(conn, ADMIN, case["case_id"], out["message_id"], mail, "O")
    assert conn.execute("SELECT status FROM mail_log").fetchone()[0] == "failed"
    conn.execute("UPDATE clients SET email = NULL")
    with pytest.raises(mailer.MailError):
        mailer.email_message(conn, ADMIN, case["case_id"], out["message_id"], FakeMail(), "O")


def test_reply_imported_only_from_registered_sender_with_valid_tag(conn, case):
    mail = FakeMail()
    cid = case["case_id"]
    good_to = mailer.reply_address(OFFICE, cid)
    mail.inbox = [
        reply(good_to, "Lan <lan@example.com>", "Năm 3 ạ.\n\nOn Fri, office wrote:\n> Bạn học năm mấy?"),
        reply(good_to, "attacker@evil.com", "giả mạo"),                                  # 다른 사람
        reply(f"office+c{cid}-0000000000@gmail.com", "lan@example.com", "tag sai"),        # 확인값 위조
        reply(OFFICE, "friend@example.com", "사무실의 다른 메일"),                           # 사건과 무관
    ]
    r = mailer.fetch_replies(conn, ADMIN, mail, lambda t, s, d: "3학년입니다.")
    assert r == {"imported": 1, "rejected": 2, "attachments": 0}
    assert sorted(mail.seen) == [0, 1, 2]                    # 무관한 메일은 읽음 표시도 안 함
    t = messages.thread(conn, ADMIN, cid)
    assert len(t) == 1 and t[0]["text"] == "3학년입니다." and t[0]["original"] == "Năm 3 ạ."
    # 다시 가져와도 중복 없음
    assert mailer.fetch_replies(conn, ADMIN, mail)["imported"] == 0


def test_strip_quoted_variants():
    assert mailer.strip_quoted("네 맞아요\n\n2026년 12월 11일 (금) 오후 3:00, 사무소 님이 작성:\n> 질문") == "네 맞아요"
    assert mailer.strip_quoted("ok\r\n-----Original Message-----\r\nFrom: x") == "ok"
    assert mailer.strip_quoted("> quoted only") == ""


def test_admin_web_email_and_fetch(tmp_path, monkeypatch):
    db = str(tmp_path / "w.db")
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Lan", phone="010-1111-2222", language="vi", service_code="D2_PARTTIME",
                              message="알바", consent=True)
    mail = FakeMail()
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"), llm_factory=lambda: ScriptedLLM([]),
                           office_name="테스트 사무소", mail_transport=mail).test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    page = app.get(f"/cases/{r['case_id']}").get_data(as_text=True)
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert "(고객 이메일 미등록)" in page
    app.post(f"/cases/{r['case_id']}/email", data={"csrf": tok, "email": "lan@example.com"})
    page = app.get(f"/cases/{r['case_id']}").get_data(as_text=True)
    assert "lan@example.com" in page and 'name="by_email" value="1"\n        checked' in page

    app.post(f"/cases/{r['case_id']}/messages", data={"csrf": tok, "text": "몇 학년?", "by_email": "1"})
    assert len(mail.sent) == 1 and mail.sent[0]["To"] == "lan@example.com"

    mail.inbox = [reply(mailer.reply_address(OFFICE, r["case_id"]), "lan@example.com", "Năm 3")]
    res = app.post("/mail/fetch", data={"csrf": tok}, follow_redirects=True).get_data(as_text=True)
    assert "고객 답장 1건" in res and "Năm 3" in res


def test_no_mail_config_disables_buttons(tmp_path, monkeypatch):
    monkeypatch.delenv("GAA_MAIL_ADDRESS", raising=False)
    monkeypatch.delenv("GAA_MAIL_PASSWORD", raising=False)
    app = create_admin_app(db_path=str(tmp_path / "n.db"), password_hash=generate_password_hash("pw"),
                           llm_factory=lambda: ScriptedLLM([])).test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    home = app.get("/").get_data(as_text=True)
    assert "메일 설정이 없습니다" in home and "<button disabled>받은 메일 가져오기" in home
