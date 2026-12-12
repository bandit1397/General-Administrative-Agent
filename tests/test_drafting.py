"""서류 작성: 위임장·통합신청서 기재 사항(서식 채우기), 사유서·기타(AI 초안), 확정 규칙, 관리 화면."""
import json
import re

import pytest
from werkzeug.security import generate_password_hash

from agent.llm import ScriptedLLM, text_reply
from db.database import connect
from security.roles import Actor, PermissionDenied, Role
from tools import case as case_tool, drafting, messages, portal
from web.admin import create_admin_app

ADMIN = Actor(Role.ADMIN, "김행정")


def approved_case(conn, service="STAY_EXTENSION", state="서류수집"):
    r = portal.submit_inquiry(conn, name="Tran Thi Lan", phone="010-1111-2222", language="vi", service_code=service,
                              message="비자 연장, 여권 M12345678", consent=True, nationality="Vietnam")
    conn.execute("UPDATE cases SET state = ?, intake = ? WHERE id = ?",
                 (state, json.dumps({"visa": "D-2", "expiry_date": "2027-01-20"}), r["case_id"]))
    conn.commit()
    return r["case_id"]


def test_only_after_approval_and_admin_only(conn):
    cid = approved_case(conn, state="상담중")
    with pytest.raises(drafting.DraftError):
        drafting.make_draft(conn, ADMIN, cid, "poa")
    conn.execute("UPDATE cases SET state = '수임승인' WHERE id = ?", (cid,))
    with pytest.raises(PermissionDenied):
        drafting.make_draft(conn, Actor(Role.AI, "agent"), cid, "poa")
    with pytest.raises(drafting.DraftError):
        drafting.make_draft(conn, ADMIN, cid, "nonsense")


def test_poa_filled_without_id_numbers(conn, monkeypatch):
    monkeypatch.setenv("GAA_OFFICE_NAME", "테스트 사무소")
    cid = approved_case(conn)
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "poa", today="2026. 12. 12."))
    assert d["body"].startswith("위  임  장") and "성명 | Tran Thi Lan" in d["body"] and "사무소 | 테스트 사무소" in d["body"]
    assert "체류기간 연장허가 신청에 관하여" in d["body"] and "Tôi ủy quyền" in d["body"] and "M12345678" not in d["body"]
    assert "(체류기간 연장허가)" not in d["body"]                     # 업무명과 신청 구분이 같으면 한 번만
    assert d["open_marks"] == 2 and not d["ai_used"]                  # 관할 출입국·외국인관서 (본문, 귀중)
    monkeypatch.setenv("GAA_IMMIGRATION_OFFICE", "서울출입국·외국인청")
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "poa", today="2026. 12. 12."))
    assert d["open_marks"] == 0 and d["body"].endswith("서울출입국·외국인청 귀중")


def test_poa_uses_office_form_file(conn, monkeypatch, tmp_path):
    form = tmp_path / "poa.txt"
    form.write_text("# 설명 줄\n위 임 장 (사무소용)\n성명 | {위임인_성명}\n모르는칸 {없는이름}\n{날짜}\n", encoding="utf-8")
    monkeypatch.setattr(drafting, "POA_FORM", form)
    cid = approved_case(conn)
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "poa", today="2026. 12. 12."))
    assert d["body"] == "위 임 장 (사무소용)\n성명 | Tran Thi Lan\n모르는칸 {없는이름}\n2026. 12. 12."
    form.write_text("# 설명만\n", encoding="utf-8")                       # 비면 기본 틀
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "poa"))
    assert d["body"].startswith("위  임  장") and re.search(r"\n\d{4}\. \d{1,2}\. \d{1,2}\.\n", d["body"])


def test_form_sheet_marks_missing_values(conn):
    cid = approved_case(conn)
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "form"))
    body = d["body"]
    assert "신청 구분: 체류기간 연장허가" in body and "현재 체류자격: D-2" in body and "체류 만료일: 2027-01-20" in body
    assert "체류 목적(학업·취업 등) 계속 여부: [확인 필요]" in body and "출입국관리법 시행규칙 제72조" in body
    assert d["open_marks"] == 2                     # 주소, 빠진 상담 정보
    with pytest.raises(drafting.DraftError):
        drafting.finalize(conn, ADMIN, cid, d["id"])
    expl = approved_case(conn, "EXPLANATION_LETTER")
    with pytest.raises(drafting.DraftError):
        drafting.make_draft(conn, ADMIN, expl, "form")       # 통합신청서를 쓰지 않는 업무


