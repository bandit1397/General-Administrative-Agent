"""서류 초안을 Word(.docx) 파일로 만듭니다.

- 추가 프로그램 없이 파이썬 기본 기능(zipfile)으로 만듭니다. .docx 는 XML 파일 몇 개를 묶은 zip 입니다.
- 인쇄 화면과 같은 모양: A4, 맑은 고딕 11.5pt, 첫 줄은 제목(가운데·18pt·굵게), '■'로 시작하는 줄은 굵게.
- 확정 전 초안은 모든 쪽 머리말에 빨간 '초안' 표시가 들어갑니다. Word에서 자유롭게 고칠 수 있습니다.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from xml.sax.saxutils import escape

FONT = "Malgun Gothic"
BODY_SIZE = 23          # 반 포인트 단위: 11.5pt
TITLE_SIZE = 36         # 18pt
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""

DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
</Relationships>"""

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {W_NS}>
<w:docDefaults>
<w:rPrDefault><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" w:eastAsia="{FONT}" w:cs="{FONT}"/>
<w:sz w:val="{BODY_SIZE}"/><w:szCs w:val="{BODY_SIZE}"/><w:lang w:val="ko-KR" w:eastAsia="ko-KR"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="0" w:line="312" w:lineRule="auto"/></w:pPr></w:pPrDefault>
</w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
</w:styles>"""


def _clean(text: str) -> str:
    return escape(_BAD_XML.sub("", text))


def _run(text: str, bold: bool = False, size: int | None = None, color: str | None = None) -> str:
    props = ""
    if bold:
        props += "<w:b/><w:bCs/>"
    if color:
        props += f'<w:color w:val="{color}"/>'
    if size:
        props += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{_clean(text)}</w:t></w:r>'


def _para(text: str, *, bold: bool = False, size: int | None = None, align: str | None = None,
          color: str | None = None, after: int = 0) -> str:
    ppr = ""
    if align:
        ppr += f'<w:jc w:val="{align}"/>'
    if after:
        ppr += f'<w:spacing w:after="{after}"/>'
    ppr = f"<w:pPr>{ppr}</w:pPr>" if ppr else ""
    return f"<w:p>{ppr}{_run(text, bold, size, color) if text else ''}</w:p>"


def _body_xml(body: str) -> str:
    lines = body.replace("\r\n", "\n").split("\n")
    out = []
    for i, line in enumerate(lines):
        if i == 0 and line.strip():
            out.append(_para(line.strip(), bold=True, size=TITLE_SIZE, align="center", after=240))
        else:
            out.append(_para(line, bold=line.lstrip().startswith("■")))
    return "".join(out)


def _header(draft: bool) -> str:
    inner = _para("초안 (확정 전)", bold=True, align="right", color="C0392B") if draft else _para("")
    return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:hdr {W_NS}>{inner}</w:hdr>'


def _document(body: str) -> str:
    sect = ('<w:sectPr><w:headerReference w:type="default" r:id="rId2"/>'
            '<w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1247" w:right="1134" w:bottom="1247" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/>'
            '</w:sectPr>')
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<w:document {W_NS}><w:body>{_body_xml(body)}{sect}</w:body></w:document>')


def _core(title: str, author: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{_clean(title)}</dc:title><dc:creator>{_clean(author)}</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{ts}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{ts}</dcterms:modified></cp:coreProperties>')


def build_docx(title: str, body: str, draft: bool = True, author: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("word/_rels/document.xml.rels", DOC_RELS)
        z.writestr("word/document.xml", _document(body))
        z.writestr("word/styles.xml", STYLES)
        z.writestr("word/header1.xml", _header(draft))
        z.writestr("docProps/core.xml", _core(title, author))
    return buf.getvalue()


def file_name(request_no: str, title: str, draft: bool) -> str:
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{request_no}_{title}").strip("_")[:80]
    return f"{safe}{'_초안' if draft else ''}.docx"
