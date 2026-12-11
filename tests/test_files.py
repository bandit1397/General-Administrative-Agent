"""서류 업로드: 형식·크기 검사, 암호화 저장, 권한, 고객·관리자 화면."""
import io
import re

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM
from db.database import connect
from security.roles import Actor, Role
from tools import approval, case, contract, files, payment, portal
from tools.service_catalog import get_card
from web.admin import create_admin_app
from web.app import create_app

AI = Actor(Role.AI, "agent")
ADMIN = Actor(Role.ADMIN, "김행정")
PDF = b"%PDF-1.4\n" + b"secret passport scan " * 50
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
H = {"X-Requested-With": "fetch"}


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    d = tmp_path / "uploads"
    monkeypatch.setenv("GAA_UPLOAD_DIR", str(d))
    return d


def collecting_case(conn):
    """서류수집 단계까지 온 웹 신청 사건. (client_id, case_id, 접속 코드)"""
    r = portal.submit_inquiry(conn, name="Lan", phone="010-0000-0000", language="vi", service_code="D2_PARTTIME",
                              message="알바", consent=True)
    cid = r["case_id"]
    case.save_intake(conn, AI, cid, {"visa": "D-2-2"})
    contract.create_quotation(conn, AI, cid)
    approval.request_approval(conn, AI, cid, "요약")
    ap = conn.execute("SELECT id FROM approvals WHERE case_id = ?", (cid,)).fetchone()[0]
    approval.decide(conn, ADMIN, ap, "approve")
    ct = contract.generate_contract(conn, ADMIN, cid, "사무소")["contract_id"]
    contract.sign_contract(conn, Actor(Role.SYSTEM, "s"), ct)
    total = contract.latest_quotation(conn, cid)["total"]
    pid = payment.report_payment(conn, Actor(Role.CLIENT, "c", r["client_id"]), cid, total, "이체")["payment_id"]
    payment.confirm_payment(conn, ADMIN, pid)
    assert case.load(conn, cid)["state"] == "서류수집"
    return r["client_id"], cid, r["access_code"]


def test_store_encrypts_and_roundtrips(conn, upload_dir):
    client_id, cid, _ = collecting_case(conn)
    me = Actor(Role.CLIENT, "c", client_id)
    files.store(conn, me, cid, "여권", "../../여권 스캔.pdf", PDF)
    raw = next((upload_dir / str(cid)).iterdir()).read_bytes()
    assert b"secret passport" not in raw and b"%PDF" not in raw
    up = files.latest_uploads(conn, cid)["여권"]
    assert up["original_name"] == "여권 스캔.pdf" and up["content_type"] == "application/pdf"
    data, meta = files.open_file(conn, ADMIN, cid, up["stored_name"])
    assert data == PDF
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'document.view'").fetchone()[0] == 1


@pytest.mark.parametrize("data", [b"MZ\x90\x00 exe", b"hello text", b""])
def test_rejects_bad_types(conn, upload_dir, data):
    client_id, cid, _ = collecting_case(conn)
    with pytest.raises(files.FileRejected):
        files.store(conn, Actor(Role.CLIENT, "c", client_id), cid, "여권", "x.pdf", data)
    assert not (upload_dir / str(cid)).exists() or not any((upload_dir / str(cid)).iterdir())


def test_rejects_too_large(conn):
    client_id, cid, _ = collecting_case(conn)
    with pytest.raises(files.FileRejected):
        files.store(conn, Actor(Role.CLIENT, "c", client_id), cid, "여권", "a.pdf", b"%PDF-" + b"0" * files.MAX_BYTES)


def test_other_client_and_wrong_state_leave_no_file(conn, upload_dir):
    client_id, cid, _ = collecting_case(conn)
    other = Actor(Role.CLIENT, "x", client_id + 100)
    with pytest.raises(Exception):
        files.store(conn, other, cid, "여권", "a.pdf", PDF)
    with pytest.raises(Exception):
        files.store(conn, Actor(Role.CLIENT, "c", client_id), cid, "없는 서류", "a.pdf", PDF)
    assert not any((upload_dir / str(cid)).iterdir())
    assert conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    with pytest.raises(Exception):
        files.store(conn, AI, cid, "여권", "a.pdf", PDF)          # AI는 파일을 올릴 수 없음


