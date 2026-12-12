"""AI 사건 요약과 절차·서류 안내문 (개편 2단계).

- 요약: 상담 정보·요건 사전 검토·상담 기록·대화창을 읽고 수임 판단에 쓸 요약을 씁니다. 행정사 참고용이며
  허가 가능성을 단정하지 않습니다. AI가 없거나 결과가 안전 검사에 걸리면 정해진 형식의 기본 요약을 만듭니다.
- 안내문: 업무 카드의 진행 순서·필요 서류·정부 수수료로 고객에게 보낼 한국어 안내문을 만듭니다.
  AI는 문장을 다듬고 서류마다 짧은 설명만 붙입니다. 서류 이름이 하나라도 빠지면 기본 안내문을 씁니다.
  안내문은 행정사가 고친 뒤 대화창으로 보냅니다(자동 발송 없음).
- AI에 보내는 글은 고유식별번호를 가립니다. 결과는 보장 표현 검사(check_output)를 거칩니다.
"""
from __future__ import annotations

import sqlite3

from db.database import from_json, now
from security import audit_log
from security.masking import mask_text
from security.output_guard import check_output
from security.roles import Actor, Role, require
from tools import case as case_tool, prompts, service_catalog
from tools.visa_check import check_eligibility

MAX_SUMMARY = 3000

SUMMARY_SYSTEM = """\
당신은 이민행정사 사무실의 AI 직원입니다. 행정사가 수임 여부를 판단할 때 읽을 사건 요약을 씁니다.
- 아래 자료에 있는 사실만 씁니다. 추측하지 말고, 자료끼리 다르면 다르다고 적습니다.
- 다음 제목으로 짧게 씁니다: '고객 상황', '확인된 사실', '아직 확인 안 된 것', '행정사 확인이 필요한 점'.
- 대화창에서 고객이 새로 답한 내용을 반영합니다. 상담 정보 값과 다르면 그 점을 '행정사 확인이 필요한 점'에 적습니다.
- 허가 가능성을 단정하거나 결과를 보장하지 않습니다. 요건 판단은 행정사가 합니다.
- 여권번호·외국인등록번호는 쓰지 않습니다. 요약 본문만 출력합니다."""

GUIDE_SYSTEM = """\
당신은 이민행정사 사무실의 AI 직원입니다. 행정사가 고객에게 보낼 절차·서류 안내문 초안을 다듬습니다.
- 아래 기본 안내문의 내용(진행 순서, 서류 목록, 수수료 안내)을 빠짐없이 유지하고, 새로운 절차나 서류를 더하지 않습니다.
- 서류 이름은 한 글자도 바꾸지 않습니다. 서류마다 어떤 서류인지 한 줄 설명을 붙여도 됩니다(발급처를 모르면 쓰지 않음).
- 고객에게 보내는 정중하고 쉬운 한국어로 씁니다. 보낼 때 고객 언어로 번역됩니다.
- 허가를 약속하거나 처리 기간을 단정하지 않습니다. 안내문 본문만 출력합니다."""

STEPS = [
    ("계약·수임료 입금", "계약서에 서명하시고 수임료를 입금해 주시면 업무를 시작합니다."),
    ("서류 준비", "아래 서류를 고객 창구에서 올려 주세요. 원본이 필요한 서류는 따로 안내드립니다."),
    ("행정사 검토", "올려 주신 서류를 행정사가 확인하고, 부족하거나 고칠 부분이 있으면 이 대화창으로 말씀드립니다."),
    ("출입국 접수", "서류가 갖춰지면 행정사가 출입국·외국인관서에 신청합니다."),
    ("심사·결과 안내", "심사는 출입국·외국인관서가 하며, 결과가 나오면 바로 알려 드립니다."),
]


def _ai_ok(llm) -> bool:
    return llm is not None and getattr(llm, "translates", True)


def _ask(llm, system: str, material: str) -> str:
    try:
        reply = llm.reply(system, [{"role": "user", "content": material}], [])
    except Exception:
        return ""
    if reply.stop_reason == "refusal":
        return ""
    return (reply.text or "").strip()


