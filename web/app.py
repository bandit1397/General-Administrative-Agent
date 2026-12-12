"""3단계: 고객 창구 (Flask 웹).

- 방문자: 일반 안내 AI 채팅 (VISITOR 도구만)
- 접속 코드로 로그인한 고객: 자기 사건 조회까지 (CLIENT 도구, 고객 본인으로 권한 제한)
- 상담 신청: 웹 양식 + 동의 체크박스로만 접수 (AI는 고객을 등록할 수 없음)

AI 대화 기록은 서버 메모리에만 둡니다(사무실 한 대에서 프로세스 하나로 운영하는 것을 전제로 함).
"""
from __future__ import annotations

import os
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Callable

from flask import Flask, abort, g, jsonify, render_template, request, session

from agent.core import AI_ACTOR, Assistant
from agent.llm import LLM
from agent.prompts import CUSTOMER_SYSTEM
from agent.toolsets import CLIENT, VISITOR
from db.database import DEFAULT_DB_PATH, connect
from security import audit_log
from security.roles import Actor, Role
from tools import case as case_tool
from tools import document, files, messages as msg_tool, portal, reminders, service_catalog
from web.common import configure
from web.i18n import LANGS, doc_label, state_label, t

MAX_MESSAGE = 1500
HOURLY_LIMIT = 20
MAX_SESSIONS = 500
UPLOAD_LIMIT = 30          # 시간당 업로드 수
MESSAGE_LIMIT = 30         # 시간당 행정사에게 보내는 메시지 수


@dataclass
class Chat:
    lang: str = "ko"
    acknowledged: bool = False
    client_id: int | None = None
    assistant: Assistant | None = None
    transcript: list[tuple[str, str]] = field(default_factory=list)
    sent: deque = field(default_factory=deque)
    uploads: deque = field(default_factory=deque)
    messages: deque = field(default_factory=deque)


class ChatStore:
    """세션별 대화. 오래된 것부터 지웁니다."""

    def __init__(self, limit: int = MAX_SESSIONS):
        self.limit = limit
        self.items: OrderedDict[str, Chat] = OrderedDict()

    def get(self, sid: str) -> Chat:
        chat = self.items.pop(sid, None) or Chat()
        self.items[sid] = chat
        while len(self.items) > self.limit:
            self.items.popitem(last=False)
        return chat


