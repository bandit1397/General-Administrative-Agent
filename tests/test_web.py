"""3단계 고객 창구: 웹 API, 권한, 접속 코드, 다국어."""
import pytest

from agent.llm import ScriptedLLM, parse_content, text_reply, tool_reply
from agent.toolsets import CLIENT, STAFF, VISITOR
from db.database import connect
from security.roles import Actor, Role
from tools import portal
from tools.client import create_client
from web.app import create_app

H = {"X-Requested-With": "fetch"}


class Box:
    """테스트마다 응답을 넣어 주는 LLM."""

    def __init__(self):
        self.llm = ScriptedLLM([])

    def factory(self):
        return self.llm


@pytest.fixture
def env(tmp_path):
    box = Box()
    db = str(tmp_path / "web.db")
    app = create_app(db_path=db, llm_factory=box.factory, office_name="테스트 사무소")
    app.config["TESTING"] = True
    return app.test_client(), box, db


def post(client, path, data):
    return client.post(path, json=data, headers=H)


def start(client):
    assert post(client, "/api/start", {"ack": True}).status_code == 200


def test_page_renders_in_each_language(env):
    client, _, _ = env
    for lang, word in [("ko", "상담 시작"), ("en", "Start"), ("vi", "Bắt đầu"), ("zh", "开始咨询")]:
        html = client.get(f"/?lang={lang}").get_data(as_text=True)
        assert word in html and "테스트 사무소" in html


def test_security_headers_and_csrf(env):
    client, _, _ = env
    r = client.get("/")
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert client.post("/api/start", json={"ack": True}).status_code == 403          # 헤더 없음
    assert client.post("/api/start", json={"ack": True}, headers={**H, "Origin": "https://evil.example"}).status_code == 403


def test_chat_requires_notice_ack(env):
    client, _, _ = env
    assert post(client, "/api/chat", {"message": "hi"}).status_code == 400


def test_visitor_chat_masks_and_uses_visitor_tools(env):
    client, box, _ = env
    box.llm._replies += [tool_reply(("get_service_info", {"service_code": "D2_PARTTIME"})),
                         text_reply("Bạn cần giấy phép hoạt động ngoài tư cách lưu trú.")]
    client.get("/?lang=vi")
    start(client)
    r = post(client, "/api/chat", {"message": "Tôi là du học sinh, hộ chiếu C12345678"})
    assert r.status_code == 200 and "giấy phép" in r.json["reply"]
    sent = box.llm.calls[0]
    assert "C12345678" not in sent["messages"][0]["content"] and "(UI language: vi)" in sent["messages"][0]["content"]
    assert {t["name"] for t in sent["tools"]} == set(VISITOR.tools)
    # 고객 쪽 정보에서 내부 항목(escalate_if)은 빠짐
    assert "escalate_if" not in box.llm.calls[1]["messages"][-1]["content"][0]["content"]


def test_customer_toolsets_have_no_write_tools():
    writes = {"register_client", "open_case", "save_intake", "create_quotation", "request_approval",
              "find_clients", "list_open_cases"}
    assert not (set(VISITOR.tools) | set(CLIENT.tools)) & writes
    assert set(VISITOR.tools) < set(CLIENT.tools)
    assert writes <= set(STAFF.tools)


def test_guard_appends_disclaimer(env):
    client, box, _ = env
    box.llm._replies.append(text_reply("This is 100% approved, guaranteed."))
    client.get("/?lang=en")
    start(client)
    reply = post(client, "/api/chat", {"message": "will I get it?"}).json["reply"]
    assert "does not guarantee approval" in reply


def test_rate_limit_and_length(env):
    client, box, _ = env
    start(client)
    assert post(client, "/api/chat", {"message": "x" * 1501}).status_code == 400
    box.llm._replies += [text_reply("ok") for _ in range(25)]
    codes = [post(client, "/api/chat", {"message": "q"}).status_code for _ in range(21)]
    assert codes[:20] == [200] * 20 and codes[20] == 429


def test_api_error_returns_generic_message(env):
    client, box, _ = env
    start(client)
    r = post(client, "/api/chat", {"message": "hi"})     # 준비된 응답 없음 → 예외
    assert r.status_code == 502 and r.json["error"]


