"""Word(.docx) 내보내기: 파일 구조, 제목·굵게, 특수문자, 초안 표시, 관리 화면 내려받기."""
import io
import re
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from werkzeug.security import generate_password_hash

from db.database import connect
from tools import docx_export
from web.admin import create_admin_app

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def parts(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    return {n: z.read(n).decode("utf-8") for n in z.namelist()}


def test_docx_structure_and_content():
    body = "사 유 서\n\n■ 신청인\n  성명: A<B & \"C\"\x01\n\n[확인 필요: 주소]"
    p = parts(docx_export.build_docx("사유서", body, draft=True, author="테스트 사무소"))
    assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml",
            "word/header1.xml", "word/_rels/document.xml.rels", "docProps/core.xml"} <= set(p)
    for xml in p.values():
        ET.fromstring(xml.encode("utf-8"))                         # 모든 XML 이 올바름
    doc = ET.fromstring(p["word/document.xml"].encode("utf-8"))
    paras = doc.findall(f".//{W}p")
    texts = ["".join(t.text or "" for t in q.iter(f"{W}t")) for q in paras]
    assert texts[0] == "사 유 서" and paras[0].find(f".//{W}jc").get(f"{W}val") == "center"
    assert paras[0].find(f".//{W}b") is not None and paras[2].find(f".//{W}b") is not None    # 제목, ■ 줄 굵게
    assert texts[3] == '  성명: A<B & "C"' and texts[5] == "[확인 필요: 주소]"                  # 공백 유지, 제어문자 제거
    assert "초안" in p["word/header1.xml"] and "테스트 사무소" in p["docProps/core.xml"]
    final = parts(docx_export.build_docx("사유서", body, draft=False))
    assert "초안" not in final["word/header1.xml"]
    assert docx_export.file_name("GAA-2026-0001", "기타: 고용/사유서", True) == "GAA-2026-0001_기타_고용_사유서_초안.docx"


def test_download_from_admin(tmp_path):
    import json
    from security.roles import Actor, Role
    from tools import drafting, portal
    db = str(tmp_path / "d.db")
    conn = connect(db)
    r = portal.submit_inquiry(conn, name="Lan", phone="010-1111-2222", language="vi", service_code="STAY_EXTENSION",
                              message="연장", consent=True)
    conn.execute("UPDATE cases SET state = '서류수집', intake = ? WHERE id = ?", (json.dumps({"visa": "D-2"}), r["case_id"]))
    conn.commit()
    did = drafting.make_draft(conn, Actor(Role.ADMIN, "김행정"), r["case_id"], "poa")
    app = create_admin_app(db_path=db, password_hash=generate_password_hash("pw"), office_name="테스트 사무소").test_client()
    tok = re.search(r'name="csrf" value="([^"]+)"', app.get("/login").get_data(as_text=True)).group(1)
    app.post("/login", data={"password": "pw", "csrf": tok})
    assert "Word(.docx) 내려받기" in app.get(f"/cases/{r['case_id']}/drafts/{did}").get_data(as_text=True)
    res = app.get(f"/cases/{r['case_id']}/drafts/{did}/docx")
    assert res.status_code == 200 and res.mimetype.endswith("wordprocessingml.document")
    assert unquote(res.headers["Content-Disposition"]).endswith("위임장_초안.docx")
    doc = parts(res.data)
    assert "위  임  장" in doc["word/document.xml"] and "<w:tbl>" in doc["word/document.xml"]
    assert 'w:eastAsia="바탕"' in doc["word/styles.xml"]                                     # 사무실 서식 글꼴
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'doc.export'").fetchone()[0] == 1
    assert app.get(f"/cases/{r['case_id']}/drafts/999/docx").status_code == 404
    page = app.get(f"/cases/{r['case_id']}/drafts/{did}/print").get_data(as_text=True)
    assert '<table class="form">' in page and "<th>성명</th><td>Lan</td>" in page and 'class="center to"' in page


def test_poa_layout_blocks():
    from tools import doc_layout
    body = "위  임  장\n\n[위임인]\n성명 | Lan\n국적 | Vietnam\n\n위임인은 위임합니다.\n\n2026. 12. 12.\n\n위임인  Lan  ____ (서명)\n\n서울출입국·외국인청 귀중"
    b = [x for x in doc_layout.blocks(body, "poa") if x["type"] != "blank"]
    assert [x["type"] for x in b] == ["title", "heading", "table", "para", "para", "para", "para"]
    assert b[2]["rows"] == [("성명", "Lan"), ("국적", "Vietnam")]
    assert [x.get("align") for x in b[3:]] == ["both", "center", "right", "center"] and b[-1]["bold"]
    other = doc_layout.blocks("사유서\n성명 | 그대로 글", "statement")
    assert other[1] == {"type": "para", "text": "성명 | 그대로 글", "bold": False}         # 다른 서류는 표로 바꾸지 않음
