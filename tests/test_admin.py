"""관리자 웹 화면: 로그인, CSRF, 전체 업무 흐름, 접속 코드, AI 직원."""
import re
from datetime import date, timedelta

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM, text_reply, tool_reply
from db.database import connect
from security.roles import Actor, Role
from tools import approval, case, contract, portal
from tools.client import create_client
from web.admin import create_admin_app

AI = Actor(Role.AI, "agent")
PW = "correct horse battery"
INTAKE = {"visa": "D-2-2", "year": 3, "topik": 4, "gpa": 3.5, "workplace_type": "음식점"}


@pytest.fixture
def env(tmp_path):
    db = str(tmp_path / "admin.db")
    llm = ScriptedLLM([])
    app = create_admin_app(db_path=db, password_hash=generate_password_hash(PW), llm_factory=lambda: llm,
                           office_name="테스트 사무소", admin_id="김행정")
    app.config["TESTING"] = True
    return app.test_client(), db, llm


def csrf(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(client):
    r = client.post("/login", data={"password": PW, "csrf": csrf(client)})
    assert r.status_code == 302


def post(client, path, **data):
    return client.post(path, data={**data, "csrf": csrf(client, "/")}, follow_redirects=True)


def pending_case(db):
    """AI 직원이 견적까지 만들고 승인 요청한 사건."""
    conn = connect(db)
    cid = create_client(conn, AI, "Nguyen Van Minh", nationality="Vietnam", language="vi",
                        passport_no="C12345678", phone="010-1111-2222", consent=True)
    case_id = case.open_case(conn, AI, cid, "D2_PARTTIME")["case_id"]
    case.save_intake(conn, AI, case_id, INTAKE)
    contract.create_quotation(conn, AI, case_id)
    approval.request_approval(conn, AI, case_id, "방학 중 음식점 근무 희망")
    return conn, case_id


def test_pages_require_login(env):
    client, _, _ = env
    for path in ["/", "/approvals", "/cases", "/deadlines", "/assistant", "/audit", "/cases/1"]:
        r = client.get(path)
        assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_wrong_password_and_lockout(env):
    client, db, _ = env
    for _ in range(5):
        assert client.post("/login", data={"password": "nope", "csrf": csrf(client)}).status_code == 401
    # 잠긴 동안에는 맞는 비밀번호도 거부
    assert client.post("/login", data={"password": PW, "csrf": csrf(client)}).status_code == 401
    assert connect(db).execute("SELECT COUNT(*) FROM audit_log WHERE action='admin.login_failed'").fetchone()[0] == 5


def test_post_without_csrf_rejected(env):
    client, _, _ = env
    login(client)
    assert client.post("/approvals/1", data={"decision": "approve"}).status_code == 400


def test_no_password_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("GAA_ADMIN_PASSWORD_HASH", raising=False)
    client = create_admin_app(db_path=str(tmp_path / "x.db")).test_client()
    assert "비밀번호가 설정되지 않았습니다" in client.get("/login").get_data(as_text=True)


def test_open_redirect_blocked(env):
    client, _, _ = env
    r = client.post("/login?next=//evil.example", data={"password": PW, "csrf": csrf(client)})
    assert r.headers["Location"] == "/"


def test_full_case_lifecycle_through_admin_web(env):
    client, db, _ = env
    conn, case_id = pending_case(db)
    login(client)

    home = client.get("/").get_data(as_text=True)
    assert "Nguyen Van Minh" in home and "C12345678" not in home

    page = client.get("/approvals").get_data(as_text=True)
    assert "확인 필요" in page and "110,000원" in page
    ap_id = conn.execute("SELECT id FROM approvals").fetchone()[0]
    # 거절·보완에는 사유 필요
    assert "사유를 적어" in post(client, f"/approvals/{ap_id}", decision="reject").get_data(as_text=True)
    assert "수임 승인 처리했습니다" in post(client, f"/approvals/{ap_id}", decision="approve", note="OK").get_data(as_text=True)

    base = f"/cases/{case_id}"
    post(client, f"{base}/contract")
    ct = conn.execute("SELECT id, body FROM contracts").fetchone()
    assert "테스트 사무소" in ct["body"]
    post(client, f"{base}/sign", contract_id=ct["id"], method="서면")
    assert case.load(conn, case_id)["state"] == "계약완료"

    # 금액이 틀린 입금은 확인 불가
    post(client, f"{base}/payment", amount="100,000", method="계좌이체", reference="NGUYEN")
    bad = conn.execute("SELECT id FROM payments").fetchone()[0]
    assert "견적 합계와 다릅니다" in post(client, f"{base}/confirm", payment_id=bad).get_data(as_text=True)
    post(client, f"{base}/payment", amount="110000", method="계좌이체")
    good = conn.execute("SELECT MAX(id) FROM payments").fetchone()[0]
    post(client, f"{base}/confirm", payment_id=good)
    row = case.load(conn, case_id)
    assert row["state"] == "서류수집" and row["case_no"].startswith("IM-")

    from tools.service_catalog import get_card
    docs = get_card("D2_PARTTIME")["documents"]
    for d in docs:
        post(client, f"{base}/doc_submit", doc_type=d)
    assert case.load(conn, case_id)["state"] == "행정사검토"
    post(client, f"{base}/doc_reject", doc_type=docs[0], note="사본 흐림")
    assert case.load(conn, case_id)["state"] == "서류수집"
    post(client, f"{base}/doc_submit", doc_type=docs[0])

    post(client, f"{base}/file", receipt_no="HK-0001")
    assert case.load(conn, case_id)["state"] == "심사중"
    until = (date.today() + timedelta(days=200)).isoformat()
    post(client, f"{base}/result", result="허가", permit_until=until)
    assert case.load(conn, case_id)["state"] == "사후관리"
    assert until in client.get("/deadlines?days=365").get_data(as_text=True)

    post(client, f"{base}/note", note="고객에게 결과 전화 안내함")
    page = client.get(base).get_data(as_text=True)
    assert "고객에게 결과 전화 안내함" in page and "C123" in page and "C12345678" not in page

    actors = {r[0] for r in conn.execute("SELECT actor_id FROM audit_log WHERE actor_role = 'admin'")}
    assert actors == {"김행정"}
    assert "approval.approve" in client.get("/audit").get_data(as_text=True)


def test_cancel_requires_reason_and_blocks_later_work(env):
    client, db, _ = env
    conn, case_id = pending_case(db)
    login(client)
    assert "값을 입력하세요" in post(client, f"/cases/{case_id}/cancel", note="").get_data(as_text=True)
    post(client, f"/cases/{case_id}/cancel", note="고객 요청")
    assert case.load(conn, case_id)["state"] == "취소"
    assert "더 이상 진행할 수 없습니다" in post(client, f"/cases/{case_id}/file", receipt_no="X").get_data(as_text=True)


def test_token_reissue_shown_once_not_in_cookie(env):
    client, db, _ = env
    conn, case_id = pending_case(db)
    login(client)
    r = client.post(f"/cases/{case_id}/token", data={"csrf": csrf(client, "/")})
    code = re.search(r'class="code">([A-Z0-9-]+)<', r.get_data(as_text=True)).group(1)
    assert portal.resolve_token(conn, code) is not None
    assert code not in r.headers.get("Set-Cookie", "")
    assert code not in client.get(f"/cases/{case_id}").get_data(as_text=True)


def test_inquiry_prefills_assistant_and_ai_runs_as_ai(env):
    client, db, llm = env
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Lan", phone="010-0000-0000", language="vi", service_code="STAY_EXTENSION",
                              message="연장하고 싶어요", consent=True)
    login(client)
    assert "연장하고 싶어요" in client.get("/").get_data(as_text=True)
    page = client.get(f"/assistant?case={r['case_id']}").get_data(as_text=True)
    assert f"사건 ID {r['case_id']}" in page and "get_case_detail" in page and "새 사건은 만들지 마세요" in page

    llm._replies += [tool_reply(("get_case_status", {"case_id": r["case_id"]})), text_reply("검토 초안입니다.")]
    page = post(client, "/assistant", message="사건 검토해 줘. 여권 M12345678").get_data(as_text=True)
    assert "검토 초안입니다." in page and "get_case_status" in page
    assert "M12345678" not in llm.calls[0]["messages"][0]["content"]
    assert "approve" not in {t["name"] for t in llm.calls[0]["tools"]}
    roles = {r[0] for r in conn.execute("SELECT actor_role FROM audit_log WHERE action = 'agent.tool'")}
    assert roles == {"ai"}