def test_inquiry_creates_case_and_code_then_login(env):
    client, box, db = env
    box.llm._replies.append(text_reply("안내드립니다."))
    start(client)
    post(client, "/api/chat", {"message": "시간제취업 문의, 연락처 010-1234-5678"})
    bad = post(client, "/api/inquiry", {"name": "A", "phone": "01012345678", "service_code": "D2_PARTTIME",
                                         "consent": False})
    assert bad.status_code == 400
    r = post(client, "/api/inquiry", {"name": "Nguyen Van Minh", "phone": "010-1234-5678", "nationality": "Vietnam",
                                       "service_code": "D2_PARTTIME", "message": "방학 아르바이트", "consent": True})
    assert r.status_code == 200 and r.json["request_no"].startswith("REQ-")
    code = r.json["access_code"]
    conn = connect(db)
    assert conn.execute("SELECT state FROM cases").fetchone()[0] == "문의"
    msgs = [m[0] for m in conn.execute("SELECT message FROM consultations ORDER BY id")]
    assert "방학 아르바이트" in msgs[0] and not any("1234-5678" in m for m in msgs)       # 기록도 마스킹
    assert code not in str(conn.execute("SELECT token_hash FROM portal_tokens").fetchall())  # 해시만 저장
    admin = Actor(Role.ADMIN, "admin")
    assert portal.web_inquiries(conn, admin)[0]["name"] == "Nguyen Van Minh"

    other = env[0].application.test_client()
    other.get("/?lang=zh")
    assert post(other, "/api/login", {"code": "WRONG-CODE-0000"}).status_code == 401
    ok = post(other, "/api/login", {"code": code.lower()})
    assert ok.status_code == 200 and ok.json["cases"][0]["state"] == "咨询"


def test_logged_in_client_only_sees_own_cases(env):
    client, box, db = env
    conn = connect(db)
    ai = Actor(Role.AI, "agent")
    me = create_client(conn, ai, "Me", consent=True)
    other = create_client(conn, ai, "Other", consent=True)
    from tools import case
    mine = case.open_case(conn, ai, me, "D2_PARTTIME")["case_id"]
    theirs = case.open_case(conn, ai, other, "STAY_EXTENSION")["case_id"]
    code = portal.issue_token(conn, Actor(Role.ADMIN, "admin"), me)

    box.llm._replies += [tool_reply(("get_my_cases", {}), ("get_case_status", {"case_id": theirs}),
                                    ("get_case_status", {"case_id": mine})),
                         text_reply("현재 문의 단계입니다.")]
    start(client)
    post(client, "/api/login", {"code": code})
    assert post(client, "/api/chat", {"message": "내 사건 어떻게 됐어요?"}).status_code == 200
    results = box.llm.calls[1]["messages"][-1]["content"]
    assert f'"case_id": {mine}' in results[0]["content"] and f'"case_id": {theirs}' not in results[0]["content"]
    assert results[1]["is_error"] and "다른 고객" in results[1]["content"]
    assert not results[2]["is_error"]
    assert {t["name"] for t in box.llm.calls[0]["tools"]} == set(CLIENT.tools)


def test_reissued_token_revokes_old(env):
    _, _, db = env
    conn = connect(db)
    cid = create_client(conn, Actor(Role.AI, "agent"), "A", consent=True)
    admin = Actor(Role.ADMIN, "admin")
    old = portal.issue_token(conn, admin, cid)
    new = portal.issue_token(conn, admin, cid)
    assert portal.resolve_token(conn, old) is None and portal.resolve_token(conn, new) == cid


def test_ai_off_when_llm_unavailable(tmp_path):
    def broken():
        raise RuntimeError("no credentials")
    client = create_app(db_path=str(tmp_path / "x.db"), llm_factory=broken).test_client()
    start(client)
    r = post(client, "/api/chat", {"message": "hi"})
    assert r.status_code == 200 and "상담 신청" in r.json["reply"]


def test_refusal_from_model_is_handled(env):
    client, box, _ = env
    box.llm._replies.append(parse_content([], "refusal"))
    start(client)
    r = post(client, "/api/chat", {"message": "x"})
    assert r.status_code == 200 and r.json["reply"]