def test_all_uploads_move_case_to_review(conn):
    client_id, cid, _ = collecting_case(conn)
    me = Actor(Role.CLIENT, "c", client_id)
    for d in get_card("D2_PARTTIME")["documents"]:
        files.store(conn, me, cid, d, f"{d}.png", PNG)
    assert case.load(conn, cid)["state"] == "행정사검토"


def test_customer_web_upload_flow(tmp_path):
    db = str(tmp_path / "w.db")
    conn = connect(db)
    _, cid, code = collecting_case(conn)
    client = create_app(db_path=db, llm_factory=lambda: ScriptedLLM([])).test_client()
    client.post("/api/start", json={"ack": True}, headers=H)
    # 로그인 전에는 업로드 불가
    r = client.post("/api/upload", data={"case_id": cid, "doc_type": "여권", "file": (io.BytesIO(PDF), "p.pdf")}, headers=H)
    assert r.status_code == 401
    login = client.post("/api/login", json={"code": code}, headers=H).json
    case_view = login["cases"][0]
    assert case_view["can_upload"] and case_view["docs"][0]["status"] == "미제출"
    # 헤더 없는 요청(다른 사이트 양식)은 거부
    assert client.post("/api/upload", data={"case_id": cid}).status_code == 403
    bad = client.post("/api/upload", data={"case_id": cid, "doc_type": "여권", "file": (io.BytesIO(b"text"), "a.pdf")}, headers=H)
    assert bad.status_code == 400 and "PDF" in bad.json["error"]
    ok = client.post("/api/upload", data={"case_id": cid, "doc_type": "여권", "file": (io.BytesIO(PDF), "p.pdf")}, headers=H)
    assert ok.status_code == 200
    doc = [d for d in ok.json["cases"][0]["docs"] if d["doc_type"] == "여권"][0]
    assert doc["status"] == "submitted" and doc["file"] == "p.pdf"


def test_admin_sees_file_and_can_upload(tmp_path):
    db = str(tmp_path / "a.db")
    conn = connect(db)
    client_id, cid, _ = collecting_case(conn)
    files.store(conn, Actor(Role.CLIENT, "c", client_id), cid, "여권", "passport.pdf", PDF)
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"), llm_factory=lambda: ScriptedLLM([]))
    c = app.test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    c.post("/login", data={"password": "pw", "csrf": tok})
    page = c.get(f"/cases/{cid}").get_data(as_text=True)
    assert "passport.pdf" in page
    stored = files.latest_uploads(conn, cid)["여권"]["stored_name"]
    r = c.get(f"/cases/{cid}/files/{stored}")
    assert r.data == PDF and r.mimetype == "application/pdf" and "sandbox" in r.headers["Content-Security-Policy"]
    assert c.get(f"/cases/{cid}/files/{'0' * 32}").status_code == 404
    assert c.get(f"/cases/{cid + 1}/files/{stored}").status_code == 404
    # 행정사가 방문 제출 서류를 스캔해 올림
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    c.post(f"/cases/{cid}/doc_submit", data={"csrf": tok, "doc_type": "외국인등록증",
                                              "file": (io.BytesIO(PNG), "arc.png")}, content_type="multipart/form-data")
    up = files.latest_uploads(conn, cid)["외국인등록증"]
    assert up["actor_role"] == "admin" and up["content_type"] == "image/png"


def test_customer_sees_translated_document_names(tmp_path):
    db = str(tmp_path / "t.db")
    _, cid, code = collecting_case(connect(db))
    client = create_app(db_path=db, llm_factory=lambda: ScriptedLLM([])).test_client()
    client.get("/?lang=en")
    docs = client.post("/api/login", json={"code": code}, headers=H).json["cases"][0]["docs"]
    first = docs[0]
    assert first["doc_type"] == "여권" and first["label"] == "Passport (여권)"
    assert all(d["label"] != d["doc_type"] for d in docs)      # 모든 서류가 번역됨