def create_app(db_path: str | None = None, llm_factory: Callable[[], LLM] | None = None,
               office_name: str | None = None) -> Flask:
    app = Flask(__name__)
    configure(app, "gaa_client")
    app.config["MAX_CONTENT_LENGTH"] = files.MAX_BYTES + 512 * 1024
    db_path = db_path or os.environ.get("GAA_DB") or str(DEFAULT_DB_PATH)
    office = office_name or os.environ.get("GAA_OFFICE_NAME", "○○ 이민행정사 사무실")
    store = ChatStore()
    state = {"llm": None, "llm_error": None}

    def get_llm() -> LLM | None:
        if state["llm"] is None and state["llm_error"] is None:
            try:
                if llm_factory is not None:
                    state["llm"] = llm_factory()
                else:
                    from agent.llm import ClaudeLLM
                    state["llm"] = ClaudeLLM()
            except Exception as e:  # 자격 증명이 없으면 AI 없이 양식만 운영
                state["llm_error"] = str(e)
        return state["llm"]

    # ── 요청 공통 ──────────────────────────────────────────────────────
    @app.before_request
    def _before():
        g.conn = connect(db_path)
        if request.method == "POST":
            # CSRF 방지: 우리 화면의 fetch 요청만 받습니다.
            multipart_ok = request.path == "/api/upload"
            if request.headers.get("X-Requested-With") != "fetch" or not (request.is_json or multipart_ok):
                abort(403)
            origin = request.headers.get("Origin")
            if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                abort(403)
        if "sid" not in session:
            session["sid"] = secrets.token_urlsafe(24)

    @app.teardown_request
    def _teardown(_exc):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    def chat() -> Chat:
        return store.get(session["sid"])

    def assistant_for(c: Chat) -> Assistant | None:
        llm = get_llm()
        if llm is None:
            return None
        if c.assistant is None:
            if c.client_id is not None:
                actor = Actor(Role.CLIENT, f"client:{c.client_id}", c.client_id)
                c.assistant = Assistant(g.conn, llm, CLIENT, CUSTOMER_SYSTEM, actor, max_steps=8)
            else:
                c.assistant = Assistant(g.conn, llm, VISITOR, CUSTOMER_SYSTEM, AI_ACTOR, max_steps=8)
        c.assistant.conn = g.conn
        return c.assistant

    def body() -> dict:
        return request.get_json(silent=True) or {}

    # ── 화면 ──────────────────────────────────────────────────────────
    @app.get("/")
    def index():
        c = chat()
        lang = request.args.get("lang") or c.lang
        c.lang = lang if lang in LANGS else "ko"
        return render_template("index.html", s=t(c.lang), lang=c.lang, langs=LANGS, office=office,
                               acknowledged=c.acknowledged, logged_in=c.client_id is not None)

    # ── API ──────────────────────────────────────────────────────────
    @app.post("/api/start")
    def api_start():
        c = chat()
        if body().get("ack") is not True:
            return jsonify(error=t(c.lang)["err_ack"]), 400
        c.acknowledged = True
        return jsonify(ok=True, ai=get_llm() is not None)

    @app.post("/api/chat")
    def api_chat():
        c = chat()
        s = t(c.lang)
        if not c.acknowledged:
            return jsonify(error=s["err_ack"]), 400
        text = str(body().get("message", "")).strip()
        if not text or len(text) > MAX_MESSAGE:
            return jsonify(error=s["err_input"]), 400
        now = time.time()
        while c.sent and now - c.sent[0] > 3600:
            c.sent.popleft()
        if len(c.sent) >= HOURLY_LIMIT:
            return jsonify(error=s["err_limit"]), 429
        bot = assistant_for(c)
        if bot is None:
            return jsonify(reply=s["ai_off"], ai=False)
        c.sent.append(now)
        try:
            result = bot.ask(f"(UI language: {c.lang})\n{text}")
        except Exception as e:  # API 오류 등: 대화를 새로 시작하고 일반 안내
            app.logger.warning("chat error: %s", type(e).__name__)
            c.assistant = None
            return jsonify(error=s["err_generic"]), 502
        if result.stop_reason in ("refusal", "max_steps"):
            reply = s["err_generic"]
        else:
            reply = result.text.strip() or s["err_generic"]
        if result.warnings:
            # 고객에게는 경고 대신 안내 문구를 붙이고, 기록을 남겨 행정사가 볼 수 있게 합니다.
            reply += "\n\n" + s["disclaimer"]
            with g.conn:
                audit_log.record(g.conn, bot.actor, "web.output_warning", session["sid"][:8],
                                 {"warnings": result.warnings})
        c.transcript += [("client", text), ("ai", reply)]
        return jsonify(reply=reply)

    @app.get("/api/services")
    def api_services():
        return jsonify(services=service_catalog.list_services())

    @app.post("/api/inquiry")
    def api_inquiry():
        c = chat()
        d = body()
        try:
            r = portal.submit_inquiry(
                g.conn, name=str(d.get("name", "")), phone=str(d.get("phone", "")), language=c.lang,
                nationality=str(d.get("nationality", ""))[:50], service_code=str(d.get("service_code", "")),
                message=str(d.get("message", "")), consent=d.get("consent") is True, transcript=c.transcript,
                email=str(d.get("email", ""))[:254])
        except (ValueError, KeyError):
            return jsonify(error=t(c.lang)["err_input"]), 400
        c.client_id, c.assistant = r["client_id"], None     # 신청한 고객으로 바로 로그인
        return jsonify(request_no=r["request_no"], access_code=r["access_code"])

    @app.post("/api/login")
    def api_login():
        c = chat()
        client_id = portal.resolve_token(g.conn, str(body().get("code", "")))
        if client_id is None:
            time.sleep(0.5)   # 코드 무작위 대입을 늦춥니다.
            return jsonify(error=t(c.lang)["login_fail"]), 401
        c.client_id, c.assistant = client_id, None
        return jsonify(ok=True, cases=my_cases(c), notices=notices(c))

    @app.post("/api/logout")
    def api_logout():
        c = chat()
        c.client_id, c.assistant, c.transcript = None, None, []
        return jsonify(ok=True)

    @app.get("/api/my-cases")
    def api_my_cases():
        c = chat()
        if c.client_id is None:
            return jsonify(error="login"), 401
        return jsonify(cases=my_cases(c), notices=notices(c))

    @app.errorhandler(413)
    def _too_large(_e):
        return jsonify(error=t(chat().lang)["err_file"]), 413

    @app.post("/api/upload")
    def api_upload():
        c = chat()
        s = t(c.lang)
        if c.client_id is None:
            return jsonify(error="login"), 401
        now_t = time.time()
        while c.uploads and now_t - c.uploads[0] > 3600:
            c.uploads.popleft()
        if len(c.uploads) >= UPLOAD_LIMIT:
            return jsonify(error=s["err_limit"]), 429
        f = request.files.get("file")
        try:
            case_id = int(request.form.get("case_id", ""))
        except ValueError:
            return jsonify(error=s["err_input"]), 400
        if f is None:
            return jsonify(error=s["err_file"]), 400
        c.uploads.append(now_t)
        actor = Actor(Role.CLIENT, f"client:{c.client_id}", c.client_id)
        try:
            doc_type = request.form.get("doc_type", "")
            files.store(g.conn, actor, case_id, doc_type, f.filename, f.read(files.MAX_BYTES + 1))
        except files.FileRejected:
            return jsonify(error=s["err_file"]), 400
        except Exception as e:   # 다른 고객 사건, 서류수집 단계가 아님, 필요 서류가 아님 등
            app.logger.info("upload refused: %s", type(e).__name__)
            return jsonify(error=s["err_upload"]), 400
        try:   # 대화창에 '서류 제출' 알림 (실패해도 업로드는 그대로 둡니다)
            msg_tool.note_upload(g.conn, actor, case_id, doc_type, s["talk_uploaded"].format(doc=doc_label(doc_type, c.lang)))
        except Exception as e:
            app.logger.warning("upload note failed: %s", type(e).__name__)
        return jsonify(ok=True, cases=my_cases(c), notices=notices(c))

    @app.post("/api/messages")
    def api_messages():
        c = chat()
        s = t(c.lang)
        if c.client_id is None:
            return jsonify(error="login"), 401
        now_t = time.time()
        while c.messages and now_t - c.messages[0] > 3600:
            c.messages.popleft()
        if len(c.messages) >= MESSAGE_LIMIT:
            return jsonify(error=s["err_limit"]), 429
        data = body()
        try:
            case_id = int(data.get("case_id", ""))
        except (TypeError, ValueError):
            return jsonify(error=s["err_input"]), 400
        c.messages.append(now_t)
        actor = Actor(Role.CLIENT, f"client:{c.client_id}", c.client_id)
        try:
            msg_tool.send(g.conn, actor, case_id, str(data.get("text", "")), msg_tool.make_translator(get_llm()))
        except Exception as e:   # 다른 고객 사건, 빈 메시지, 종료된 사건 등
            app.logger.info("message refused: %s", type(e).__name__)
            return jsonify(error=s["err_message"]), 400
        return jsonify(ok=True, cases=my_cases(c), notices=notices(c))

    def notices(c: Chat) -> list[dict]:
        return reminders.for_client(g.conn, Actor(Role.CLIENT, f"client:{c.client_id}", c.client_id))

    def my_cases(c: Chat) -> list[dict]:
        actor = Actor(Role.CLIENT, f"client:{c.client_id}", c.client_id)
        rows = g.conn.execute("SELECT id FROM cases WHERE client_id = ? ORDER BY id", (c.client_id,)).fetchall()
        unread = msg_tool.unread_for_client(g.conn, c.client_id)
        out = []
        for r in rows:
            st = case_tool.get_case_status(g.conn, actor, r["id"])
            card = service_catalog.get_card(st["service_code"])
            docs = None
            if st["state"] in ("서류수집", "행정사검토"):
                ups = files.latest_uploads(g.conn, r["id"])
                docs = [{"doc_type": d["doc_type"], "label": doc_label(d["doc_type"], c.lang),
                         "status": d["status"], "note": d["note"],
                         "file": (ups.get(d["doc_type"]) or {}).get("original_name")}
                        for d in document.check_documents(g.conn, actor, r["id"])["items"]]
            talk = [{**{k: m[k] for k in ("mine", "text", "original", "at", "read", "kind")},
                     "docs": [{"doc_type": d["doc_type"], "label": doc_label(d["doc_type"], c.lang), "status": d["status"]}
                              for d in m["docs"]] if m["kind"] in ("request", "guide") else []}
                    for m in msg_tool.thread(g.conn, actor, r["id"])]
            out.append({"case_id": r["id"], "request_no": st["request_no"], "case_no": st["case_no"],
                        "talk": talk, "unread": unread.get(r["id"], 0), "can_talk": st["state"] not in msg_tool.CLOSED,
                        "can_upload": st["state"] == "서류수집", "docs": docs,
                        "state": state_label(st["state"], c.lang),
                        "service": card.get("name_en") if c.lang != "ko" else card["name_ko"],
                        "timeline": [{"state": state_label(e["state"], c.lang), "at": e["at"][:10]}
                                     for e in st["timeline"]]})
        return out

    return app