def test_assistant_api_failure_is_reported(env):
    client, _, _ = env
    login(client)
    page = post(client, "/assistant", message="hi").get_data(as_text=True)   # 준비된 응답 없음 → 예외
    assert "AI 호출에 실패했습니다" in page


def test_case_search_and_404(env):
    client, db, _ = env
    pending_case(db)
    login(client)
    assert "Nguyen" in client.get("/cases?q=Nguy").get_data(as_text=True)
    assert "Nguyen" not in client.get("/cases?state=취소").get_data(as_text=True)
    assert client.get("/cases/999").status_code == 404


def test_admin_can_run_consultation_without_ai(env):
    """AI 없이 행정사가 웹 신청 건을 상담 → 견적 → 승인함 → 승인까지 직접 진행."""
    client, db, llm = env
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Lan", phone="010-0000-0000", language="vi", service_code="D2_PARTTIME",
                              message="방학 아르바이트", consent=True)
    base = f"/cases/{r['case_id']}"
    login(client)
    page = client.get(base).get_data(as_text=True)
    assert "상담 정보 저장" in page and "TOPIK 급수" in page

    assert "입력한 상담 정보가 없습니다" in post(client, f"{base}/intake").get_data(as_text=True)
    assert "형식이 올바르지 않습니다" in post(client, f"{base}/intake", in_year="삼").get_data(as_text=True)
    post(client, f"{base}/intake", in_visa="D-2-2", in_year="3", in_topik="4", memo="전화 상담")
    row = case.load(conn, r["case_id"])
    assert row["state"] == "상담중" and '"topik": 4' in row["intake"]
    page = post(client, f"{base}/intake", in_gpa="3.5", in_workplace_type="음식점").get_data(as_text=True)
    assert "견적 만들기" in page and '"visa": "D-2-2"' in case.load(conn, r["case_id"])["intake"]

    post(client, f"{base}/quote")
    assert case.load(conn, r["case_id"])["state"] == "견적발송"
    post(client, f"{base}/requote")                       # 되돌렸다가 다시 견적
    assert case.load(conn, r["case_id"])["state"] == "상담중"
    post(client, f"{base}/quote")
    assert "값을 입력하세요" in post(client, f"{base}/submit_approval", summary="").get_data(as_text=True)
    post(client, f"{base}/submit_approval", summary="3학년, TOPIK 4급, 음식점")
    assert case.load(conn, r["case_id"])["state"] == "승인대기"
    ap_id = conn.execute("SELECT id FROM approvals").fetchone()[0]
    post(client, f"/approvals/{ap_id}", decision="approve")
    assert case.load(conn, r["case_id"])["state"] == "수임승인"

    assert llm.calls == []                                # AI는 한 번도 호출되지 않음
    events = conn.execute("SELECT actor_role FROM case_events WHERE case_id = ? AND from_state IS NOT NULL",
                          (r["case_id"],)).fetchall()
    assert {e[0] for e in events} == {"admin"}
    assert "전화 상담" in client.get(base).get_data(as_text=True)


def test_bool_and_date_inputs(env):
    client, db, _ = env
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="W", phone="010-0000-0000", language="zh", service_code="STAY_EXTENSION",
                              message="연장", consent=True)
    login(client)
    post(client, f"/cases/{r['case_id']}/intake", in_visa="D-2", in_expiry_date="2027-03-01", in_purpose_continues="yes")
    intake = case.load(conn, r["case_id"])["intake"]
    assert '"expiry_date": "2027-03-01"' in intake and '"purpose_continues": true' in intake
