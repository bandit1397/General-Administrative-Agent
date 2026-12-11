"""행정사 ⇄ 고객 대화창 (사건별).

- 행정사는 한국어로, 고객은 자기 언어로 씁니다. 보낼 때 AI가 상대 언어로 번역해 원문과 함께 저장합니다.
  AI를 쓸 수 없으면 원문만 전달하고 '번역 없음'으로 남깁니다.
- 번역·질문 제안에 보내는 글은 고유식별번호를 가린 뒤 보냅니다. AI는 고객에게 직접 보내지 않습니다.
- 고객은 자기 사건 대화만, 행정사는 모든 사건 대화를 봅니다. 취소·수임거절 사건은 읽기만 됩니다.
"""
from __future__ import annotations

import sqlite3
from typing import Callable

from db.database import from_json, now
from security import audit_log
from security.masking import mask_text
from security.output_guard import check_output
from security.roles import Actor, Role, require
from tools import case as case_tool, service_catalog

MAX_LEN = 2000
CLOSED = {"취소", "수임거절"}
LANG_NAMES = {"ko": "Korean", "en": "English", "vi": "Vietnamese", "zh": "Simplified Chinese"}

Translator = Callable[[str, str, str], "str | None"]      # (text, from_lang, to_lang) -> 번역문 또는 None

TRANSLATE_SYSTEM = """\
You translate messages between a Korean immigration administrative office and its foreign clients.
Translate the user's message from {src} to {dst}. Output only the translation, nothing else.
Keep names, numbers, dates, visa codes and document names exact. Do not add, remove, soften or explain anything.
Masked values such as M12****** stay as they are."""

SUGGEST_SYSTEM = """\
당신은 이민행정사 사무실의 AI 직원입니다. 행정사가 고객에게 보낼 확인 질문 초안을 씁니다.
- 아래 '아직 없는 정보'와 지금까지의 대화를 보고, 수임 여부 판단에 꼭 필요한 것만 최대 5개 묻습니다.
- 한국어로, 고객에게 보내는 정중하고 짧은 메시지 하나로 씁니다. 번호 목록을 써도 됩니다.
- 이미 대화에서 답한 내용은 다시 묻지 않습니다. 허가를 약속하거나 결과를 단정하지 않습니다.
- 메시지 본문만 출력합니다."""

NOTIFY = {
    "ko": "[{office}] 상담 관련 새 메시지가 있습니다. 고객 창구에 접속 코드로 로그인해 확인해 주세요.",
    "en": "[{office}] You have a new message about your case. Please log in to the client portal with your access code.",
    "vi": "[{office}] Bạn có tin nhắn mới về hồ sơ của mình. Vui lòng đăng nhập cổng khách hàng bằng mã truy cập.",
    "zh": "[{office}] 您的案件有新消息。请使用访问码登录客户窗口查看。",
}


def make_translator(llm) -> Translator | None:
    """LLM 으로 번역기를 만듭니다. 번역할 수 없는 LLM(데모용 가짜 등)이면 None."""
    if llm is None or not getattr(llm, "translates", True):
        return None

    def translate(text: str, src: str, dst: str) -> str | None:
        system = TRANSLATE_SYSTEM.format(src=LANG_NAMES.get(src, src), dst=LANG_NAMES.get(dst, dst))
        reply = llm.reply(system, [{"role": "user", "content": mask_text(text)}], [])
        out = (reply.text or "").strip()
        return out if out and reply.stop_reason != "refusal" else None
    return translate


def _case_and_lang(conn: sqlite3.Connection, actor: Actor, case_id: int) -> tuple[sqlite3.Row, str]:
    require(actor, Role.CLIENT, Role.ADMIN)
    row = case_tool.load(conn, case_id)
    case_tool.assert_access(actor, row)
    lang = conn.execute("SELECT language FROM clients WHERE id = ?", (row["client_id"],)).fetchone()[0] or "ko"
    return row, lang


