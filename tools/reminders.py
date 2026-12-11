"""만료일 알림.

1. make_drafts: 90/60/30일 안으로 들어온 기한마다 고객 언어로 안내문 초안을 만듭니다(같은 구간은 한 번만).
2. 행정사가 내용을 고친 뒤 승인(approve) 또는 건너뛰기(skip)합니다. 승인 전에는 고객에게 보이지 않습니다.
3. 승인한 안내문은 고객 포털에 보이고, 행정사가 카카오톡·문자 등으로 보낸 뒤 '보냄'으로 기록(mark_sent)합니다.
   (메시지 자동 발송은 아직 연결하지 않았습니다.)
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date

from db.database import now
from security import audit_log
from security.roles import Actor, Role, require
from tools import schedule

STATUS_LABEL = {"draft": "초안", "approved": "승인됨", "sent": "보냄", "skipped": "건너뜀"}

TEMPLATES = {
    "ko": ("{name}님, 안녕하세요. {office}입니다.\n"
           "'{kind}' 기한이 {due}로 {days}일 남았습니다.\n"
           "연장·변경 등 필요한 신청은 기한 전에 하셔야 하며, 준비 서류가 많을 수 있으니 미리 상담해 주세요.\n"
           "{contact}"),
    "en": ("Hello {name}, this is {office}.\n"
           "Your deadline '{kind}' is on {due} ({days} days left).\n"
           "Any extension or change application must be filed before the deadline. "
           "Preparing documents can take time, so please contact us early.\n"
           "{contact}"),
    "vi": ("Xin chào {name}, đây là {office}.\n"
           "Thời hạn '{kind}' của bạn là ngày {due} (còn {days} ngày).\n"
           "Các thủ tục gia hạn hoặc thay đổi phải nộp trước thời hạn. "
           "Việc chuẩn bị giấy tờ có thể mất thời gian, vui lòng liên hệ sớm với chúng tôi.\n"
           "{contact}"),
    "zh": ("{name}您好，这里是{office}。\n"
           "您的“{kind}”期限为{due}（还剩{days}天）。\n"
           "延期或变更等申请须在期限前提交。准备材料可能需要时间，请尽早与我们咨询。\n"
           "{contact}"),
}
CONTACT = {"ko": "문의: {phone}", "en": "Contact: {phone}", "vi": "Liên hệ: {phone}", "zh": "咨询电话：{phone}"}


def render(lang: str, *, name: str, kind: str, due: str, days: int, office: str, phone: str | None) -> str:
    lang = lang if lang in TEMPLATES else "en"
    contact = CONTACT[lang].format(phone=phone) if phone else ""
    return TEMPLATES[lang].format(name=name, kind=kind, due=due, days=days, office=office, contact=contact).strip()


def make_drafts(conn: sqlite3.Connection, actor: Actor, today: date | None = None,
                office: str | None = None, phone: str | None = None) -> int:
    """새로 알림 구간에 들어온 기한의 초안을 만듭니다. 여러 번 불러도 같은 구간은 한 번만 만듭니다."""
    require(actor, Role.ADMIN, Role.SYSTEM)
    office = office or os.environ.get("GAA_OFFICE_NAME", "○○ 이민행정사 사무실")
    phone = phone if phone is not None else os.environ.get("GAA_OFFICE_PHONE")
    made = 0
    with conn:
        for d in schedule.due_within(conn, actor, 90, today):
            if d["alert_bucket"] is None:
                continue
            row = conn.execute("SELECT d.client_id, c.name, c.language FROM deadlines d"
                               " JOIN clients c ON c.id = d.client_id WHERE d.id = ?", (d["id"],)).fetchone()
            body = render(row["language"], name=row["name"], kind=d["kind"], due=d["due_date"],
                          days=d["days_left"], office=office, phone=phone)
            cur = conn.execute(
                "INSERT OR IGNORE INTO reminders (deadline_id, client_id, bucket, language, body, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (d["id"], row["client_id"], d["alert_bucket"], row["language"], body, now()))
            if cur.rowcount:
                made += 1
                audit_log.record(conn, actor, "reminder.draft", f"reminder:{cur.lastrowid}",
                                 {"deadline": d["id"], "bucket": d["alert_bucket"]})
    return made


def listing(conn: sqlite3.Connection, actor: Actor, status: str | None = None) -> list[dict]:
    require(actor, Role.ADMIN)
    sql = ("SELECT r.*, d.kind, d.due_date, d.case_id, c.name, c.phone FROM reminders r"
           " JOIN deadlines d ON d.id = r.deadline_id JOIN clients c ON c.id = r.client_id")
    args: tuple = ()
    if status:
        sql += " WHERE r.status = ?"
        args = (status,)
    rows = conn.execute(sql + " ORDER BY d.due_date, r.id", args).fetchall()
    today = date.today()
    return [{**dict(r), "days_left": (date.fromisoformat(r["due_date"]) - today).days} for r in rows]


def _load(conn, reminder_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
    if row is None:
        raise LookupError(f"알림 {reminder_id} 이(가) 없습니다.")
    return row


def approve(conn: sqlite3.Connection, actor: Actor, reminder_id: int, body: str) -> None:
    """행정사가 (고친) 내용을 승인합니다. 승인하면 고객 포털에 보입니다."""
    require(actor, Role.ADMIN)
    body = body.strip()
    if not body:
        raise ValueError("안내문 내용이 비어 있습니다.")
    with conn:
        row = _load(conn, reminder_id)
        if row["status"] not in ("draft", "approved"):
            raise ValueError("이미 보냈거나 건너뛴 알림입니다.")
        conn.execute("UPDATE reminders SET body = ?, status = 'approved', decided_by = ?, decided_at = ? WHERE id = ?",
                     (body[:2000], actor.actor_id, now(), reminder_id))
        audit_log.record(conn, actor, "reminder.approve", f"reminder:{reminder_id}",
                         {"edited": body != row["body"]})


def skip(conn: sqlite3.Connection, actor: Actor, reminder_id: int) -> None:
    require(actor, Role.ADMIN)
    with conn:
        row = _load(conn, reminder_id)
        if row["status"] == "sent":
            raise ValueError("이미 보낸 알림입니다.")
        conn.execute("UPDATE reminders SET status = 'skipped', decided_by = ?, decided_at = ? WHERE id = ?",
                     (actor.actor_id, now(), reminder_id))
        audit_log.record(conn, actor, "reminder.skip", f"reminder:{reminder_id}")


def mark_sent(conn: sqlite3.Connection, actor: Actor, reminder_id: int, via: str) -> None:
    """행정사가 직접 보낸 뒤 기록합니다. 승인된 알림만 보낼 수 있습니다."""
    require(actor, Role.ADMIN)
    with conn:
        row = _load(conn, reminder_id)
        if row["status"] != "approved":
            raise ValueError("승인한 알림만 '보냄'으로 기록할 수 있습니다.")
        conn.execute("UPDATE reminders SET status = 'sent', sent_at = ?, sent_via = ? WHERE id = ?",
                     (now(), (via or "기타")[:30], reminder_id))
        audit_log.record(conn, actor, "reminder.sent", f"reminder:{reminder_id}", {"via": via})


def for_client(conn: sqlite3.Connection, actor: Actor) -> list[dict]:
    """고객 포털용: 승인했거나 보낸 본인 알림만."""
    require(actor, Role.CLIENT)
    rows = conn.execute(
        "SELECT r.id, r.body, r.status, d.due_date FROM reminders r JOIN deadlines d ON d.id = r.deadline_id"
        " WHERE r.client_id = ? AND r.status IN ('approved', 'sent') AND d.due_date >= ? ORDER BY d.due_date",
        (actor.client_id, date.today().isoformat())).fetchall()
    return [dict(r) for r in rows]
