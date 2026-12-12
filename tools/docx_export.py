"""서류 초안을 Word(.docx) 파일로 만듭니다.

- 추가 프로그램 없이 파이썬 기본 기능(zipfile)으로 만듭니다. .docx 는 XML 파일 몇 개를 묶은 zip 입니다.
- 인쇄 화면과 같은 모양(tools/doc_layout.py): 위임장은 사무실 서식 모양(바탕체·표), 다른 서류는 맑은 고딕.
- 확정 전 초안은 모든 쪽 머리말에 빨간 '초안' 표시가 들어갑니다. Word에서 자유롭게 고칠 수 있습니다.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from tools import doc_layout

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

def _styles(st: dict) -> str:
    f, ko = st["font"], st["font_ko"]
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {W_NS}>
<w:docDefaults>
<w:rPrDefault><w:rPr><w:rFonts w:ascii="{f}" w:hAnsi="{f}" w:eastAsia="{ko}" w:cs="{f}"/>
<w:sz w:val="{st['body']}"/><w:szCs w:val="{st['body']}"/><w:lang w:val="ko-KR" w:eastAsia="ko-KR"/></w:rPr></w:rPrDefault>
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
          color: str | None = None, after: int = 0, before: int = 0, line: int = 0) -> str:
    ppr = ""
    if after or before or line:
        ppr += f'<w:spacing w:before="{before}" w:after="{after}"' + (f' w:line="{line}" w:lineRule="auto"' if line else "") + "/>"
    if align:
        ppr += f'<w:jc w:val="{align}"/>'
    ppr = f"<w:pPr>{ppr}</w:pPr>" if ppr else ""
    return f"<w:p>{ppr}{_run(text, bold, size, color) if text else ''}</w:p>"


def _table(rows: list[tuple[str, str]], st: dict) -> str:
    border = "".join(f'<w:{b} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
                     for b in ("top", "left", "bottom", "right", "insideH", "insideV"))
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="9637" w:type="dxa"/><w:tblBorders>{border}</w:tblBorders>'
           '<w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="100" w:type="dxa"/>'
           '<w:bottom w:w="40" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr>'
           '<w:tblGrid><w:gridCol w:w="2891"/><w:gridCol w:w="6746"/></w:tblGrid>']
    cell_b = "<w:tcBorders>" + "".join(f'<w:{b} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
                                       for b in ("top", "left", "bottom", "right")) + "</w:tcBorders>"
    gray = '<w:shd w:val="clear" w:color="auto" w:fill="E7E6E6"/>'
    # 사무실 서식처럼 첫 줄은 회색 '구분 | 내용' 머리줄
    for i, (label, value) in enumerate([("구분", "내용")] + list(rows)):
        shade = gray if i == 0 else ""
        out.append('<w:tr>'
                   f'<w:tc><w:tcPr><w:tcW w:w="2891" w:type="dxa"/>{cell_b}{shade}</w:tcPr>'
                   f'{_para(label, size=st["table"], line=240)}</w:tc>'
                   f'<w:tc><w:tcPr><w:tcW w:w="6746" w:type="dxa"/>{cell_b}{shade}</w:tcPr>'
                   f'{_para(value, size=st["table"], line=240)}</w:tc>'
                   '</w:tr>')
    out.append("</w:tbl>")
    return "".join(out)


def _body_xml(body: str, kind: str = "") -> str:
    st = doc_layout.style_for(kind)
    out = []
    for b in doc_layout.blocks(body, kind):
        t = b["type"]
        if t == "title":
            out.append(_para(b["text"], bold=True, size=st["title"], align="center", after=280))
        elif t == "heading":
            out.append(_para(b["text"], bold=True, before=120, after=60))
        elif t == "table":
            out.append(_table(b["rows"], st))
        elif t == "blank":
            out.append(_para(""))
        else:
            to = b.get("to")
            out.append(_para(b["text"], bold=b.get("bold", False), size=st["to"] if to else None,
                             align=b.get("align"), before=240 if to else 0))
    return "".join(out)


def _header(draft: bool) -> str:
    inner = _para("초안 (확정 전)", bold=True, align="right", color="C0392B") if draft else _para("")
    return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:hdr {W_NS}>{inner}</w:hdr>'


def _document(body: str, kind: str = "") -> str:
    sect = ('<w:sectPr><w:headerReference w:type="default" r:id="rId2"/>'
            '<w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1247" w:right="1134" w:bottom="1247" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/>'
            '</w:sectPr>')
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<w:document {W_NS}><w:body>{_body_xml(body, kind)}{sect}</w:body></w:document>')


def _core(title: str, author: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{_clean(title)}</dc:title><dc:creator>{_clean(author)}</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{ts}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{ts}</dcterms:modified></cp:coreProperties>')


def build_docx(title: str, body: str, draft: bool = True, author: str = "", kind: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("word/_rels/document.xml.rels", DOC_RELS)
        z.writestr("word/document.xml", _document(body, kind))
        z.writestr("word/styles.xml", _styles(doc_layout.style_for(kind)))
        z.writestr("word/header1.xml", _header(draft))
        z.writestr("docProps/core.xml", _core(title, author))
    return buf.getvalue()


def file_name(request_no: str, title: str, draft: bool) -> str:
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{request_no}_{title}").strip("_")[:80]
    return f"{safe}{'_초안' if draft else ''}.docx"
