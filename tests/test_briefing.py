"""개편 2단계: 대화를 반영한 AI 사건 요약, 절차·서류 안내문, 대화창 서류 요청과 업로드 연결."""
import json
import re

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM, text_reply
from db.database import connect
from security.roles import Actor, Role
from tools import briefing, messages, portal
from web.admin import create_admin_app
from web.app import create_app

ADMIN = Actor(Role.ADMIN, "김행정")
H = {"X-Requested-With": "fetch"}
DOCS = ["여권", "외국인등록증", "체류지 입증서류", "체류 목적 입증서류 (재학증명서, 재직증명서 등)"]
PDF = b"%PDF-1.4 test"


def new_case(conn, state=None):
    r = portal.submit_inquiry(conn, name="Tran Thi Lan", phone="010-1111-2222", language="vi",
                              service_code="STAY_EXTENSION", message="비자 연장, 여권 M12345678", consent=True)
    conn.execute("UPDATE cases SET intake = ? WHERE id = ?", (json.dumps({"visa": "D-2"}), r["case_id"]))
    if state:
        conn.execute("UPDATE cases SET state = ? WHERE id = ?", (state, r["case_id"]))
    conn.commit()
    return r, Actor(Role.CLIENT, f"client:{r['client_id']}", r["client_id"])


# ── 요약 ──────────────────────────────────────────────────────────────
def test_summary_without_ai_lists_facts_and_gaps(conn):
    r, client = new_case(conn)
    messages.send(conn, client, r["case_id"], "Tôi học năm 3")
    s = briefing.summarize(conn, ADMIN, r["case_id"])
    assert s["by"] == "기본" and "현재 체류자격 D-2" in s["text"] and "체류 만료일" in s["text"]
    assert "고객 메시지 1건" in s["text"]
    latest = briefing.latest_summary(conn, r["case_id"])
    assert latest["text"] == s["text"] and latest["newer_messages"] == 0
    conn.execute("UPDATE case_briefs SET created_at = '2000-01-01T00:00:00'")
    assert briefing.latest_summary(conn, r["case_id"])["newer_messages"] == 1      # 요약 뒤에 온 메시지 표시


def test_summary_reads_conversation_masked_and_guarded(conn):
    r, client = new_case(conn)
    messages.send(conn, ADMIN, r["case_id"], "만료일이 언제인가요?")
    messages.send(conn, client, r["case_id"], "2027-01-20, hộ chiếu M12345678")
    llm = ScriptedLLM([text_reply("고객 상황: D-2 연장 희망.\n확인된 사실: 만료일 2027-01-20 (대화창).")])
    s = briefing.summarize(conn, ADMIN, r["case_id"], llm)
    sent = llm.calls[0]["messages"][0]["content"]
    assert s["by"] == "AI" and "2027-01-20" in sent and "만료일이 언제인가요" in sent and "M12345678" not in sent
    bad = briefing.summarize(conn, ADMIN, r["case_id"], ScriptedLLM([text_reply("반드시 허가됩니다.")]))
    assert bad["by"] == "기본" and "반드시" not in bad["text"]


# ── 안내문 ─────────────────────────────────────────────────────────────
def test_guide_keeps_every_document(conn):
    r, _ = new_case(conn, "서류수집")
    g = briefing.procedure_guide(conn, ADMIN, r["case_id"])
    assert g["by"] == "기본" and g["docs"] == DOCS and all(d in g["text"] for d in DOCS)
    assert "1. 계약·수임료 입금 (완료)" in g["text"] and "정부 수수료" in g["text"] and "보장" in g["text"]
    missing_one = ScriptedLLM([text_reply("서류: 여권, 외국인등록증만 주세요.")])
    assert briefing.procedure_guide(conn, ADMIN, r["case_id"], missing_one)["by"] == "기본"
    good = ScriptedLLM([text_reply("안내드립니다.\n" + "\n".join(f"- {d}: 설명" for d in DOCS))])
    assert briefing.procedure_guide(conn, ADMIN, r["case_id"], good)["by"] == "AI"


# ── 서류 요청 메시지 ────────────────────────────────────────────────────
def test_request_messages_carry_docs_and_status(conn):
    r, client = new_case(conn, "서류수집")
    with pytest.raises(ValueError):
        messages.send(conn, ADMIN, r["case_id"], "x", kind="request", docs=[])           # 서류 없음
    with pytest.raises(ValueError):
        messages.send(conn, ADMIN, r["case_id"], "x", kind="request", docs=["주민등록등본"])  # 이 업무 서류 아님
    with pytest.raises(ValueError):
        messages.send(conn, client, r["case_id"], "x", kind="request", docs=["여권"])     # 고객은 요청 불가
    text = messages.request_text(["외국인등록증", "여권"])
    messages.send(conn, ADMIN, r["case_id"], text, kind="request", docs=["외국인등록증", "여권"])
    conn.execute("INSERT INTO documents (case_id, doc_type, status, created_at) VALUES (?, '여권', 'submitted', 'now')",
                 (r["case_id"],))
    m = messages.thread(conn, client, r["case_id"])[-1]
    assert m["kind"] == "request" and "- 여권" in m["text"]
    assert m["docs"] == [{"doc_type": "여권", "status": "submitted"}, {"doc_type": "외국인등록증", "status": "미제출"}]