def test_statement_uses_ai_with_masked_facts(conn):
    cid = approved_case(conn)
    messages.send(conn, ADMIN, cid, "연장 사유가 뭔가요?")
    messages.send(conn, Actor(Role.CLIENT, "c", conn.execute("SELECT client_id FROM cases WHERE id=?", (cid,)).fetchone()[0]),
                  cid, "졸업 논문 때문에 한 학기 더 다녀야 해요")
    llm = ScriptedLLM([text_reply("1. 신청 사유\n  졸업 논문 준비로 한 학기 더 재학해야 합니다.\n\n2. 경위\n  [확인 필요: 지도교수 확인서]")])
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "statement", llm, "연장 사유서"))
    sent = llm.calls[0]["messages"][0]["content"]
    assert "졸업 논문" in sent and "연장 사유서" in sent and "M12345678" not in sent
    assert d["ai_used"] and d["body"].startswith("사 유 서") and "졸업 논문 준비로" in d["body"] and d["open_marks"] == 1


def test_statement_rejects_guarantee_and_falls_back(conn):
    cid = approved_case(conn)
    d = drafting.get(conn, ADMIN, cid, drafting.make_draft(
        conn, ADMIN, cid, "statement", ScriptedLLM([text_reply("반드시 허가됩니다. 100% 보장")])))
    assert not d["ai_used"] and "보장·단정 표현" in " ".join(d["warnings"]) and d["open_marks"] == 3
    no_ai = drafting.get(conn, ADMIN, cid, drafting.make_draft(conn, ADMIN, cid, "statement"))
    assert "AI를 쓸 수 없어" in no_ai["warnings"][0]
    with pytest.raises(drafting.DraftError):
        drafting.make_draft(conn, ADMIN, cid, "custom", None, "고용사유서")       # 기타는 AI 필요
    with pytest.raises(drafting.DraftError):
        drafting.make_draft(conn, ADMIN, cid, "custom", ScriptedLLM([]), "")      # 지시 필요


def test_edit_finalize_reopen(conn):
    cid = approved_case(conn)
    did = drafting.make_draft(conn, ADMIN, cid, "form")
    body = drafting.get(conn, ADMIN, cid, did)["body"].replace("[확인 필요: 주소]", "서울시 중구").replace(
        "계속 여부: [확인 필요]", "계속 여부: 예")
    drafting.save(conn, ADMIN, cid, did, body)
    drafting.finalize(conn, ADMIN, cid, did)
    d = drafting.get(conn, ADMIN, cid, did)
    assert d["status"] == "final" and d["version"] == 2 and d["finalized_by"] == "김행정"
    with pytest.raises(drafting.DraftError):
        drafting.save(conn, ADMIN, cid, did, "변경")
    drafting.reopen(conn, ADMIN, cid, did)
    drafting.save(conn, ADMIN, cid, did, body + "\n추가")
    with pytest.raises(drafting.DraftError):
        drafting.save(conn, ADMIN, cid, did, body + "\n허가를 보장합니다")
        drafting.finalize(conn, ADMIN, cid, did)
    acts = [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE action LIKE 'doc.%' ORDER BY id")]
    assert acts[:4] == ["doc.draft", "doc.edit", "doc.finalize", "doc.reopen"]


def test_admin_pages(tmp_path):
    db = str(tmp_path / "d.db")
    conn = connect(db)
    cid = approved_case(conn)
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"),
                           llm_factory=lambda: ScriptedLLM([text_reply("1. 신청 사유\n  학업을 계속하려 합니다.")]),
                           office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    page = app.get(f"/cases/{cid}").get_data(as_text=True)
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert "서류 작성" in page and 'value="form"' in page
    res = app.post(f"/cases/{cid}/drafts", data={"csrf": tok, "kind": "statement"})
    did = int(res.headers["Location"].rsplit("/", 1)[1])
    page = app.get(f"/cases/{cid}/drafts/{did}").get_data(as_text=True)
    assert "학업을 계속하려 합니다." in page and "AI 초안" in page
    app.post(f"/cases/{cid}/drafts/{did}", data={"csrf": tok, "action": "finalize",
                                               "body": "사 유 서\n\n학업을 계속하려 합니다."})
    assert drafting.get(conn, ADMIN, cid, did)["status"] == "final"
    pr = app.get(f"/cases/{cid}/drafts/{did}/print").get_data(as_text=True)
    assert "print.css" in pr and "확정본" in pr and "<script" not in pr.split("</main>")[0]
    assert app.get(f"/cases/{cid}/drafts/999").status_code == 404
