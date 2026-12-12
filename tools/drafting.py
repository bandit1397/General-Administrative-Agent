"""서류 작성: 위임장·통합신청서 기재 사항은 사건 정보로 채우고, 사유서·기타 서류는 AI가 초안을 씁니다.

- 모든 결과는 '초안'입니다. 행정사가 고치고 '[확인 필요]' 표시를 모두 채워야 확정할 수 있습니다.
- 공식 서식(통합신청서 등)을 흉내 내지 않습니다. 기재할 내용을 정리해 주고, 공식 서식에는 행정사가 옮겨 적습니다.
- AI에는 고유식별번호를 가린 정보만 보냅니다. 보장 표현이 들어간 AI 결과는 쓰지 않습니다.
- 여권번호·외국인등록번호 원문은 서류에 넣지 않고, 원본을 확인해 직접 적도록 빈칸으로 둡니다.
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import date
from pathlib import Path

from db.database import from_json, now, to_json
from security import audit_log
from security.masking import mask_text
from security.output_guard import check_output
from security.roles import Actor, Role, require
from tools import case as case_tool, document, prompts, service_catalog
from tools.client import get_client
from tools.fee import get_fee

KINDS = {"poa": "위임장", "form": "통합신청서 기재 사항", "statement": "사유서", "custom": "기타 서류 (AI 작성)"}
MARK = "[확인 필요"
# 사건 상태 중 서류를 만들 수 있는 단계 (수임 결정 이후)
WORKING = {"수임승인", "계약완료", "입금확인", "서류수집", "행정사검토", "접수완료", "심사중", "결과통보", "사후관리"}
APPLICATION = {"STAY_EXTENSION": "체류기간 연장허가", "D2_PARTTIME": "체류자격 외 활동허가",
               "D10_TO_E7": "체류자격 변경허가"}
POA_LINE = {
    "en": "I authorize the above administrative agent to prepare and submit the documents for the above application on my behalf.",
    "vi": "Tôi ủy quyền cho hành chính sư nêu trên soạn thảo và nộp hồ sơ cho đơn đề nghị nêu trên thay cho tôi.",
    "zh": "本人委托上述行政士代为准备并提交上述申请的相关材料。",
}

STATEMENT_SYSTEM = """\
당신은 한국 이민행정사 사무실의 AI 직원입니다. 행정사가 출입국·외국인관서에 낼 서류의 '본문 초안'을 씁니다.
반드시 지킬 것:
- 아래 '사실 자료'에 있는 내용만 씁니다. 자료에 없는 사실·날짜·금액·이름은 지어내지 말고 "[확인 필요: 무엇]"으로 남깁니다.
- 허가를 요구하거나 결과를 단정·보장하는 표현("반드시 허가", "100%", "보장")을 쓰지 않습니다. 정중하게 사정을 설명하고 선처를 부탁하는 정도로 씁니다.
- 공문서에 맞는 정중한 한국어(습니다체)로, 신청인 본인이 쓰는 1인칭으로 씁니다.
- 제목, 신청인 인적 사항, 날짜, 서명란은 쓰지 않습니다(시스템이 붙입니다). 본문만 출력합니다.
- 여권번호·외국인등록번호는 쓰지 않습니다."""

STATEMENT_GUIDE = {
    "statement": "사유서 본문을 '1. 신청 사유', '2. 경위', '3. 향후 계획' 세 부분으로 씁니다.",
    "custom": "행정사의 작성 지시에 맞는 서류 본문을 씁니다.",
}


class DraftError(ValueError):
    pass


def _office() -> dict:
    return {"office": os.environ.get("GAA_OFFICE_NAME", "○○ 이민행정사 사무실"),
            "address": os.environ.get("GAA_OFFICE_ADDRESS", ""), "phone": os.environ.get("GAA_OFFICE_PHONE", ""),
            "reg_no": os.environ.get("GAA_AGENT_REG_NO", "")}


def _facts(conn: sqlite3.Connection, actor: Actor, case_id: int) -> dict:
    row = case_tool.load(conn, case_id)
    card = service_catalog.get_card(row["service_code"])
    client = get_client(conn, actor, row["client_id"])
    phone = conn.execute("SELECT phone FROM clients WHERE id = ?", (row["client_id"],)).fetchone()[0]
    intake = from_json(row["intake"]) or {}
    return {"row": row, "card": card, "client": client, "phone": phone, "intake": intake,
            "inputs": [(i["label"], intake.get(i["field"])) for i in card["required_inputs"]],
            "docs": document.check_documents(conn, actor, case_id)["items"]}


def _value(v) -> str:
    if v is None or v == "":
        return f"{MARK}]"
    if isinstance(v, bool):
        return "예" if v else "아니오"
    return f"{v:,}" if isinstance(v, int) and abs(v) >= 10000 else str(v)


def _blank(v: str, hint: str = "") -> str:
    return v or ("______________" + (f" ({hint})" if hint else ""))


POA_FORM = Path(__file__).resolve().parent.parent / "knowledge" / "forms" / "poa.txt"
POA_DEFAULT = """위  임  장