# ── 화면 ──────────────────────────────────────────────────────────────
def admin_client(db, llm_replies=()):
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"),
                           llm_factory=lambda: ScriptedLLM([text_reply(x) for x in llm_replies]),
                           office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    return app


def csrf(page):
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_admin_screens_and_client_upload_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("GAA_UPLOAD_DIR", str(tmp_path / "up"))
    db = str(tmp_path / "b.db")
    conn = connect(db)
    r, _ = new_case(conn, "서류수집")
    cid = r["case_id"]
    admin = admin_client(db)                            # AI 응답 없음 → 번역·요약은 기본으로
    page = admin.get(f"/cases/{cid}").get_data(as_text=True)
    tok = csrf(page)
    assert "AI 사건 요약" in page and "대화창으로 서류 요청하기" in page and "AI 절차·서류 안내문 만들기" in page

    # 요약 → 사건 화면
    admin.post(f"/cases/{cid}/summary", data={"csrf": tok})
    assert "현재 체류자격 D-2" in admin.get(f"/cases/{cid}").get_data(as_text=True)

    # 안내문 → 입력칸에 초안과 서류 목록, 보내면 guide 메시지
    admin.post(f"/cases/{cid}/guide", data={"csrf": tok})
    page = admin.get(f"/cases/{cid}").get_data(as_text=True)
    assert 'name="kind" value="guide"' in page and page.count('type="hidden" name="docs"') == 4
    admin.post(f"/cases/{cid}/messages", data={"csrf": tok, "text": "안내문", "kind": "guide", "docs": DOCS})
    # 서류 요청
    admin.post(f"/cases/{cid}/docrequest", data={"csrf": tok, "docs": ["여권"], "note": "여권 사진면을 올려 주세요."})
    kinds = [k for (k,) in conn.execute("SELECT kind FROM case_messages WHERE case_id = ? ORDER BY id", (cid,))]
    assert kinds == ["guide", "request"]

    # 고객: 메시지 안 서류 목록 → 업로드 → 대화창 '서류 제출' 알림
    client = create_app(db_path=db).test_client()
    client.post("/api/start", json={"ack": True}, headers=H)
    talk = client.post("/api/login", json={"code": r["access_code"]}, headers=H).json["cases"][0]["talk"]
    assert talk[-1]["kind"] == "request" and talk[-1]["docs"][0]["doc_type"] == "여권"
    assert talk[-1]["docs"][0]["label"] == "여권" and len(talk[0]["docs"]) == 4         # 화면 언어(기본 한국어) 이름
    from io import BytesIO
    res = client.post("/api/upload", headers=H, content_type="multipart/form-data",
                      data={"case_id": str(cid), "doc_type": "여권", "file": (BytesIO(PDF), "p.pdf")})
    assert res.status_code == 200
    talk = res.json["cases"][0]["talk"]
    assert talk[-1]["kind"] == "upload" and talk[-1]["mine"] and talk[-2]["docs"][0]["status"] == "submitted"

    home = admin.get("/").get_data(as_text=True)
    assert "서류를 올렸습니다: 여권" in home                                            # 행정사 새 메시지

    # 반려 + 대화창으로 다시 요청
    admin.post(f"/cases/{cid}/doc_reject", data={"csrf": tok, "doc_type": "여권", "note": "흐림", "notify": "1"})
    last = conn.execute("SELECT kind, docs, body FROM case_messages WHERE case_id = ? ORDER BY id DESC", (cid,)).fetchone()
    assert last["kind"] == "request" and json.loads(last["docs"]) == ["여권"] and "흐림" in last["body"]


def test_approvals_page_shows_summary(tmp_path):
    db = str(tmp_path / "a.db")
    conn = connect(db)
    r, _ = new_case(conn, "승인대기")
    conn.execute("INSERT INTO approvals (case_id, summary, eligibility, requested_at) VALUES (?, 'AI직원 요약', NULL, 'now')",
                 (r["case_id"],))
    conn.commit()
    admin = admin_client(db, ["고객 상황: 대화 반영 요약입니다."])
    page = admin.get("/approvals").get_data(as_text=True)
    assert "AI 사건 요약 (대화 반영)" in page and "아직 없습니다" in page
    res = admin.post(f"/cases/{r['case_id']}/summary", data={"csrf": csrf(page), "next": "approvals"})
    assert res.headers["Location"].endswith(f"/approvals#a{r['case_id']}")
    assert "대화 반영 요약입니다" in admin.get("/approvals").get_data(as_text=True)


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE case_messages (id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, sender TEXT NOT NULL,"
                " author TEXT NOT NULL, lang TEXT NOT NULL, body TEXT NOT NULL, body_ko TEXT, body_client TEXT,"
                " translated INTEGER NOT NULL DEFAULT 0, read_at TEXT, created_at TEXT NOT NULL)")
    old.commit()
    old.close()
    cols = {row[1] for row in connect(db).execute("PRAGMA table_info(case_messages)")}
    assert {"kind", "docs"} <= cols
