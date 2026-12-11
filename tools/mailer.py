"""대화창 메시지를 이메일로 보내고, 고객 답장 메일을 대화창으로 가져옵니다 (무료: 사무실 Gmail 등).

설정(환경변수, 저장소에 넣지 마세요)
- GAA_MAIL_ADDRESS   사무실 메일 주소 (예: office@gmail.com)
- GAA_MAIL_PASSWORD  메일 '앱 비밀번호' (Gmail: Google 계정 → 보안 → 2단계 인증 → 앱 비밀번호)
- GAA_MAIL_SMTP_HOST / GAA_MAIL_IMAP_HOST  기본 smtp.gmail.com / imap.gmail.com

답장 연결 방식
- 보내는 메일의 '답장 주소'를 office+c{사건ID}-{확인값}@gmail.com 으로 둡니다(Gmail 은 + 뒤를 무시하고 받음).
- 받은 메일의 받는 주소에서 사건과 확인값을 읽고, 보낸 사람이 그 고객의 등록 이메일과 같을 때만 대화창에 넣습니다.
- 사무실 받은 편지함의 다른 메일은 건드리지 않습니다(읽음 표시도 바꾸지 않음).
"""
from __future__ import annotations

import hashlib
import hmac
import html
import imaplib
import os
import re
import smtplib
import sqlite3
from dataclasses import dataclass
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy
from email.utils import formataddr, getaddresses, make_msgid, parseaddr

from db.database import now
from security import audit_log
from security.roles import Actor, Role, require
from tools import case as case_tool, messages as msg_tool

SUBJECT = {
    "ko": "[{office}] {no} 새 메시지가 있습니다",
    "en": "[{office}] New message about {no}",
    "vi": "[{office}] Tin nhắn mới về hồ sơ {no}",
    "zh": "[{office}] 关于 {no} 的新消息",
}
FOOTER = {
    "ko": "이 메일에 답장하시면 담당 행정사에게 전달됩니다.\n여권번호·외국인등록번호는 메일로 보내지 마세요. 서류는 고객 창구에서 올려 주세요.",
    "en": "Reply to this email and your answer will reach the office.\nPlease do not send passport or alien registration numbers by email. Upload documents in the client portal.",
    "vi": "Trả lời email này, văn phòng sẽ nhận được câu trả lời của bạn.\nVui lòng không gửi số hộ chiếu, số đăng ký người nước ngoài qua email. Hãy tải giấy tờ lên cổng khách hàng.",
    "zh": "直接回复此邮件，事务所即可收到您的答复。\n请勿通过邮件发送护照号码或外国人登录号码。材料请在客户窗口上传。",
}
ORIGINAL = {"ko": "원문", "en": "Original (Korean)", "vi": "Bản gốc (tiếng Hàn)", "zh": "原文（韩语）"}

_TAG = re.compile(r"\+c(\d+)-([0-9a-f]{10})@", re.I)
_QUOTE_START = re.compile(
    r"^(On .+wrote:|-{2,}\s*Original Message|-{2,}\s*원본 메시지|.*님이 작성:|.*작성:\s*$|From:\s|보낸 사람:|发件人|Vào .+đã viết:)",
    re.I)


class MailError(Exception):
    pass


@dataclass
class MailConfig:
    address: str
    password: str
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993

    @classmethod
    def from_env(cls) -> "MailConfig | None":
        address, password = os.environ.get("GAA_MAIL_ADDRESS"), os.environ.get("GAA_MAIL_PASSWORD")
        if not address or not password:
            return None
        return cls(address, password.replace(" ", ""),
                   os.environ.get("GAA_MAIL_SMTP_HOST", "smtp.gmail.com"),
                   int(os.environ.get("GAA_MAIL_SMTP_PORT", "465")),
                   os.environ.get("GAA_MAIL_IMAP_HOST", "imap.gmail.com"),
                   int(os.environ.get("GAA_MAIL_IMAP_PORT", "993")))