# ── 사건 요약 ─────────────────────────────────────────────────────────
def _material(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, dict, list]:
    card = service_catalog.get_card(row["service_code"])
    intake = from_json(row["intake"]) or {}
    elig = check_eligibility(row["service_code"], intake)
    inputs = [(i["label"], intake.get(i["field"])) for i in card["required_inputs"]]
    convo = conn.execute("SELECT speaker, message FROM consultations WHERE case_id = ? ORDER BY id DESC LIMIT 40",
                         (row["id"],)).fetchall()[::-1]
    talk = conn.execute("SELECT sender, kind, COALESCE(body_ko, body) FROM case_messages WHERE case_id = ?"
                        " ORDER BY id DESC LIMIT 60", (row["id"],)).fetchall()[::-1]
    lines = [f"업무: {card['name_ko']} ({row['service_code']}), 현재 단계: {row['state']}", "상담 정보:"]
    lines += [f"- {label}: {'(없음)' if v in (None, '') else v}" for label, v in inputs]
    lines += [f"요건 사전 검토(자동): {elig['overall']}"]
    lines += [f"- {c.get('label')}: {c.get('result')}" for c in elig.get("checks", [])]
    if elig.get("escalations"):
        lines.append("주의 이력: " + ", ".join(elig["escalations"]))
    lines += ["상담 기록:"] + [f"- {s}: {m}" for s, m in convo]
    lines += ["행정사와 고객 대화창:"] + [f"- {'행정사' if s == 'admin' else '고객'}{'(서류 제출)' if k == 'upload' else ''}: {m}"
                                    for s, k, m in talk]
    return "\n".join(lines), elig, inputs


def fallback_summary(row: sqlite3.Row, elig: dict, inputs: list, n_client_msgs: int) -> str:
    card = service_catalog.get_card(row["service_code"])
    have = [f"{label} {v}" for label, v in inputs if v not in (None, "")]
    missing = [label for label, v in inputs if v in (None, "")]
    review = [c.get("label") for c in elig.get("checks", []) if c.get("result") != "충족"]
    parts = [
        f"고객 상황: {card['name_ko']} 상담, 현재 단계 {row['state']}.",
        "확인된 사실: " + (", ".join(have) if have else "아직 입력된 상담 정보가 없습니다."),
        "아직 확인 안 된 것: " + (", ".join(missing) if missing else "필수 상담 정보는 모두 있습니다."),
        f"행정사 확인이 필요한 점: 자동 요건 검토 '{elig['overall']}'"
        + (f" (확인 필요 항목: {', '.join(review)})" if review else "")
        + (f", 주의 이력: {', '.join(elig['escalations'])}" if elig.get("escalations") else "")
        + (f". 대화창의 고객 메시지 {n_client_msgs}건은 직접 읽어 보세요." if n_client_msgs else "."),
    ]
    return "\n".join(parts)


def summarize(conn: sqlite3.Connection, actor: Actor, case_id: int, llm=None) -> dict:
    """사건 요약을 만들어 저장합니다. {'id', 'text', 'by': 'AI'|'기본'}"""
    require(actor, Role.ADMIN)
    row = case_tool.load(conn, case_id)
    material, elig, inputs = _material(conn, row)
    text = _ask(llm, prompts.get("summary", SUMMARY_SYSTEM), mask_text(material))[:MAX_SUMMARY] if _ai_ok(llm) else ""
    ai_used = bool(text) and not check_output(text)
    if not ai_used:
        n = conn.execute("SELECT COUNT(*) FROM case_messages WHERE case_id = ? AND sender = 'client'",
                         (case_id,)).fetchone()[0]
        text = fallback_summary(row, elig, inputs, n)
    with conn:
        cur = conn.execute("INSERT INTO case_briefs (case_id, body, ai_used, created_by, created_at)"
                           " VALUES (?, ?, ?, ?, ?)", (case_id, text, int(ai_used), actor.actor_id, now()))
        audit_log.record(conn, actor, "brief.summary", f"case:{case_id}", {"brief_id": cur.lastrowid, "ai": ai_used})
    return {"id": cur.lastrowid, "text": text, "by": "AI" if ai_used else "기본"}