[위임인]
성명 | {위임인_성명}
국적 | {위임인_국적}
외국인등록번호 | ______________ (원본 확인 후 기재)
연락처 | {위임인_연락처}

[수임인 (대리인)]
성명 | {행정사} (행정사)
행정사 등록번호 | {등록번호}
사무소 | {사무소}
주소 | {사무소_주소}
연락처 | {사무소_연락처}

위임인은 위 사람을 대리인으로 정하고, {관할관서}에 하는 {업무} 신청에 관하여 신청서 작성 및 제출, \
보완 서류 제출, 수수료 납부, 처리 결과 및 관련 서류의 수령에 관한 모든 권한을 위임합니다.
{고객언어_위임문}

{날짜}

위임인  {위임인_성명}  ____________ (서명)

{관할관서} 귀중"""


class _Keep(dict):
    """틀에 모르는 {이름}이 있으면 그대로 둡니다."""
    def __missing__(self, key):
        return "{" + key + "}"


def _poa_form() -> str:
    try:
        lines = POA_FORM.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    except OSError:
        return POA_DEFAULT
    text = "\n".join(l for l in lines if not l.startswith("#")).strip()
    return text or POA_DEFAULT


def dot_date(d: date | None = None) -> str:
    d = d or date.today()
    return f"{d.year}. {d.month}. {d.day}."


def poa(f: dict, agent: str, today: str) -> str:
    """사무실 위임장 틀(knowledge/forms/poa.txt)을 사건 정보로 채웁니다."""
    o, c = _office(), f["client"]
    code = f["row"]["service_code"]
    work = f["card"]["name_ko"]
    if APPLICATION.get(code, work) != work:
        work += f"({APPLICATION[code]})"
    lang_line = POA_LINE.get(c["language"])
    values = _Keep({
        "위임인_성명": c["name"], "위임인_국적": _value(c["nationality"]), "위임인_연락처": _blank(f["phone"]),
        "행정사": agent, "등록번호": _blank(o["reg_no"]), "사무소": o["office"],
        "사무소_주소": _blank(o["address"]), "사무소_연락처": _blank(o["phone"]),
        "업무": work, "고객언어_위임문": f"({lang_line})" if lang_line else "", "날짜": today,
        "관할관서": os.environ.get("GAA_IMMIGRATION_OFFICE", "").strip() or f"{MARK}: 관할 출입국·외국인관서]",
    })
    body = _poa_form().format_map(values)
    return re.sub(r"\n{3,}", "\n\n", body).strip()


def form_sheet(f: dict) -> str:
    c, row = f["client"], f["row"]
    fee = get_fee(row["service_code"])
    lines = [
        "통합신청서 기재 사항 정리 (작성 보조용)",
        "※ 공식 통합신청서 서식에 아래 내용을 옮겨 적으세요. 이 문서 자체는 제출 서류가 아닙니다.", "",
        f"신청 구분: {APPLICATION.get(row['service_code'], f'{MARK}: 신청 구분]')}",
        f"업무: {f['card']['name_ko']} · 요청번호 {row['request_no']}" + (f" · 사건번호 {row['case_no']}" if row['case_no'] else ""), "",
        "[인적 사항]",
        f"  성명(여권상 영문): {c['name']}",
        f"  국적: {_value(c['nationality'])}",
        f"  여권번호: {'등록됨 ' + c['passport_no_masked'] if c.get('passport_no_masked') else '미등록'} → 여권 원본 확인 후 기재",
        f"  외국인등록번호: {'등록됨' if c.get('has_alien_reg_no') else '미등록'} → 외국인등록증 원본 확인 후 기재",
        "  성별·생년월일·여권 발급일·유효기간: 여권 원본 확인 후 기재",
        f"  휴대전화: {_value(f['phone'])}",
        f"  이메일: {c.get('email') or '-'}",
        f"  대한민국 내 주소: {MARK}: 주소]", "",
        "[신청 관련 정보 (상담 기록)]",
    ]
    lines += [f"  {label}: {_value(v)}" for label, v in f["inputs"]]
    lines += ["", "[수수료]", f"  {fee.get('gov_fee_note') or '정부 수수료: ' + MARK + ']'}", "", "[첨부 서류 준비 현황]"]
    status = {"submitted": "제출", "accepted": "확인", "rejected": "반려", "미제출": "미제출"}
    lines += [f"  - {d['doc_type']}: {status.get(d['status'], d['status'])}" for d in f["docs"]]
    return "\n".join(lines)


def _statement_frame(f: dict, title: str, body: str, today: str) -> str:
    c = f["client"]
    return "\n".join([
        " ".join(title) if len(title) <= 4 else title, "",
        f"신청인: {c['name']} (국적: {_value(c['nationality'])})",
        f"신청 업무: {f['card']['name_ko']}", "",
        body.strip(), "",
        today, "", f"신청인  {c['name']}  ____________ (서명)",
    ])


def _statement_fallback() -> str:
    return "\n".join([
        "1. 신청 사유", f"  {MARK}: 신청 사유를 구체적으로 적으세요]", "",
        "2. 경위", f"  {MARK}: 사안이 생긴 경위를 날짜 순서로 적으세요]", "",
        "3. 향후 계획", f"  {MARK}: 앞으로의 체류 계획과 다짐을 적으세요]",
    ])


def _ai_material(conn: sqlite3.Connection, f: dict, instruction: str) -> str:
    case_id = f["row"]["id"]
    convo = conn.execute("SELECT speaker, message FROM consultations WHERE case_id = ? ORDER BY id DESC LIMIT 40",
                         (case_id,)).fetchall()[::-1]
    talk = conn.execute("SELECT sender, COALESCE(body_ko, body) FROM case_messages WHERE case_id = ?"
                        " ORDER BY id DESC LIMIT 40", (case_id,)).fetchall()[::-1]
    lines = [f"업무: {f['card']['name_ko']} ({f['row']['service_code']})",
             f"신청인: {f['client']['name']}, 국적 {f['client']['nationality'] or '미상'}", "상담 정보:"]
    lines += [f"- {label}: {'(없음)' if v in (None, '') else v}" for label, v in f["inputs"]]
    lines += ["상담 기록:"] + [f"- {s}: {m}" for s, m in convo]
    lines += ["행정사와 고객 대화:"] + [f"- {'행정사' if s == 'admin' else '고객'}: {m}" for s, m in talk]
    if instruction:
        lines += ["", f"행정사 작성 지시: {instruction}"]
    return mask_text("\n".join(lines))


def _check(conn: sqlite3.Connection, actor: Actor, case_id: int, kind: str, instruction: str) -> str:
    require(actor, Role.ADMIN)
    if kind not in KINDS:
        raise DraftError("알 수 없는 서류 종류입니다.")
    row = case_tool.load(conn, case_id)
    if row["state"] not in WORKING:
        raise DraftError("서류 작성은 수임 승인 이후에 할 수 있습니다.")
    if kind == "form" and row["service_code"] not in APPLICATION:
        raise DraftError("이 업무는 통합신청서를 쓰지 않습니다.")
    instruction = (instruction or "").strip()[:1000]
    if kind == "custom" and not instruction:
        raise DraftError("어떤 서류를 어떻게 쓸지 작성 지시를 적어 주세요.")
    return instruction


def _system(kind: str) -> str:
    return prompts.get(kind, STATEMENT_SYSTEM + "\n" + STATEMENT_GUIDE[kind])


def statement_prompt(conn: sqlite3.Connection, actor: Actor, case_id: int, kind: str,
                     instruction: str = "") -> tuple[str, str]:
    """사유서·기타 서류의 AI 지시문과 자료(가린 것). 수동 모드에서 외부 AI에 붙여 넣습니다."""
    if kind not in STATEMENT_GUIDE:
        raise DraftError("AI가 쓰는 서류는 사유서와 기타 서류뿐입니다.")
    instruction = _check(conn, actor, case_id, kind, instruction)
    return _system(kind), _ai_material(conn, _facts(conn, actor, case_id), instruction)


def make_draft(conn: sqlite3.Connection, actor: Actor, case_id: int, kind: str, llm=None,
               instruction: str = "", today: str | None = None) -> int:
    """초안을 만들어 저장하고 ID를 돌려줍니다."""
    instruction = _check(conn, actor, case_id, kind, instruction)
    f = _facts(conn, actor, case_id)
    today_given = today is not None
    today = today or date.today().strftime("%Y년 %m월 %d일")
    warnings, ai_used = [], False
    title = KINDS[kind]
    if kind == "poa":
        body = poa(f, actor.actor_id, today if today_given else dot_date())
    elif kind == "form":
        body = form_sheet(f)
    else:
        text = ""
        if llm is not None and getattr(llm, "translates", True):
            try:
                reply = llm.reply(_system(kind),
                                  [{"role": "user", "content": _ai_material(conn, f, instruction)}], [])
                text = (reply.text or "").strip() if reply.stop_reason != "refusal" else ""
            except Exception as e:
                warnings.append(f"AI 호출 실패({type(e).__name__}): 기본 틀로 만들었습니다.")
            if text and check_output(text):
                warnings.append("AI 초안에 보장·단정 표현이 있어 쓰지 않고 기본 틀로 만들었습니다.")
                text = ""
        else:
            warnings.append("AI를 쓸 수 없어 기본 틀로 만들었습니다.")
        if kind == "custom":
            if not text:
                raise DraftError("기타 서류는 AI가 있어야 만들 수 있습니다. " + " ".join(warnings))
            title = instruction.split("\n")[0][:40]
        ai_used = bool(text)
        body = _statement_frame(f, "사유서" if kind == "statement" else title,
                                text or _statement_fallback(), today)
    # 남은 [확인 필요] 개수는 화면에서 그때그때 셉니다(get 의 open_marks).
    ts = now()
    with conn:
        cur = conn.execute(
            "INSERT INTO drafted_docs (case_id, kind, title, body, ai_used, warnings, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_id, kind, title, body, int(ai_used), to_json(warnings), actor.actor_id, ts, ts))
        audit_log.record(conn, actor, "doc.draft", f"case:{case_id}",
                         {"draft_id": cur.lastrowid, "kind": kind, "ai": ai_used})
    return cur.lastrowid


def get(conn: sqlite3.Connection, actor: Actor, case_id: int, draft_id: int) -> dict:
    require(actor, Role.ADMIN)
    r = conn.execute("SELECT * FROM drafted_docs WHERE id = ? AND case_id = ?", (draft_id, case_id)).fetchone()
    if r is None:
        raise LookupError("서류 초안을 찾지 못했습니다.")
    d = dict(r)
    d["warnings"] = from_json(d["warnings"]) or []
    d["open_marks"] = d["body"].count(MARK)
    return d


def listing(conn: sqlite3.Connection, actor: Actor, case_id: int) -> list[dict]:
    require(actor, Role.ADMIN)
    return [dict(r) for r in conn.execute(
        "SELECT id, kind, title, status, version, ai_used, updated_at, finalized_by FROM drafted_docs"
        " WHERE case_id = ? ORDER BY id DESC", (case_id,))]


def save(conn: sqlite3.Connection, actor: Actor, case_id: int, draft_id: int, body: str) -> None:
    d = get(conn, actor, case_id, draft_id)
    if d["status"] == "final":
        raise DraftError("확정된 서류는 고칠 수 없습니다. '다시 초안으로'를 먼저 누르세요.")
    body = (body or "").replace("\r\n", "\n").strip()
    if not body or len(body) > 20000:
        raise DraftError("내용이 비어 있거나 너무 깁니다.")
    if body == d["body"]:
        return
    with conn:
        conn.execute("UPDATE drafted_docs SET body = ?, version = version + 1, updated_at = ? WHERE id = ?",
                     (body, now(), draft_id))
        audit_log.record(conn, actor, "doc.edit", f"case:{case_id}", {"draft_id": draft_id})


def finalize(conn: sqlite3.Connection, actor: Actor, case_id: int, draft_id: int) -> None:
    d = get(conn, actor, case_id, draft_id)
    if d["open_marks"]:
        raise DraftError(f"'{MARK}]' 표시가 {d['open_marks']}곳 남아 있습니다. 모두 채운 뒤 확정하세요.")
    if check_output(d["body"]):
        raise DraftError("허가를 보장·단정하는 표현이 있습니다. 고친 뒤 확정하세요.")
    with conn:
        conn.execute("UPDATE drafted_docs SET status = 'final', finalized_by = ?, finalized_at = ? WHERE id = ?",
                     (actor.actor_id, now(), draft_id))
        audit_log.record(conn, actor, "doc.finalize", f"case:{case_id}", {"draft_id": draft_id, "version": d["version"]})


def reopen(conn: sqlite3.Connection, actor: Actor, case_id: int, draft_id: int) -> None:
    get(conn, actor, case_id, draft_id)
    with conn:
        conn.execute("UPDATE drafted_docs SET status = 'draft', finalized_by = NULL, finalized_at = NULL WHERE id = ?",
                     (draft_id,))
        audit_log.record(conn, actor, "doc.reopen", f"case:{case_id}", {"draft_id": draft_id})
