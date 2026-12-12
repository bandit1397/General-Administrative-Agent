"""관리자(행정사) 웹 화면.

행정사 전용 기능(수임 승인, 입금 확인, 서류 반려, 접수·결과 입력 등)을 브라우저에서 처리합니다.
AI를 거치지 않고 Python 도구를 행정사(ADMIN) 권한으로 직접 호출하며, 모든 처리는 감사 로그에 남습니다.

기본으로 이 PC(127.0.0.1)에서만 열립니다. 고객 창구와 별도 프로세스·포트로 실행합니다.
"""
from __future__ import annotations

import hmac
import io
import os
import secrets
import time
from collections import OrderedDict
from datetime import date
from functools import wraps
from typing import Callable

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash

from agent import manual_staff
from agent.core import Assistant
from agent.prompts import STAFF_SYSTEM
from agent.llm import LLM
from db.database import DEFAULT_DB_PATH, connect, from_json, now
from security import audit_log
from security.output_guard import check_output
from security.roles import Actor, Role
from tools import (approval, briefing, case as case_tool, doc_layout, docx_export, manual_ai, prompts, contract, document, drafting, files, mailer, messages as msg_tool, payment,
                   portal,
                   reminders, schedule,
                   service_catalog)
from tools.client import get_client, set_email
from tools.fee import format_won
from tools.visa_check import check_eligibility
from web.common import configure
from workflow.state_machine import TERMINAL, State, allowed_next

IDLE_SECONDS = 30 * 60
MAX_FAILS = 5
LOCK_SECONDS = 5 * 60
# 행정사가 처리하다 생기는 '예상된' 오류: 화면에 메시지로 보여 줍니다.
EXPECTED = (ValueError, LookupError, PermissionError, case_tool.NotFound)


class AdminError(Exception):
    pass