def summary_prompt(conn: sqlite3.Connection, actor: Actor, case_id: int) -> tuple[str, str]:
    require(actor, Role.ADMIN)
    material, _, _ = _material(conn, case_tool.load(conn, case_id))
    return prompts.get("summary", SUMMARY_SYSTEM), mask_text(material)


def latest_summary(conn: sqlite3.Connection, case_id: int) -> dict | None:
    r = conn.execute("SELECT id, body, ai_used, created_by, created_at FROM case_briefs WHERE case_id = ?"
                     " ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
    if r is None:
        return None
    newer = conn.execute("SELECT COUNT(*) FROM case_messages WHERE case_id = ? AND created_at > ?",
                         (case_id, r["created_at"])).fetchone()[0]
    return {"id": r["id"], "text": r["body"], "by": "AI" if r["ai_used"] else "기본", "author": r["created_by"],
            "at": r["created_at"][:16].replace("T", " "), "newer_messages": newer}


# ── 절차·서류 안내문 ───────────────────────────────────────────────────
def base_guide(card: dict, done_steps: int = 0) -> str:
    docs = card.get("documents", [])
    lines = [f"{card['name_ko']} 진행 순서와 필요 서류를 안내드립니다.", "", "■ 진행 순서"]
    for n, (title, desc) in enumerate(STEPS, 1):
        mark = " (완료)" if n <= done_steps else ""
        lines.append(f"{n}. {title}{mark}: {desc}")
    lines += ["", "■ 필요 서류"] + [f"- {d}" for d in docs]
    lines += ["", "■ 비용",
              "행정사 수임료와 별도로 정부 수수료가 있습니다: " + card["fee"]["gov_fee_note"],
              "", "서류를 준비하시다가 궁금한 점은 이 대화창으로 언제든 물어 주세요.",
              "심사 결과는 출입국·외국인관서가 결정하며, 사무소가 결과를 보장해 드릴 수는 없습니다."]
    return "\n".join(lines)


def _done_steps(state: str) -> int:
    if state in ("입금확인", "서류수집"):
        return 1
    if state == "행정사검토":
        return 2
    if state in ("접수완료", "심사중"):
        return 4
    return 0


def procedure_guide(conn: sqlite3.Connection, actor: Actor, case_id: int, llm=None) -> dict:
    """고객에게 보낼 절차·서류 안내문 초안. {'text', 'docs', 'by'}"""
    require(actor, Role.ADMIN)
    system, user, docs = guide_prompt(conn, actor, case_id)
    text, by = user.split("\n", 1)[1], "기본"
    if _ai_ok(llm):
        out = _ask(llm, system, user)
        if not guide_problems(out, docs):
            text, by = out, "AI"
    audit_log.record(conn, actor, "brief.guide", f"case:{case_id}", {"ai": by == "AI"})
    conn.commit()
    return {"text": text, "docs": docs, "by": by}


def guide_prompt(conn: sqlite3.Connection, actor: Actor, case_id: int) -> tuple[str, str, list[str]]:
    require(actor, Role.ADMIN)
    row = case_tool.load(conn, case_id)
    card = service_catalog.get_card(row["service_code"])
    base = base_guide(card, _done_steps(row["state"]))
    return prompts.get("guide", GUIDE_SYSTEM), "기본 안내문:\n" + base, list(card.get("documents", []))


def guide_problems(text: str, docs: list[str]) -> list[str]:
    """AI 안내문을 쓸 수 없는 이유. 비어 있으면 써도 됩니다."""
    text = (text or "").strip()
    if not text:
        return ["내용이 없습니다."]
    out = []
    if len(text) > 2000:
        out.append("2000자를 넘습니다.")
    found = check_output(text)
    if found:
        out.append("보장·단정 표현: " + ", ".join(found))
    missing = [d for d in docs if d not in text]
    if missing:
        out.append("빠진 서류 이름: " + ", ".join(missing))
    return out
