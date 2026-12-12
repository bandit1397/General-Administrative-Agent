"""외부 AI 수동 모드: 지시문 파일, 프롬프트 복사(가림), 붙여 넣은 답의 검사·적용."""
import json
import re

from werkzeug.security import generate_password_hash

from db.database import connect
from security.roles import Actor, Role
from tools import manual_ai, messages, portal, prompts
from web.admin import create_admin_app

ADMIN = Actor(Role.ADMIN, "김행정")
DOCS = ["여권", "외국인등록증", "체류지 입증서류", "체류 목적 입증서류 (재학증명서, 재직증명서 등)"]


class DemoLLM:          # 데모용 가짜 AI: 번역·작성을 하지 않음 → 수동 모드 버튼이 보여야 함
    translates = False


def setup(tmp_path, state="서류수집"):
    db = str(tmp_path / "m.db")
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Tran Thi Lan", phone="010-1111-2222", language="vi",
                              service_code="STAY_EXTENSION", message="연장, 여권 M12345678", consent=True)
    conn.execute("UPDATE cases SET state = ?, intake = ? WHERE id = ?",
                 (state, json.dumps({"visa": "D-2"}), r["case_id"]))
    conn.commit()
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"), llm_factory=DemoLLM,
                           office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    page = app.get(f"/cases/{r['case_id']}").get_data(as_text=True)
    return conn, app, r, re.search(r'name="csrf" value="([^"]+)"', page).group(1), page


def prompt_of(page):
    m = re.search(r'id="manual-prompt"[^>]*>([^<]*)</textarea>', page)
    return m and m.group(1)


def test_prompt_files_override_and_fallback(tmp_path):
    (tmp_path / "a.md").write_text("# 설명\n설명만\n---\n새 지시문 {src}\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# 구분선 없음\n", encoding="utf-8")
    assert prompts.get("a", "기본", tmp_path) == "새 지시문 {src}"
    assert prompts.get("b", "기본", tmp_path) == "기본" and prompts.get("none", "기본", tmp_path) == "기본"
    system, user = messages.translate_prompt("여권 M12345678 확인", "ko", "vi")
    assert "from Korean to Vietnamese" in system and "M12345678" not in user       # 실제 파일 + 가림
    assert manual_ai.enabled(None) and manual_ai.enabled(DemoLLM())


def test_translate_out_and_in(tmp_path):
    conn, app, r, tok, page = setup(tmp_path)
    cid = r["case_id"]
    assert "번역 프롬프트" in page and "외부 AI 요약 프롬프트" in page
    page = app.post(f"/cases/{cid}/manual/translate_out",
                    data={"csrf": tok, "text": "여권 M12345678 사본을 올려 주세요."}).get_data(as_text=True)
    p = prompt_of(page)
    assert "to Vietnamese" in p and "사본을 올려 주세요" in p and "M12345678" not in p
    assert 'name="text" value="여권 M12345678 사본을 올려 주세요."' in page                # 원문은 보낼 때 씀
    app.post(f"/cases/{cid}/manual/translate_out",
             data={"csrf": tok, "step": "apply", "text": "여권 사본을 올려 주세요.", "result": "Vui lòng tải bản sao hộ chiếu."})
    m = conn.execute("SELECT * FROM case_messages WHERE case_id = ?", (cid,)).fetchone()
    assert m["body"] == "여권 사본을 올려 주세요." and m["body_client"] == "Vui lòng tải bản sao hộ chiếu." and m["translated"]

    # 고객 메시지(번역 없음)에 번역 붙이기
    client = Actor(Role.CLIENT, "c", r["client_id"])
    mid = messages.send(conn, client, cid, "Tôi đã tải lên rồi")["message_id"]
    page = app.get(f"/cases/{cid}").get_data(as_text=True)
    assert "외부 AI로 번역 붙이기" in page
    p = prompt_of(app.post(f"/cases/{cid}/manual/translate_in",
                           data={"csrf": tok, "message_id": mid}).get_data(as_text=True))
    assert "from Vietnamese to Korean" in p and "Tôi đã tải lên rồi" in p
    app.post(f"/cases/{cid}/manual/translate_in",
             data={"csrf": tok, "step": "apply", "message_id": mid, "result": "```\n올렸습니다\n```"})
    assert conn.execute("SELECT body_ko FROM case_messages WHERE id = ?", (mid,)).fetchone()[0] == "올렸습니다"
    res = app.post(f"/cases/{cid}/manual/translate_in", data={"csrf": tok, "step": "apply", "message_id": mid, "result": "x"})
    assert "이미 번역된 메시지입니다" in res.get_data(as_text=True)                        # 두 번은 안 됨


