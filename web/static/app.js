{
  const S = JSON.parse(document.getElementById("i18n").textContent);
  const $ = (id) => document.getElementById(id);

  async function api(path, data) {
    const opts = data === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(data),
    };
    const res = await fetch(path, opts);
    let json = {};
    try { json = await res.json(); } catch (e) { json = {}; }
    return { ok: res.ok, status: res.status, json };
  }

  // AI 답변 표시: 모두 텍스트로 넣고, **굵게** 만 안전하게 처리합니다.
  function addMsg(text, cls) {
    const el = document.createElement("div");
    el.className = "msg " + cls;
    String(text).split(/(\*\*[^*]+\*\*)/g).forEach((part) => {
      if (/^\*\*[^*]+\*\*$/.test(part)) {
        const b = document.createElement("strong");
        b.textContent = part.slice(2, -2);
        el.appendChild(b);
      } else {
        el.appendChild(document.createTextNode(part));
      }
    });
    $("log").appendChild(el);
    $("log").scrollTop = $("log").scrollHeight;
    return el;
  }

  // 안내 확인 → 상담 시작
  $("ack").addEventListener("change", (e) => { $("start").disabled = !e.target.checked; });
  $("start").addEventListener("click", async () => {
    const r = await api("/api/start", { ack: true });
    if (r.ok) {
      $("notice").hidden = true;
      $("chat").hidden = false;
      $("q").focus();
    }
  });

  // 질문 보내기
  let busy = false;
  $("ask").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("q").value.trim();
    if (!q || busy) return;
    busy = true;
    $("send").disabled = true;
    addMsg(q, "me");
    $("q").value = "";
    const wait = addMsg("…", "ai wait");
    try {
      const r = await api("/api/chat", { message: q });
      wait.remove();
      if (r.ok) addMsg(r.json.reply, "ai");
      else addMsg(r.json.error || S.err_generic, "err");
    } catch (err) {
      wait.remove();
      addMsg(S.err_generic, "err");
    } finally {
      busy = false;
      $("send").disabled = false;
      $("q").focus();
    }
  });
  $("q").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $("ask").requestSubmit();
    }
  });

  // 대화상자
  document.querySelectorAll("dialog .close").forEach((b) =>
    b.addEventListener("click", () => b.closest("dialog").close()));

  async function loadServices() {
    if ($("service").options.length) return;
    const r = await api("/api/services");
    (r.json.services || []).forEach((s) => {
      const o = document.createElement("option");
      o.value = s.code;
      o.textContent = document.documentElement.lang === "ko" ? s.name_ko : `${s.name_en} (${s.name_ko})`;
      $("service").appendChild(o);
    });
  }

  $("open-apply").addEventListener("click", async () => {
    await loadServices();
    $("apply-error").hidden = true;
    $("apply").showModal();
  });

  $("apply-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const r = await api("/api/inquiry", {
      name: f.name.value, phone: f.phone.value, email: f.email.value, nationality: f.nationality.value,
      service_code: f.service_code.value, message: f.message.value, consent: f.consent.checked,
    });
    if (!r.ok) {
      $("apply-error").textContent = r.json.error || S.err_input;
      $("apply-error").hidden = false;
      return;
    }
    $("apply").close();
    f.reset();
    $("done-req").textContent = r.json.request_no;
    $("done-code").textContent = r.json.access_code;
    $("done").showModal();
    setLoggedIn(true);
    showCases();
  });

  $("open-login").addEventListener("click", () => { $("login-error").hidden = true; $("login").showModal(); });
  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await api("/api/login", { code: e.target.code.value });
    if (!r.ok) {
      $("login-error").textContent = r.json.error || S.login_fail;
      $("login-error").hidden = false;
      return;
    }
    $("login").close();
    e.target.reset();
    setLoggedIn(true);
    renderCases(r.json.cases, r.json.notices);
    if (!$("chat").hidden) addMsg(S.logged_in, "ai");
  });

  $("logout").addEventListener("click", async () => {
    await api("/api/logout", {});
    setLoggedIn(false);
    $("cases").hidden = true;
  });

  function setLoggedIn(v) {
    $("open-login").hidden = v;
    $("logout").hidden = !v;
  }

  async function showCases() {
    const r = await api("/api/my-cases");
    if (r.ok) renderCases(r.json.cases, r.json.notices);
  }

  let lastData = null;   // 마지막으로 그린 내 사건 (자동 불러오기에서 바뀐 것이 있는지 비교)
  let working = 0;       // 보내는 중·올리는 중에는 자동 불러오기를 쉽니다

  function renderCases(cases, notices) {
    const box = $("cases");
    lastData = JSON.stringify({ cases, notices });
    // 다시 그려도 쓰던 글과 입력 위치는 그대로 둡니다.
    const drafts = {};
    box.querySelectorAll("textarea[data-case]").forEach((t) => { if (t.value) drafts[t.dataset.case] = t.value; });
    const focused = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.case : null;
    box.replaceChildren();
    (notices || []).forEach((n) => {
      const div = document.createElement("div");
      div.className = "notice-msg";
      div.setAttribute("role", "status");
      const t = document.createElement("b");
      t.textContent = S.notice_label;
      const p = document.createElement("p");
      p.textContent = n.body;
      div.append(t, p);
      box.appendChild(div);
    });
    const h = document.createElement("h2");
    h.textContent = S.my_cases;
    box.appendChild(h);
    if (!cases || !cases.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = S.no_cases;
      box.appendChild(p);
    }
    (cases || []).forEach((c) => {
      const div = document.createElement("div");
      div.className = "case";
      const b = document.createElement("b");
      b.textContent = `${c.request_no}${c.case_no ? " · " + c.case_no : ""} — ${c.service}`;
      const st = document.createElement("span");
      st.className = "state";
      st.textContent = c.state;
      const ol = document.createElement("ol");
      c.timeline.forEach((t) => {
        const li = document.createElement("li");
        li.textContent = `${t.at} ${t.state}`;
        ol.appendChild(li);
      });
      div.append(b, st);
      if (c.unread) {
        const n = document.createElement("span");
        n.className = "badge";
        n.textContent = `${S.talk_new} ${c.unread}`;
        div.appendChild(n);
      }
      div.appendChild(ol);
      if (c.docs) div.appendChild(renderDocs(c));
      div.appendChild(renderTalk(c));
      box.appendChild(div);
    });
    box.hidden = false;
    box.querySelectorAll("textarea[data-case]").forEach((t) => {
      if (drafts[t.dataset.case]) t.value = drafts[t.dataset.case];
      if (focused && t.dataset.case === focused) {
        t.focus();
        t.setSelectionRange(t.value.length, t.value.length);
      }
    });
  }

  function renderTalk(c) {
    const wrap = document.createElement("div");
    wrap.className = "talk";
    const h = document.createElement("h3");
    h.textContent = S.talk_title;
    wrap.appendChild(h);
    const list = document.createElement("div");
    list.className = "thread";
    if (!c.talk.length) {
      const p = document.createElement("p");
      p.className = "muted small";
      p.textContent = S.talk_empty;
      list.appendChild(p);
    }
    c.talk.forEach((m) => {
      const b = document.createElement("div");
      b.className = "bubble " + (m.mine ? "me" : "them");
      const who = document.createElement("div");
      who.className = "who";
      who.textContent = `${m.mine ? S.talk_me : S.talk_office} · ${m.at}`;
      const p = document.createElement("p");
      p.textContent = m.text;
      b.append(who, p);
      if (m.original) {
        const o = document.createElement("p");
        o.className = "orig";
        o.textContent = `${S.talk_orig}: ${m.original}`;
        b.appendChild(o);
      }
      if (m.docs && m.docs.length) b.appendChild(renderReqDocs(c, m));
      list.appendChild(b);
    });
    wrap.appendChild(list);
    if (c.can_talk) {
      const form = document.createElement("form");
      form.className = "talk-form";
      const ta = document.createElement("textarea");
      ta.rows = 3;
      ta.maxLength = 2000;
      ta.required = true;
      ta.placeholder = S.talk_ph;
      ta.dataset.case = String(c.case_id);
      const btn = document.createElement("button");
      btn.textContent = S.talk_send;
      form.append(ta, btn);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        btn.disabled = true;
        working++;
        const r = await api("/api/messages", { case_id: c.case_id, text: ta.value });
        working--;
        btn.disabled = false;
        if (r.ok) {
          ta.value = "";
          renderCases(r.json.cases, r.json.notices);
        }
        else alertBox(r.json.error || S.err_message, form);
      });
      wrap.appendChild(form);
    }
    setTimeout(() => { list.scrollTop = list.scrollHeight; }, 0);
    return wrap;
  }

  // 행정사가 요청·안내한 서류: 메시지 안에서 바로 올리기
  function renderReqDocs(c, m) {
    const box = document.createElement("div");
    box.className = "req-docs";
    const t = document.createElement("div");
    t.className = "who";
    t.textContent = m.kind === "request" ? S.talk_req : S.talk_guide;
    box.appendChild(t);
    m.docs.forEach((d) => {
      const row = document.createElement("div");
      row.className = "doc " + d.status;
      const name = document.createElement("span");
      name.className = "doc-name";
      name.textContent = d.label || d.doc_type;
      const st = document.createElement("span");
      st.className = "doc-state";
      st.textContent = DOC_LABEL[d.status] || d.status;
      row.append(name, st);
      if (c.can_upload && d.status !== "accepted") {
        const label = document.createElement("label");
        label.className = "upload";
        const input = document.createElement("input");
        input.type = "file";
        input.accept = "application/pdf,image/jpeg,image/png";
        const span = document.createElement("span");
        span.textContent = S.upload;
        label.append(input, span);
        input.addEventListener("change", () => uploadDoc(c.case_id, d.doc_type, d.label || d.doc_type, input, label, row));
        row.appendChild(label);
      }
      box.appendChild(row);
    });
    if (!c.can_upload && m.docs.some((d) => d.status !== "accepted" && d.status !== "submitted")) {
      const p = document.createElement("p");
      p.className = "muted small";
      p.textContent = S.upload_later;
      box.appendChild(p);
    }
    return box;
  }

  const DOC_LABEL = { "미제출": S.doc_missing, submitted: S.doc_submitted, accepted: S.doc_accepted,
                      rejected: S.doc_rejected };

  function renderDocs(c) {
    const wrap = document.createElement("div");
    wrap.className = "docs";
    const h = document.createElement("h3");
    h.textContent = S.docs_title;
    wrap.appendChild(h);
    if (c.can_upload) {
      const hint = document.createElement("p");
      hint.className = "muted small";
      hint.textContent = S.file_hint;
      wrap.appendChild(hint);
    }
    c.docs.forEach((d) => {
      const row = document.createElement("div");
      row.className = "doc " + d.status;
      const name = document.createElement("span");
      name.className = "doc-name";
      name.textContent = d.label || d.doc_type;
      const st = document.createElement("span");
      st.className = "doc-state";
      st.textContent = (DOC_LABEL[d.status] || d.status) + (d.note ? ` — ${d.note}` : "")
        + (d.file && d.status !== "rejected" ? ` · ${d.file}` : "");
      row.append(name, st);
      if (c.can_upload && d.status !== "accepted") {
        const label = document.createElement("label");
        label.className = "upload";
        const input = document.createElement("input");
        input.type = "file";
        input.accept = "application/pdf,image/jpeg,image/png";
        const span = document.createElement("span");
        span.textContent = S.upload;
        label.append(input, span);
        input.addEventListener("change", () => uploadDoc(c.case_id, d.doc_type, d.label || d.doc_type, input, label, row));
        row.appendChild(label);
      }
      wrap.appendChild(row);
    });
    return wrap;
  }

  async function uploadDoc(caseId, docType, docLabel, input, label, row) {
    const file = input.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("case_id", caseId);
    fd.append("doc_type", docType);
    fd.append("file", file);
    label.classList.add("busy");
    working++;
    try {
      const res = await fetch("/api/upload", { method: "POST", headers: { "X-Requested-With": "fetch" }, body: fd });
      let json = {};
      try { json = await res.json(); } catch (e) { json = {}; }
      if (res.ok) {
        renderCases(json.cases, json.notices);
        if (!$("chat").hidden) addMsg(`${S.upload_ok} (${docLabel})`, "ai");
      } else {
        alertBox(json.error || S.err_file, row);
      }
    } catch (e) {
      alertBox(S.err_generic, row);
    } finally {
      working--;
      label.classList.remove("busy");
      input.value = "";
    }
  }

  function alertBox(text, row) {
    const p = document.createElement("p");
    p.className = "error doc-error";
    p.setAttribute("role", "alert");
    p.textContent = text;
    if (row) row.appendChild(p); else $("cases").prepend(p);
    setTimeout(() => p.remove(), 8000);
  }

  if (!$("logout").hidden) showCases();

  // 내 사건·대화: 로그인해 있으면 20초마다 새 메시지를 불러옵니다(창이 보일 때만, 바뀐 것이 있을 때만 다시 그림).
  async function pollCases() {
    if (document.hidden || working || $("logout").hidden || $("cases").hidden) return;
    let r;
    try { r = await api("/api/my-cases"); } catch (e) { return; }
    if (r.status === 401) {          // 로그인이 풀림
      setLoggedIn(false);
      $("cases").hidden = true;
      return;
    }
    if (!r.ok || working) return;
    if (JSON.stringify({ cases: r.json.cases, notices: r.json.notices }) !== lastData) {
      renderCases(r.json.cases, r.json.notices);
    }
  }
  setInterval(pollCases, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pollCases(); });
}