def create_admin_app(db_path: str | None = None, password_hash: str | None = None,
                     llm_factory: Callable[[], LLM] | None = None, office_name: str | None = None,
                     admin_id: str | None = None, mail_transport=None) -> Flask:
    app = Flask(__name__)
    configure(app, "gaa_admin")
    app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
    app.config["MAX_CONTENT_LENGTH"] = files.MAX_BYTES + 512 * 1024
    db_path = db_path or os.environ.get("GAA_DB") or str(DEFAULT_DB_PATH)
    password_hash = password_hash or os.environ.get("GAA_ADMIN_PASSWORD_HASH")
    office = office_name or os.environ.get("GAA_OFFICE_NAME", "○○ 이민행정사 사무실")
    admin = Actor(Role.ADMIN, admin_id or os.environ.get("GAA_ADMIN_ID", "행정사"))
    lock = {"fails": 0, "until": 0.0}
    bots: OrderedDict[str, dict] = OrderedDict()
    llm_state = {"llm": None, "error": None}
    mail = mail_transport if mail_transport is not None else mailer.transport_from_env()

    from workflow.state_machine import TransitionError
    from security.roles import PermissionDenied
    expected = EXPECTED + (TransitionError, PermissionDenied, service_catalog.CardError, drafting.DraftError)

    app.jinja_env.filters["won"] = format_won

    # ── 공통 ──────────────────────────────────────────────────────────
    @app.before_request
    def _before():
        g.conn = connect(db_path)
        session.setdefault("csrf", secrets.token_urlsafe(32))
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not hmac.compare_digest(sent, session["csrf"]):
                abort(400, "보안 토큰이 맞지 않습니다. 화면을 새로 고친 뒤 다시 시도하세요.")

    @app.teardown_request
    def _teardown(_exc):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    @app.context_processor
    def _ctx():
        return {"csrf": session.get("csrf"), "office": office, "admin_name": admin.actor_id, "mail_ready": mail is not None,
                "logged_in": bool(session.get("admin"))}

    def login_required(view):
        @wraps(view)
        def wrapper(*a, **kw):
            last = session.get("seen", 0)
            if not session.get("admin") or time.time() - last > IDLE_SECONDS:
                session.pop("admin", None)
                return redirect(url_for("login", next=request.path))
            if request.headers.get("X-Poll") != "1":   # 자동 불러오기는 '사용 중'으로 치지 않음(자리 비움 자동 로그아웃 유지)
                session["seen"] = time.time()
            return view(*a, **kw)
        return wrapper

    def act(fn, ok_message: str):
        """행정사 처리 실행: 예상된 오류는 화면 메시지로, 성공하면 안내 메시지."""
        try:
            result = fn()
        except expected as e:
            flash(str(e), "error")
            return None
        flash(ok_message, "ok")
        return result if result is not None else True

    def intake_values(card: dict) -> dict:
        """상담 정보 입력 양식의 값을 업무 카드의 형식(type)에 맞게 바꿉니다. 빈 칸은 건너뜁니다."""
        out = {}
        for item in card["required_inputs"]:
            raw = request.form.get(f"in_{item['field']}", "").strip()
            if raw == "":
                continue
            kind = item["type"]
            try:
                if kind == "int":
                    out[item["field"]] = int(raw.replace(",", ""))
                elif kind == "float":
                    out[item["field"]] = float(raw)
                elif kind == "bool":
                    if raw not in ("yes", "no"):
                        continue
                    out[item["field"]] = raw == "yes"
                elif kind == "date":
                    out[item["field"]] = date.fromisoformat(raw).isoformat()
                else:
                    out[item["field"]] = raw[:200]
            except ValueError:
                raise ValueError(f"'{item['label']}' 값의 형식이 올바르지 않습니다: {raw}")
        return out

    def form(name: str, required: bool = True) -> str:
        v = request.form.get(name, "").strip()
        if required and not v:
            raise ValueError(f"'{name}' 값을 입력하세요.")
        return v

    # ── 로그인 ────────────────────────────────────────────────────────
    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if not password_hash:
            error = "관리자 비밀번호가 설정되지 않았습니다. README 의 '관리자 화면'을 참고하세요."
        elif request.method == "POST":
            if time.time() < lock["until"]:
                error = "로그인 실패가 많아 잠시 잠겼습니다. 5분 뒤 다시 시도하세요."
            elif check_password_hash(password_hash, request.form.get("password", "")):
                lock["fails"] = 0
                session.clear()
                session.update(admin=True, seen=time.time(), csrf=secrets.token_urlsafe(32),
                               sid=secrets.token_urlsafe(16))
                with g.conn:
                    audit_log.record(g.conn, admin, "admin.login", None, {"ip": request.remote_addr})
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard"))
            else:
                lock["fails"] += 1
                if lock["fails"] >= MAX_FAILS:
                    lock.update(fails=0, until=time.time() + LOCK_SECONDS)
                with g.conn:
                    audit_log.record(g.conn, Actor(Role.SYSTEM, "admin-web"), "admin.login_failed", None,
                                     {"ip": request.remote_addr})
                time.sleep(0.5)
                error = "비밀번호가 맞지 않습니다."
        return render_template("admin/login.html", error=error), (401 if error and request.method == "POST" else 200)

    @app.post("/logout")
    def logout():
        bots.pop(session.get("sid", ""), None)
        session.clear()
        return redirect(url_for("login"))

    # ── 대시보드 ──────────────────────────────────────────────────────
    def awaiting_payments():
        return [dict(r) for r in g.conn.execute(
            "SELECT p.id, p.case_id, p.amount, p.method, p.reference, p.created_at, c.request_no, cl.name,"
            " (SELECT total FROM quotations q WHERE q.case_id = c.id ORDER BY q.id DESC LIMIT 1) AS due"
            " FROM payments p JOIN cases c ON c.id = p.case_id JOIN clients cl ON cl.id = c.client_id"
            " WHERE p.confirmed_by IS NULL ORDER BY p.id")]

    def cases_in(*states: State):
        marks = ",".join("?" * len(states))
        return [dict(r) for r in g.conn.execute(
            "SELECT c.id, c.request_no, c.case_no, c.state, c.service_code, c.updated_at, cl.name"
            f" FROM cases c JOIN clients cl ON cl.id = c.client_id WHERE c.state IN ({marks}) ORDER BY c.updated_at",
            [s.value for s in states])]

    @app.get("/")
    @login_required
    def dashboard():
        counts = dict(g.conn.execute("SELECT state, COUNT(*) FROM cases GROUP BY state").fetchall())
        reminders.make_drafts(g.conn, admin, office=office)
        live = request.args.get("live") == "1"         # 자동 새로고침: 화면 메시지(flash)를 건드리지 않음
        resp = app.make_response(render_template(
            "admin/dashboard.html", live_poll=live,
            inquiries=portal.web_inquiries(g.conn, admin),
            approvals=approval.pending(g.conn, admin),
            payments=awaiting_payments(),
            review=cases_in(State.REVIEW),
            waiting=cases_in(State.APPROVED, State.CONTRACTED, State.UNDER_EXAMINATION),
            deadlines=schedule.due_within(g.conn, admin, 90),
            reminder_drafts=reminders.listing(g.conn, admin, "draft"),
            unread=msg_tool.unread_for_admin(g.conn),
            counts=[(s.value, counts.get(s.value, 0)) for s in State],
        ))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── 승인함 ────────────────────────────────────────────────────────
    @app.get("/approvals")
    @login_required
    def approvals():
        items = approval.pending(g.conn, admin)
        for a in items:
            q = contract.latest_quotation(g.conn, a["case_id"])
            a["quote"] = dict(q) if q else None
            a["brief"] = briefing.latest_summary(g.conn, a["case_id"])
        return render_template("admin/approvals.html", items=items)

    @app.post("/approvals/<int:approval_id>")
    @login_required
    def decide(approval_id: int):
        decision = request.form.get("decision", "")
        note = request.form.get("note", "").strip() or None
        if decision in ("revise", "reject") and not note:
            flash("보완 요청이나 거절에는 사유를 적어 주세요.", "error")
        else:
            label = {"approve": "수임 승인", "revise": "보완 요청", "reject": "수임 거절"}.get(decision, decision)
            act(lambda: approval.decide(g.conn, admin, approval_id, decision, note), f"{label} 처리했습니다.")
        return redirect(url_for("approvals"))

    # ── 사건 ──────────────────────────────────────────────────────────
    @app.get("/cases")
    @login_required
    def cases():
        state = request.args.get("state", "")
        q = request.args.get("q", "").strip()
        sql = ("SELECT c.id, c.request_no, c.case_no, c.state, c.service_code, c.updated_at, cl.name, cl.language"
               " FROM cases c JOIN clients cl ON cl.id = c.client_id WHERE 1=1")
        args: list = []
        if state in {s.value for s in State}:
            sql += " AND c.state = ?"
            args.append(state)
        if q:
            sql += " AND (cl.name LIKE ? OR c.request_no LIKE ? OR c.case_no LIKE ?)"
            args += [f"%{q}%"] * 3
        rows = [dict(r) for r in g.conn.execute(sql + " ORDER BY c.id DESC LIMIT 300", args)]
        return render_template("admin/cases.html", rows=rows, states=[s.value for s in State], state=state, q=q)

    def case_view(case_id: int, new_code: str | None = None, manual: dict | None = None):
        status = case_tool.get_case_status(g.conn, admin, case_id)
        row = case_tool.load(g.conn, case_id)
        intake = from_json(row["intake"]) or {}
        card = service_catalog.get_card(row["service_code"])
        quote = contract.latest_quotation(g.conn, case_id)
        st = State(row["state"])
        client_lang = g.conn.execute("SELECT language FROM clients WHERE id = ?", (row["client_id"],)).fetchone()[0]
        drafts = session.get("msg_draft") or {}
        draft = drafts.pop(str(case_id), None)
        session["msg_draft"] = drafts
        if isinstance(draft, str):          # 이전 형식
            draft = {"text": draft}
        draft = draft or {}
        return render_template(
            "admin/case.html",
            s=status, st=st, card=card, intake=intake, new_code=new_code,
            talk=msg_tool.thread(g.conn, admin, case_id), talk_closed=row["state"] in msg_tool.CLOSED,
            talk_draft=draft.get("text"), talk_docs=draft.get("docs") or [], talk_kind=draft.get("kind", "chat"),
            talk_lang=client_lang, brief=briefing.latest_summary(g.conn, case_id),
            manual=manual, manual_mode=manual_ai.enabled(get_llm()),
            doc_choices=card.get("documents", []),
            client_email=mailer.client_email(g.conn, case_id)[0],
            drafts=drafting.listing(g.conn, admin, case_id), draft_kinds=drafting.KINDS,
            can_draft=row["state"] in drafting.WORKING, has_form=row["service_code"] in drafting.APPLICATION, notify_text=msg_tool.notify_text(client_lang, office),
            missing=[i["label"] for i in msg_tool.missing_inputs(row)],
            client=get_client(g.conn, admin, row["client_id"]),
            phone=g.conn.execute("SELECT phone FROM clients WHERE id = ?", (row["client_id"],)).fetchone()[0],
            eligibility=check_eligibility(row["service_code"], intake),
            messages=[dict(r) for r in g.conn.execute(
                "SELECT speaker, message, created_at FROM consultations WHERE case_id = ? ORDER BY id", (case_id,))],
            approvals=[dict(r) for r in g.conn.execute(
                "SELECT * FROM approvals WHERE case_id = ? ORDER BY id", (case_id,))],
            quote=dict(quote) if quote else None,
            contracts=[dict(r) for r in g.conn.execute(
                "SELECT * FROM contracts WHERE case_id = ? ORDER BY id", (case_id,))],
            payments=[dict(r) for r in g.conn.execute(
                "SELECT * FROM payments WHERE case_id = ? ORDER BY id", (case_id,))],
            pay=payment.check_payment(g.conn, admin, case_id),
            docs=document.check_documents(g.conn, admin, case_id),
            uploads=files.latest_uploads(g.conn, case_id),
            deadlines=[dict(r) for r in g.conn.execute(
                "SELECT * FROM deadlines WHERE case_id = ? ORDER BY due_date", (case_id,))],
            can_cancel=State.CANCELLED in allowed_next(st, Role.ADMIN),
            terminal=st in TERMINAL,
            today=date.today().isoformat(),
        )

    @app.get("/cases/<int:case_id>")
    @login_required
    def case_detail(case_id: int):
        try:
            return case_view(case_id)
        except case_tool.NotFound:
            abort(404)

    @app.get("/cases/<int:case_id>/thread")
    @login_required
    def case_thread(case_id: int):
        """대화창 자동 불러오기: 말풍선 부분만 돌려줍니다(보는 동안 온 고객 메시지는 읽음 처리)."""
        try:
            talk = msg_tool.thread(g.conn, admin, case_id)
        except case_tool.NotFound:
            abort(404)
        resp = app.make_response(render_template("admin/_thread.html", talk=talk, s={"case_id": case_id},
                                                 manual_mode=manual_ai.enabled(get_llm())))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ── 고객과 대화 ───────────────────────────────────────────────────
    def send_to_client(case_id: int, text: str, ok: str, kind: str = "chat", docs: list[str] | None = None,
                       by_email: bool = False, translator=None):
        """대화창으로 보내고, 고르면 이메일로도 보냅니다. 실패하면 None."""
        tr = translator or msg_tool.make_translator(get_llm())
        result = act(lambda: msg_tool.send(g.conn, admin, case_id, text, tr, kind, docs), ok)
        if result is None:
            return None
        if result is not True and result["needs_translation"] and not result["translated"]:
            flash("AI 번역을 쓸 수 없어 한국어 원문만 전달했습니다.", "error")
        if by_email and result is not True:
            if mail is None:
                flash("메일 설정이 없어 이메일은 보내지 않았습니다. README의 '이메일 설정'을 참고하세요.", "error")
            else:
                try:
                    to = mailer.email_message(g.conn, admin, case_id, result["message_id"], mail, office)
                    flash(f"{to} 로 이메일도 보냈습니다.", "ok")
                except mailer.MailError as e:
                    flash(str(e), "error")
        return result

    @app.post("/cases/<int:case_id>/messages")
    @login_required
    def case_message(case_id: int):
        text = request.form.get("text", "")
        kind = "guide" if request.form.get("kind") == "guide" else "chat"
        docs = request.form.getlist("docs") if kind == "guide" else []
        result = send_to_client(case_id, text, "메시지를 보냈습니다. 고객이 고객 창구에 로그인하면 보입니다.",
                                kind, docs, bool(request.form.get("by_email")))
        if result is None:
            _keep_draft(case_id, text, docs, kind)
        return redirect(url_for("case_detail", case_id=case_id) + "#talk")

    # ── 외부 AI 수동 모드 (프롬프트 복사 → 답 붙여넣기) ─────────────────
    def manual_prompt(task: str, row, f) -> tuple[str, str, list[str]]:
        """(지시문, 자료, 서류 목록)"""
        client_lang = g.conn.execute("SELECT language FROM clients WHERE id = ?", (row["client_id"],)).fetchone()[0] or "ko"
        if task == "translate_out":
            if not f.get("text", "").strip():
                raise ValueError("번역할 메시지를 먼저 쓰세요.")
            if client_lang == "ko":
                raise ValueError("고객 언어가 한국어라 번역할 필요가 없습니다.")
            return (*msg_tool.translate_prompt(f["text"], "ko", client_lang), f.getlist("docs"))
        if task == "translate_in":
            m = g.conn.execute("SELECT * FROM case_messages WHERE id = ? AND case_id = ?",
                               (int(f.get("message_id") or 0), row["id"])).fetchone()
            if m is None:
                raise LookupError("메시지를 찾지 못했습니다.")
            dst = "ko" if m["sender"] == "client" else client_lang
            return (*msg_tool.translate_prompt(m["body"], m["lang"], dst), [])
        if task == "questions":
            return (*msg_tool.question_prompt(g.conn, row), [])
        if task == "guide":
            return briefing.guide_prompt(g.conn, admin, row["id"])
        if task == "summary":
            return (*briefing.summary_prompt(g.conn, admin, row["id"]), [])
        return (*drafting.statement_prompt(g.conn, admin, row["id"], f.get("kind", ""), f.get("instruction", "")), [])

    def manual_apply(task: str, case_id: int, f, out: str, docs: list[str]):
        """붙여 넣은 답을 적용하고 이동할 주소를 돌려줍니다. 쓸 수 없으면 ValueError."""
        here = url_for("case_detail", case_id=case_id)
        if task in ("questions", "summary", "draft") and check_output(out):
            raise ValueError("붙여 넣은 글에 보장·단정 표현이 있습니다: " + ", ".join(check_output(out))
                             + ". 고친 뒤 다시 붙여 넣으세요.")
        if task == "translate_out":
            kind = "guide" if f.get("kind") == "guide" else "chat"
            r = send_to_client(case_id, f.get("text", ""), "번역문과 함께 메시지를 보냈습니다.", kind,
                               docs if kind == "guide" else [], bool(f.get("by_email")), translator=lambda *_: out)
            if r is None:                 # 보내기 실패(오류는 이미 표시됨): 쓰던 글은 입력칸에 남깁니다.
                _keep_draft(case_id, f.get("text", ""), docs, kind)
            return here + "#talk"
        if task == "translate_in":
            msg_tool.set_translation(g.conn, admin, case_id, int(f.get("message_id") or 0), out)
            flash("번역을 붙였습니다.", "ok")
            return here + "#talk"
        if task == "questions":
            _keep_draft(case_id, out)
            flash("붙여 넣은 질문 초안을 입력칸에 넣었습니다. 고친 뒤 보내세요.", "ok")
            return here + "#talk"
        if task == "guide":
            problems = briefing.guide_problems(out, docs)
            if problems:
                raise ValueError("안내문을 쓸 수 없습니다: " + " / ".join(problems))
            _keep_draft(case_id, out, docs, "guide")
            flash("붙여 넣은 안내문을 입력칸에 넣었습니다. 고친 뒤 보내세요.", "ok")
            return here + "#talk"
        if task == "summary":
            briefing.summarize(g.conn, admin, case_id, manual_ai.PastedLLM(out))
            flash("붙여 넣은 요약을 저장했습니다.", "ok")
            return here + "#brief"
        did = drafting.make_draft(g.conn, admin, case_id, f.get("kind", ""), manual_ai.PastedLLM(out),
                                  f.get("instruction", ""))
        flash("붙여 넣은 본문으로 초안을 만들었습니다. 확인·수정한 뒤 확정하세요.", "ok")
        return url_for("draft_view", case_id=case_id, draft_id=did)

    @app.post("/cases/<int:case_id>/manual/<task>")
    @login_required
    def case_manual(case_id: int, task: str):
        if task not in manual_ai.TASKS:
            abort(404)
        try:
            row = case_tool.load(g.conn, case_id)
        except case_tool.NotFound:
            abort(404)
        f = request.form
        back = url_for("case_detail", case_id=case_id) + ("#drafts" if task == "draft" else "#talk")
        try:
            system, user, docs = manual_prompt(task, row, f)
        except expected + (ValueError, LookupError) as e:
            if task == "translate_out":
                _keep_draft(case_id, f.get("text", ""), f.getlist("docs"), f.get("kind", "chat"))
            flash(str(e), "error")
            return redirect(back)
        pasted = ""
        if f.get("step") == "apply":
            pasted = f.get("result", "")
            try:
                out = manual_ai.clean(pasted)
                target = manual_apply(task, case_id, f, out, docs)
                audit_log.record(g.conn, admin, "manual.apply", f"case:{case_id}", {"task": task, "chars": len(out)})
                g.conn.commit()
                return redirect(target)
            except expected + (ValueError, LookupError) as e:
                flash(str(e), "error")
        else:
            audit_log.record(g.conn, admin, "manual.prompt", f"case:{case_id}", {"task": task})
            g.conn.commit()
        title = manual_ai.TASKS[task]
        if task == "draft":
            title = drafting.KINDS.get(f.get("kind", ""), title) + " 본문 초안"
        hidden = {k: f.get(k, "") for k in ("text", "kind", "instruction", "message_id", "by_email") if f.get(k)}
        return case_view(case_id, manual={
            "task": task, "title": title, "steps": manual_ai.STEPS, "docs": docs,
            "prompt": prompts.combine(system, user, "번역할 글" if task.startswith("translate") else "자료"),
            "hidden": hidden, "pasted": pasted[:manual_ai.MAX_PASTE]})

    @app.post("/cases/<int:case_id>/docrequest")
    @login_required
    def case_docrequest(case_id: int):
        docs = request.form.getlist("docs")
        text = msg_tool.request_text(docs, request.form.get("note", "")[:500])
        send_to_client(case_id, text, "서류 요청을 보냈습니다. 고객 화면의 메시지에 바로 올리기 버튼이 붙습니다.",
                       "request", docs, bool(request.form.get("by_email")))
        return redirect(url_for("case_detail", case_id=case_id) + "#talk")

    @app.post("/cases/<int:case_id>/summary")
    @login_required
    def case_summary(case_id: int):
        try:
            r = briefing.summarize(g.conn, admin, case_id, get_llm())
        except case_tool.NotFound:
            abort(404)
        flash("AI가 대화 내용까지 반영해 사건 요약을 만들었습니다." if r["by"] == "AI"
              else "AI를 쓸 수 없어 상담 정보로 기본 요약을 만들었습니다. 대화창은 직접 읽어 보세요.", "ok")
        if request.form.get("next") == "approvals":
            return redirect(url_for("approvals") + f"#a{case_id}")
        return redirect(url_for("case_detail", case_id=case_id) + "#brief")

    @app.post("/cases/<int:case_id>/guide")
    @login_required
    def case_guide(case_id: int):
        try:
            r = briefing.procedure_guide(g.conn, admin, case_id, get_llm())
        except case_tool.NotFound:
            abort(404)
        _keep_draft(case_id, r["text"], r["docs"], "guide")
        flash("AI가 절차·서류 안내문을 만들었습니다. 고친 뒤 보내세요." if r["by"] == "AI"
              else "업무 카드로 기본 안내문을 만들었습니다. 고친 뒤 보내세요.", "ok")
        return redirect(url_for("case_detail", case_id=case_id) + "#talk")

    @app.post("/cases/<int:case_id>/email")
    @login_required
    def case_email(case_id: int):
        try:
            row = case_tool.load(g.conn, case_id)
        except case_tool.NotFound:
            abort(404)
        value = request.form.get("email", "")
        act(lambda: set_email(g.conn, admin, row["client_id"], value),
            "고객 이메일을 저장했습니다." if value.strip() else "고객 이메일을 지웠습니다.")
        return redirect(url_for("case_detail", case_id=case_id))

    @app.post("/mail/fetch")
    @login_required
    def mail_fetch():
        if mail is None:
            flash("메일 설정이 없습니다. README의 '이메일 설정'을 참고하세요.", "error")
            return redirect(url_for("dashboard"))
        try:
            r = mailer.fetch_replies(g.conn, admin, mail, msg_tool.make_translator(get_llm()))
        except Exception as e:      # 서버 연결·로그인 실패 등
            flash(f"메일을 가져오지 못했습니다 ({type(e).__name__}). 메일 설정과 인터넷 연결을 확인하세요.", "error")
            return redirect(url_for("dashboard"))
        msg = f"고객 답장 {r['imported']}건을 대화창으로 가져왔습니다."
        if r["attachments"]:
            msg += f" 첨부 파일 {r['attachments']}개는 가져오지 않았습니다(고객 창구 업로드를 안내하세요)."
        if r["rejected"]:
            msg += f" 확인되지 않은 메일 {r['rejected']}건은 넣지 않았습니다(보낸 사람이 등록 이메일과 다름 등)."
        flash(msg, "ok")
        return redirect(url_for("dashboard") + ("#unread" if r["imported"] else ""))

    # ── 서류 작성 ─────────────────────────────────────────────────────
    @app.post("/cases/<int:case_id>/drafts")
    @login_required
    def draft_new(case_id: int):
        kind = request.form.get("kind", "")
        try:
            did = drafting.make_draft(g.conn, admin, case_id, kind, get_llm() if kind in ("statement", "custom") else None,
                                      request.form.get("instruction", ""))
        except case_tool.NotFound:
            abort(404)
        except drafting.DraftError as e:
            flash(str(e), "error")
            return redirect(url_for("case_detail", case_id=case_id) + "#drafts")
        flash(f"{drafting.KINDS[kind]} 초안을 만들었습니다. 확인·수정한 뒤 확정하세요.", "ok")
        return redirect(url_for("draft_view", case_id=case_id, draft_id=did))

    @app.route("/cases/<int:case_id>/drafts/<int:draft_id>", methods=["GET", "POST"])
    @login_required
    def draft_view(case_id: int, draft_id: int):
        try:
            d = drafting.get(g.conn, admin, case_id, draft_id)
        except LookupError:
            abort(404)
        if request.method == "POST":
            action = request.form.get("action")
            if action == "save":
                act(lambda: drafting.save(g.conn, admin, case_id, draft_id, request.form.get("body", "")), "저장했습니다.")
            elif action == "finalize":
                ok = act(lambda: drafting.save(g.conn, admin, case_id, draft_id, request.form.get("body", "")),
                         "저장했습니다.")
                if ok:
                    act(lambda: drafting.finalize(g.conn, admin, case_id, draft_id),
                        "확정했습니다. '인쇄 · PDF 저장'으로 출력하세요.")
            elif action == "reopen":
                act(lambda: drafting.reopen(g.conn, admin, case_id, draft_id), "다시 초안으로 돌렸습니다.")
            else:
                abort(400)
            return redirect(url_for("draft_view", case_id=case_id, draft_id=draft_id))
        return render_template("admin/draft.html", d=d, s=case_tool.get_case_status(g.conn, admin, case_id),
                               kinds=drafting.KINDS)

    @app.get("/cases/<int:case_id>/drafts/<int:draft_id>/print")
    @login_required
    def draft_print(case_id: int, draft_id: int):
        try:
            d = drafting.get(g.conn, admin, case_id, draft_id)
        except LookupError:
            abort(404)
        audit_log.record(g.conn, admin, "doc.print", f"case:{case_id}", {"draft_id": draft_id, "status": d["status"]})
        g.conn.commit()
        return render_template("admin/print_doc.html", d=d, blocks=doc_layout.blocks(d["body"], d["kind"]))

    @app.get("/cases/<int:case_id>/drafts/<int:draft_id>/docx")
    @login_required
    def draft_docx(case_id: int, draft_id: int):
        try:
            d = drafting.get(g.conn, admin, case_id, draft_id)
            row = case_tool.load(g.conn, case_id)
        except (LookupError, case_tool.NotFound):
            abort(404)
        draft = d["status"] != "final"
        data = docx_export.build_docx(d["title"], d["body"], draft, office, d["kind"])
        audit_log.record(g.conn, admin, "doc.export", f"case:{case_id}",
                         {"draft_id": draft_id, "status": d["status"], "format": "docx"})
        g.conn.commit()
        name = docx_export.file_name(row["case_no"] or row["request_no"], d["title"], draft)
        return send_file(io.BytesIO(data), as_attachment=True, download_name=name,
                         mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    @app.post("/cases/<int:case_id>/suggest")
    @login_required
    def case_suggest(case_id: int):
        try:
            s = msg_tool.suggest_questions(g.conn, admin, case_id, get_llm())
        except case_tool.NotFound:
            abort(404)
        _keep_draft(case_id, s["text"])
        flash("AI가 질문 초안을 만들었습니다. 고친 뒤 보내세요." if s["by"] == "AI"
              else "아직 없는 상담 정보로 기본 질문을 만들었습니다. 고친 뒤 보내세요.", "ok")
        return redirect(url_for("case_detail", case_id=case_id) + "#talk")

    def _keep_draft(case_id: int, text: str, docs: list[str] | None = None, kind: str = "chat"):
        drafts = session.get("msg_draft") or {}
        drafts[str(case_id)] = {"text": text[:msg_tool.MAX_LEN], "docs": list(docs or [])[:30], "kind": kind}
        session["msg_draft"] = dict(list(drafts.items())[-5:])

    @app.post("/cases/<int:case_id>/<action>")
    @login_required
    def case_action(case_id: int, action: str):
        try:
            row = case_tool.load(g.conn, case_id)
        except case_tool.NotFound:
            abort(404)
        recorder = Actor(Role.SYSTEM, f"admin-entry:{admin.actor_id}")   # 행정사가 대신 기록한 고객·시스템 행위

        def run():
            if action == "intake":
                values = intake_values(service_catalog.get_card(row["service_code"]))
                if not values:
                    raise ValueError("입력한 상담 정보가 없습니다.")
                saved = case_tool.save_intake(g.conn, admin, case_id, values)
                memo = form("memo", False)
                if memo:
                    with g.conn:
                        g.conn.execute("INSERT INTO consultations (case_id, speaker, message, created_at)"
                                       " VALUES (?, 'admin', ?, ?)", (case_id, memo[:2000], now()))
                return saved
            if action == "quote":
                return contract.create_quotation(g.conn, admin, case_id)
            if action == "submit_approval":
                return approval.request_approval(g.conn, admin, case_id, form("summary")[:1000])
            if action == "requote":
                return case_tool.transition(g.conn, admin, case_id, State.CONSULTING, form("note", False) or "견적 다시 하기")
            if action == "contract":
                return contract.generate_contract(g.conn, admin, case_id, office)
            if action == "sign":
                cid = int(form("contract_id"))
                with g.conn:
                    audit_log.record(g.conn, admin, "contract.sign_recorded", f"contract:{cid}",
                                     {"method": form("method", False) or "서면"})
                return contract.sign_contract(g.conn, recorder, cid)
            if action == "payment":
                amount = int(form("amount").replace(",", ""))
                return payment.report_payment(g.conn, recorder, case_id, amount, form("method"),
                                              form("reference", False) or None)
            if action == "confirm":
                return payment.confirm_payment(g.conn, admin, int(form("payment_id")))
            if action == "doc_submit":
                f = request.files.get("file")
                if f is not None and f.filename:
                    return files.store(g.conn, admin, case_id, form("doc_type"), f.filename,
                                       f.read(files.MAX_BYTES + 1))
                return document.submit_document(g.conn, admin, case_id, form("doc_type"))
            if action == "doc_reject":
                r = document.reject_document(g.conn, admin, case_id, form("doc_type"), form("note"))
                if request.form.get("notify"):
                    send_to_client(case_id, msg_tool.request_text(
                        [form("doc_type")], f"제출하신 '{form('doc_type')}' 서류를 다시 올려 주세요. 사유: {form('note')}"),
                        "대화창으로 보완 요청을 보냈습니다.", "request", [form("doc_type")])
                return r
            if action == "file":
                return case_tool.file_case(g.conn, admin, case_id, form("receipt_no"))
            if action == "result":
                return case_tool.record_result(g.conn, admin, case_id, form("result"),
                                               form("permit_until", False) or None)
            if action == "cancel":
                return case_tool.transition(g.conn, admin, case_id, State.CANCELLED, form("note"))
            if action == "note":
                text = form("note")[:2000]
                with g.conn:
                    g.conn.execute("INSERT INTO consultations (case_id, speaker, message, created_at)"
                                   " VALUES (?, 'admin', ?, ?)", (case_id, text, now()))
                    audit_log.record(g.conn, admin, "case.note", f"case:{case_id}")
                return True
            if action == "deadline":
                return schedule.add_deadline(g.conn, admin, row["client_id"], form("kind"), form("due_date"),
                                             case_id, form("note", False) or None)
            abort(404)

        labels = {"intake": "상담 정보를 저장했습니다.", "quote": "견적을 만들었습니다.",
                  "submit_approval": "승인함에 올렸습니다. 승인함에서 수임 여부를 결정하세요.",
                  "requote": "상담중 단계로 되돌렸습니다. 상담 정보를 고친 뒤 견적을 다시 만드세요.",
                  "contract": "계약서를 만들었습니다.", "sign": "서명 완료로 기록했습니다.",
                  "payment": "입금 내역을 기록했습니다. 통장 확인 후 '입금 확인'을 누르세요.",
                  "confirm": "입금을 확인했습니다. 사건번호가 붙고 서류수집 단계로 넘어갑니다.",
                  "doc_submit": "서류를 받음으로 기록했습니다.", "doc_reject": "서류를 반려했습니다.",
                  "file": "접수번호를 기록했습니다.", "result": "결과를 기록했습니다.",
                  "cancel": "사건을 취소했습니다.", "note": "메모를 남겼습니다.", "deadline": "기한을 등록했습니다."}
        if action == "token":
            try:
                code = portal.issue_token(g.conn, admin, row["client_id"])
            except expected as e:
                flash(str(e), "error")
                return redirect(url_for("case_detail", case_id=case_id))
            # 접속 코드는 쿠키(flash)에 넣지 않고 이 응답에서 한 번만 보여 줍니다.
            return case_view(case_id, new_code=code)
        if action not in labels:
            abort(404)
        try:
            act(run, labels[action])
        except ValueError as e:      # int() 변환 오류 등
            flash(str(e), "error")
        return redirect(url_for("case_detail", case_id=case_id) + f"#{action}")

    @app.get("/cases/<int:case_id>/files/<stored>")
    @login_required
    def case_file(case_id: int, stored: str):
        try:
            data, meta = files.open_file(g.conn, admin, case_id, stored)
        except (LookupError, case_tool.NotFound, FileNotFoundError):
            abort(404)
        resp = Response(data, mimetype=meta["content_type"])
        disposition = "attachment" if request.args.get("download") else "inline"
        from urllib.parse import quote
        resp.headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(meta['original_name'] or 'file')}"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.after_request
    def _file_sandbox(resp):
        if request.endpoint == "case_file":
            resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; object-src 'self'"
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        return resp

    # ── 만료일 알림 ───────────────────────────────────────────────────
    @app.get("/reminders")
    @login_required
    def reminder_list():
        made = reminders.make_drafts(g.conn, admin, office=office)
        if made:
            flash(f"새 알림 초안 {made}건을 만들었습니다.", "ok")
        status = request.args.get("status", "draft")
        status = status if status in reminders.STATUS_LABEL else "draft"
        counts = dict(g.conn.execute("SELECT status, COUNT(*) FROM reminders GROUP BY status").fetchall())
        return render_template("admin/reminders.html", items=reminders.listing(g.conn, admin, status),
                               status=status, labels=reminders.STATUS_LABEL, counts=counts)

    @app.post("/reminders/<int:reminder_id>")
    @login_required
    def reminder_action(reminder_id: int):
        action = request.form.get("action", "")
        back = request.form.get("back", "draft")
        if action == "approve":
            act(lambda: reminders.approve(g.conn, admin, reminder_id, request.form.get("body", "")),
                "승인했습니다. 고객 포털에 보이며, '복사'로 문자·카카오톡에 붙여 보낼 수 있습니다.")
            back = "approved"
        elif action == "skip":
            act(lambda: reminders.skip(g.conn, admin, reminder_id), "이 알림은 보내지 않기로 했습니다.")
        elif action == "sent":
            act(lambda: reminders.mark_sent(g.conn, admin, reminder_id, request.form.get("via", "")),
                "보냄으로 기록했습니다.")
        else:
            abort(400)
        return redirect(url_for("reminder_list", status=back if back in reminders.STATUS_LABEL else "draft"))

    # ── 기한 ──────────────────────────────────────────────────────────
    @app.get("/deadlines")
    @login_required
    def deadlines():
        days = request.args.get("days", "180")
        days_i = int(days) if days.isdigit() and 0 < int(days) <= 3650 else 180
        return render_template("admin/deadlines.html", items=schedule.due_within(g.conn, admin, days_i), days=days_i)

    # ── AI 직원 (내부 비서) ───────────────────────────────────────────
    def get_llm():
        if llm_state["llm"] is None and llm_state["error"] is None:
            try:
                if llm_factory is not None:
                    llm_state["llm"] = llm_factory()
                else:
                    from agent.llm import ClaudeLLM
                    llm_state["llm"] = ClaudeLLM()
            except Exception as e:
                llm_state["error"] = f"{type(e).__name__}: {e}"
        return llm_state["llm"]

    def my_bot() -> dict:
        sid = session["sid"]
        entry = bots.pop(sid, None) or {"bot": None, "log": []}
        bots[sid] = entry
        while len(bots) > 20:
            bots.popitem(last=False)
        return entry

    def staff_prefill() -> str:
        try:
            row = case_tool.load(g.conn, int(request.args["case"]))
        except (KeyError, ValueError, case_tool.NotFound):
            return ""
        return (f"사건 ID {row['id']} ({row['request_no']}, {row['service_code']})를 검토해 주세요."
                " 신청 내용과 이전 대화는 get_case_detail 로 확인하고, 새 사건은 만들지 마세요.\n"
                "상담에서 확인한 내용: ")

    @app.route("/assistant", methods=["GET", "POST"])
    @login_required
    def assistant():
        entry = my_bot()
        llm = get_llm()
        staff_system = prompts.get("staff", STAFF_SYSTEM)
        if manual_ai.enabled(llm):
            return assistant_manual(entry, staff_system)
        prefill = ""
        if request.method == "POST":
            if request.form.get("reset"):
                entry.update(bot=None, log=[])
                return redirect(url_for("assistant"))
            text = request.form.get("message", "").strip()[:6000]
            if text and llm is not None:
                if entry["bot"] is None:
                    entry["bot"] = Assistant(g.conn, llm, system=staff_system)
                bot = entry["bot"]
                bot.conn = g.conn
                try:
                    r = bot.ask(text)
                    entry["log"].append({"who": "me", "text": text})
                    entry["log"].append({"who": "ai", "text": r.text, "warnings": r.warnings,
                                         "tools": [{"name": t.name, "error": t.is_error,
                                                    "preview": t.result_preview if t.is_error else ""}
                                                   for t in r.tools]})
                except Exception as e:   # API 오류: 대화 초기화
                    entry["bot"] = None
                    flash(f"AI 호출에 실패했습니다 ({type(e).__name__}). 대화를 새로 시작합니다.", "error")
                return redirect(url_for("assistant") + "#end")
        elif request.args.get("case"):
            prefill = staff_prefill()
        return render_template("admin/assistant.html", log=entry["log"], ai_ready=llm is not None,
                               ai_error=llm_state["error"], prefill=prefill)

    def assistant_manual(entry: dict, staff_system: str):
        """AI 직원 수동 모드: 프롬프트 복사 → 외부 AI 답 붙여넣기 → 도구 실행(행정사 확인) → 결과 복사."""
        ms = entry.get("manual")
        if ms is None:
            ms = entry["manual"] = manual_staff.Session()
        if request.method == "POST":
            action = request.form.get("action", "")
            try:
                if action == "reset":
                    entry["manual"] = manual_staff.Session()
                elif action == "say":
                    ms.say(request.form.get("message", ""))
                elif action == "paste":
                    e = ms.paste(request.form.get("result", ""))
                    audit_log.record(g.conn, admin, "manual.staff_paste", "assistant",
                                     {"calls": [c["name"] for c in e["calls"]], "warnings": len(e["warnings"])})
                    g.conn.commit()
                elif action == "run":
                    ms.run(g.conn)
                    flash("도구를 실행했습니다. 결과를 복사해 외부 AI에 보내세요.", "ok")
                elif action == "skip":
                    ms.skip()
                else:
                    abort(400)
            except ValueError as e:
                flash(str(e), "error")
            return redirect(url_for("assistant") + "#manual")
        unsent = ms.unsent()
        return render_template(
            "admin/assistant_manual.html", ms=ms, unsent=bool(unsent),
            prompt=ms.prompt(staff_system) if unsent else "",
            full_prompt=ms.prompt(staff_system, full=True) if ms.sent_upto and unsent else "",
            prefill=staff_prefill() if request.args.get("case") else "")

    # ── 감사 로그 ─────────────────────────────────────────────────────
    @app.get("/audit")
    @login_required
    def audit():
        rows = [dict(r) for r in g.conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 300")]
        return render_template("admin/audit.html", rows=rows)

    return app