class SmtpImapTransport:
    """실제 메일 서버 연결 (SSL)."""

    def __init__(self, cfg: MailConfig):
        self.cfg = cfg
        self.address = cfg.address

    def send(self, msg: EmailMessage) -> None:
        with smtplib.SMTP_SSL(self.cfg.smtp_host, self.cfg.smtp_port, timeout=20) as s:
            s.login(self.cfg.address, self.cfg.password)
            s.send_message(msg)

    def fetch_unseen(self) -> tuple[list[tuple[bytes, bytes]], "callable"]:
        """읽지 않은 메일 중 사건 답장 주소로 온 것만 (uid, 원문) 으로. 읽음 표시 함수도 함께 돌려줍니다."""
        box = imaplib.IMAP4_SSL(self.cfg.imap_host, self.cfg.imap_port, timeout=30)
        box.login(self.cfg.address, self.cfg.password)
        box.select("INBOX")
        local = self.cfg.address.split("@")[0]
        _, data = box.uid("search", None, "UNSEEN", "TO", f'"{local}+c"')
        out = []
        for uid in (data[0] or b"").split()[:50]:
            _, parts = box.uid("fetch", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw:
                out.append((uid, raw))

        def mark_seen(uid: bytes) -> None:
            box.uid("store", uid, "+FLAGS", "(\\Seen)")

        def close() -> None:
            try:
                box.logout()
            except Exception:
                pass
        mark_seen.close = close
        return out, mark_seen


def transport_from_env() -> SmtpImapTransport | None:
    cfg = MailConfig.from_env()
    return SmtpImapTransport(cfg) if cfg else None


def _tag(case_id: int) -> str:
    key = (os.environ.get("GAA_SECRET_KEY") or "").encode() or b"gaa-no-key"
    return hmac.new(key, f"case-mail:{case_id}".encode(), hashlib.sha256).hexdigest()[:10]


def reply_address(address: str, case_id: int) -> str:
    local, domain = address.split("@", 1)
    return f"{local}+c{case_id}-{_tag(case_id)}@{domain}"


def _log(conn, case_id, message_id, direction, address, subject, status, note=None):
    conn.execute("INSERT INTO mail_log (case_id, message_id, direction, address, subject, status, note, created_at)"
                 " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (case_id, message_id, direction, address, subject, status, note, now()))


def client_email(conn: sqlite3.Connection, case_id: int) -> tuple[str | None, str]:
    row = conn.execute("SELECT cl.email, cl.language FROM cases c JOIN clients cl ON cl.id = c.client_id"
                       " WHERE c.id = ?", (case_id,)).fetchone()
    return (row[0], row[1] or "ko") if row else (None, "ko")


def email_message(conn: sqlite3.Connection, actor: Actor, case_id: int, message_id: int, transport,
                  office: str) -> str:
    """대화창에 보낸 행정사 메시지 하나를 고객 이메일로 보냅니다. 받는 주소를 돌려줍니다."""
    require(actor, Role.ADMIN)
    row = case_tool.load(conn, case_id)
    to, lang = client_email(conn, case_id)
    if not to:
        raise MailError("고객 이메일이 등록되어 있지 않습니다.")
    m = conn.execute("SELECT * FROM case_messages WHERE id = ? AND case_id = ? AND sender = 'admin'",
                     (message_id, case_id)).fetchone()
    if m is None:
        raise MailError("보낼 메시지를 찾지 못했습니다.")
    text = m["body_client"] or m["body"]
    body = text
    if m["body_client"] and m["body_client"] != m["body"]:
        body += f"\n\n— {ORIGINAL.get(lang, ORIGINAL['en'])} —\n{m['body']}"
    body += "\n\n" + "-" * 30 + "\n" + FOOTER.get(lang, FOOTER["en"]) + f"\n{office} · {row['request_no']}"
    subject = SUBJECT.get(lang, SUBJECT["en"]).format(office=office, no=row["request_no"])
    msg = EmailMessage()
    msg["From"] = formataddr((office, transport.address))
    msg["To"] = to
    msg["Reply-To"] = reply_address(transport.address, case_id)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=transport.address.split("@", 1)[1])
    msg.set_content(body)
    try:
        transport.send(msg)
    except Exception as e:
        with conn:
            _log(conn, case_id, message_id, "out", to, subject, "failed", type(e).__name__)
        raise MailError(f"메일을 보내지 못했습니다 ({type(e).__name__}). 메일 설정을 확인하세요.") from e
    with conn:
        _log(conn, case_id, message_id, "out", to, subject, "sent")
        audit_log.record(conn, actor, "mail.send", f"case:{case_id}", {"message_id": message_id})
    return to


def _plain_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = re.sub(r"(?is)<(script|style).*?</\1>", "", text)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", text)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return text


def strip_quoted(text: str) -> str:
    """답장 메일에서 인용된 이전 메일을 떼어 냅니다."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if _QUOTE_START.match(line.strip()):
            break
        if line.lstrip().startswith(">"):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def fetch_replies(conn: sqlite3.Connection, actor: Actor, transport, translate=None) -> dict:
    """고객 답장 메일을 대화창으로 가져옵니다."""
    require(actor, Role.ADMIN)
    items, mark_seen = transport.fetch_unseen()
    result = {"imported": 0, "rejected": 0, "attachments": 0}
    try:
        for uid, raw in items:
            msg = BytesParser(policy=default_policy).parsebytes(raw)
            # 헤더마다 따로 읽습니다(빈 헤더가 섞이면 엄격 모드에서 전체가 무시됨).
            rcpts = " ".join(a for h in ("To", "Cc", "Delivered-To", "X-Original-To")
                             for v in msg.get_all(h, []) for _, a in getaddresses([str(v)]))
            match = _TAG.search(rcpts)
            if not match:
                continue                                   # 사건 답장이 아님: 손대지 않음
            case_id, tag = int(match.group(1)), match.group(2).lower()
            sender = parseaddr(str(msg.get("From", "")))[1].lower()
            subject = str(msg.get("Subject", ""))[:200]
            to, _ = client_email(conn, case_id)
            reason = None
            if not hmac.compare_digest(tag, _tag(case_id)):
                reason = "확인값 불일치"
            elif not to or sender != to:
                reason = "보낸 사람이 고객 등록 이메일이 아님"
            text = strip_quoted(_plain_text(msg))[:msg_tool.MAX_LEN] if reason is None else ""
            if reason is None and not text:
                reason = "본문 없음"
            if reason is None:
                client_id = conn.execute("SELECT client_id FROM cases WHERE id = ?", (case_id,)).fetchone()[0]
                try:
                    out = msg_tool.send(conn, Actor(Role.CLIENT, f"email:{sender}", client_id), case_id, text, translate)
                except (ValueError, LookupError, case_tool.NotFound) as e:
                    reason = str(e)
            n_att = sum(1 for _ in msg.iter_attachments())
            with conn:
                if reason is None:
                    _log(conn, case_id, out["message_id"], "in", sender, subject, "imported",
                         f"첨부 {n_att}개는 가져오지 않음" if n_att else None)
                    result["imported"] += 1
                    result["attachments"] += n_att
                else:
                    _log(conn, case_id if conn.execute("SELECT 1 FROM cases WHERE id = ?", (case_id,)).fetchone()
                         else None, None, "in", sender, subject, "rejected", reason)
                    audit_log.record(conn, actor, "mail.reject", f"case:{case_id}", {"reason": reason})
                    result["rejected"] += 1
            mark_seen(uid)
    finally:
        close = getattr(mark_seen, "close", None)
        if close:
            close()
    return result