def send(conn: sqlite3.Connection, actor: Actor, case_id: int, text: str,
         translate: Translator | None = None) -> dict:
    """메시지를 보냅니다. 고객(자기 사건) 또는 행정사."""
    row, client_lang = _case_and_lang(conn, actor, case_id)
    text = (text or "").strip()
    if not text:
        raise ValueError("메시지 내용이 없습니다.")
    if len(text) > MAX_LEN:
        raise ValueError(f"메시지는 {MAX_LEN}자까지 보낼 수 있습니다.")
    if row["state"] in CLOSED:
        raise ValueError("종료된 사건이라 메시지를 보낼 수 없습니다.")
    sender = "admin" if actor.role is Role.ADMIN else "client"
    lang = "ko" if sender == "admin" else client_lang
    target = client_lang if sender == "admin" else "ko"
    body_ko = text if lang == "ko" else None
    body_client = text if lang == client_lang else None
    translated = 0
    if lang != target and translate is not None:
        try:
            out = translate(text, lang, target)
        except Exception:          # 번역이 실패해도 원문은 전달합니다.
            out = None
        if out:
            translated = 1
            if sender == "admin":
                body_client = out
            else:
                body_ko = out
    with conn:
        cur = conn.execute(
            "INSERT INTO case_messages (case_id, sender, author, lang, body, body_ko, body_client, translated, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_id, sender, actor.actor_id, lang, text, body_ko, body_client, translated, now()))
        audit_log.record(conn, actor, "message.send", f"case:{case_id}",
                         {"message_id": cur.lastrowid, "lang": lang, "translated": bool(translated), "chars": len(text)})
    return {"message_id": cur.lastrowid, "translated": bool(translated), "needs_translation": lang != target}


def thread(conn: sqlite3.Connection, actor: Actor, case_id: int, mark_read: bool = True, limit: int = 200) -> list[dict]:
    """사건 대화. 보는 쪽 기준으로 정리하고, 상대가 보낸 메시지를 읽음으로 표시합니다."""
    row, client_lang = _case_and_lang(conn, actor, case_id)
    me = "admin" if actor.role is Role.ADMIN else "client"
    rows = conn.execute("SELECT * FROM (SELECT * FROM case_messages WHERE case_id = ? ORDER BY id DESC LIMIT ?)"
                        " ORDER BY id", (case_id, limit)).fetchall()
    if mark_read:
        with conn:
            conn.execute("UPDATE case_messages SET read_at = ? WHERE case_id = ? AND sender != ? AND read_at IS NULL",
                         (now(), case_id, me))
    out = []
    for m in rows:
        mine = m["sender"] == me
        shown = m["body_ko"] if me == "admin" else m["body_client"]
        out.append({
            "id": m["id"], "mine": mine, "sender": m["sender"], "author": m["author"], "lang": m["lang"],
            "text": shown or m["body"],
            "original": m["body"] if shown and shown != m["body"] else None,          # 번역된 경우 원문
            "other_side": (m["body_client"] if me == "admin" else m["body_ko"]) if mine else None,
            "untranslated": shown is None,
            # 내가 보낸 글이 상대 언어로 번역되지 못하고 원문으로 전달됨
            "sent_untranslated": mine and m["lang"] != (client_lang if me == "admin" else "ko")
                                 and (m["body_client"] if me == "admin" else m["body_ko"]) is None,
            "read": m["read_at"] is not None, "at": m["created_at"][:16].replace("T", " "),
        })
    return out


def unread_for_admin(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT u.case_id, u.n, c.request_no, cl.name AS client_name, x.created_at AS last_at,"
        " x.body_ko AS last_ko, x.body AS last_body"
        " FROM (SELECT case_id, COUNT(*) AS n, MAX(id) AS last_id FROM case_messages"
        "       WHERE sender = 'client' AND read_at IS NULL GROUP BY case_id) u"
        " JOIN case_messages x ON x.id = u.last_id JOIN cases c ON c.id = u.case_id"
        " JOIN clients cl ON cl.id = c.client_id ORDER BY x.id").fetchall()
    return [dict(r) for r in rows]


def unread_for_client(conn: sqlite3.Connection, client_id: int) -> dict[int, int]:
    rows = conn.execute(
        "SELECT m.case_id, COUNT(*) FROM case_messages m JOIN cases c ON c.id = m.case_id"
        " WHERE c.client_id = ? AND m.sender = 'admin' AND m.read_at IS NULL GROUP BY m.case_id", (client_id,))
    return {r[0]: r[1] for r in rows}


def missing_inputs(row: sqlite3.Row) -> list[dict]:
    card = service_catalog.get_card(row["service_code"])
    intake = from_json(row["intake"]) or {}
    return [i for i in card["required_inputs"] if intake.get(i["field"]) in (None, "")]


def default_questions(row: sqlite3.Row) -> str:
    missing = missing_inputs(row)
    if not missing:
        return "상담 내용을 정확히 확인하려고 합니다. 원하시는 업무와 현재 상황을 조금 더 자세히 알려 주시겠어요?"
    lines = "\n".join(f"{n}. {i['label']}" for n, i in enumerate(missing, 1))
    return f"정확한 검토를 위해 다음 내용을 알려 주세요.\n{lines}"


def suggest_questions(conn: sqlite3.Connection, actor: Actor, case_id: int, llm=None) -> dict:
    """확인 질문 초안. AI가 있으면 대화를 보고 쓰고, 없거나 실패하면 빠진 항목으로 기본 질문을 만듭니다."""
    require(actor, Role.ADMIN)
    row = case_tool.load(conn, case_id)
    fallback = default_questions(row)
    if llm is None or not getattr(llm, "translates", True):
        return {"text": fallback, "by": "기본"}
    card = service_catalog.get_card(row["service_code"])
    convo = conn.execute("SELECT speaker, message FROM consultations WHERE case_id = ? ORDER BY id DESC LIMIT 30",
                         (case_id,)).fetchall()
    msgs = conn.execute("SELECT sender, COALESCE(body_ko, body) FROM case_messages WHERE case_id = ?"
                        " ORDER BY id DESC LIMIT 30", (case_id,)).fetchall()
    lines = [f"업무: {card['name_ko']} ({row['service_code']}), 단계: {row['state']}",
             "아직 없는 정보: " + (", ".join(i["label"] for i in missing_inputs(row)) or "없음"),
             "필요 서류: " + ", ".join(card.get("documents", [])),
             "상담 기록:"] + [f"- {s}: {m}" for s, m in reversed(convo)] + \
            ["대화창:"] + [f"- {'행정사' if s == 'admin' else '고객'}: {m}" for s, m in reversed(msgs)]
    try:
        reply = llm.reply(SUGGEST_SYSTEM, [{"role": "user", "content": mask_text("\n".join(lines))}], [])
        text = (reply.text or "").strip()
    except Exception:
        text = ""
    if not text or check_output(text):
        return {"text": fallback, "by": "기본"}
    audit_log.record(conn, Actor(Role.AI, "agent"), "message.suggest", f"case:{case_id}", {"chars": len(text)})
    conn.commit()
    return {"text": text, "by": "AI"}


def notify_text(lang: str, office: str) -> str:
    return NOTIFY.get(lang, NOTIFY["en"]).format(office=office)