def test_summary_guide_questions_guarded(tmp_path):
    conn, app, r, tok, _ = setup(tmp_path)
    cid = r["case_id"]
    bad = app.post(f"/cases/{cid}/manual/summary",
                   data={"csrf": tok, "step": "apply", "result": "반드시 허가됩니다."}).get_data(as_text=True)
    assert "보장·단정 표현" in bad and "반드시 허가됩니다." in bad                         # 붙여 넣은 글을 남겨 둠
    assert conn.execute("SELECT COUNT(*) FROM case_briefs").fetchone()[0] == 0
    app.post(f"/cases/{cid}/manual/summary", data={"csrf": tok, "step": "apply", "result": "고객 상황: 연장 희망."})
    row = conn.execute("SELECT body, ai_used FROM case_briefs").fetchone()
    assert row["body"] == "고객 상황: 연장 희망." and row["ai_used"] == 1

    page = app.post(f"/cases/{cid}/manual/guide", data={"csrf": tok}).get_data(as_text=True)
    assert "기본 안내문:" in prompt_of(page) and page.count('type="hidden" name="docs"') == 4
    short = app.post(f"/cases/{cid}/manual/guide", data={"csrf": tok, "step": "apply", "docs": DOCS,
                                                       "result": "여권만 주세요"}).get_data(as_text=True)
    assert "빠진 서류 이름" in short
    app.post(f"/cases/{cid}/manual/guide", data={"csrf": tok, "step": "apply", "docs": DOCS,
                                               "result": "안내드립니다.\n" + "\n".join(DOCS)})
    page = app.get(f"/cases/{cid}").get_data(as_text=True)
    assert 'name="kind" value="guide"' in page and "안내드립니다." in page

    app.post(f"/cases/{cid}/manual/questions", data={"csrf": tok, "step": "apply", "result": "학년을 알려 주세요."})
    assert "학년을 알려 주세요." in app.get(f"/cases/{cid}").get_data(as_text=True)
    acts = [a for (a,) in conn.execute("SELECT action FROM audit_log WHERE action LIKE 'manual.%'")]
    assert acts.count("manual.apply") == 3


def test_statement_draft_from_pasted_text(tmp_path):
    conn, app, r, tok, _ = setup(tmp_path)
    cid = r["case_id"]
    p = prompt_of(app.post(f"/cases/{cid}/manual/draft",
                           data={"csrf": tok, "kind": "statement", "instruction": "논문 때문"}).get_data(as_text=True))
    assert "신청 사유" in p and "논문 때문" in p and "M12345678" not in p
    res = app.post(f"/cases/{cid}/manual/draft", data={"csrf": tok, "step": "apply", "kind": "statement",
                                                     "result": "1. 신청 사유\n  논문 준비로 한 학기 더 재학합니다."})
    assert "/drafts/" in res.headers["Location"]
    d = conn.execute("SELECT body, ai_used FROM drafted_docs").fetchone()
    assert d["body"].startswith("사 유 서") and "논문 준비로" in d["body"] and d["ai_used"] == 1
    poa = app.post(f"/cases/{cid}/manual/draft", data={"csrf": tok, "kind": "poa"})
    assert poa.status_code == 302                                                    # 위임장은 AI 불필요 → 안내 후 돌아감
