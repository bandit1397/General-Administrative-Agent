// 알림 '복사' 버튼: 안내문을 클립보드에 넣습니다.
document.querySelectorAll("button.copy").forEach((b) => {
  b.addEventListener("click", async () => {
    const el = document.getElementById(b.dataset.target);
    if (!el) return;
    try {
      await navigator.clipboard.writeText(el.value);
    } catch (e) {
      el.select();
      document.execCommand("copy");
    }
    const old = b.textContent;
    b.textContent = "복사됨 ✓";
    setTimeout(() => { b.textContent = old; }, 2000);
  });
});

// 서류 인쇄 버튼
document.querySelectorAll("button.print").forEach((b) => b.addEventListener("click", () => window.print()));

// 사건 대화창: 새 메시지를 20초마다 불러옵니다(창이 보일 때만). 바뀐 것이 있을 때만 다시 그립니다.
(() => {
  const box = document.querySelector(".thread[data-poll]");
  if (!box) return;
  const note = document.querySelector(".poll-note");
  let last = null;
  let timer = null;
  const atBottom = () => box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.scrollTop = box.scrollHeight;
  async function poll() {
    if (document.hidden) return;
    try {
      const res = await fetch(box.dataset.poll, { credentials: "same-origin", cache: "no-store", headers: { "X-Poll": "1" } });
      if (res.redirected || !res.ok) {           // 로그인이 풀렸거나 사건이 없음: 멈춤
        clearInterval(timer);
        if (note) note.textContent = "자동 불러오기를 멈췄습니다. 새로고침해 주세요.";
        return;
      }
      const html = await res.text();
      if (last !== null && html !== last) {
        const stick = atBottom();
        box.innerHTML = html;
        if (stick) box.scrollTop = box.scrollHeight;
        if (note) note.textContent = "방금 새로 불러왔습니다 (" + new Date().toLocaleTimeString("ko-KR") + ").";
      }
      last = html;
    } catch (e) {
      if (note) note.textContent = "연결이 끊겨 잠시 뒤 다시 시도합니다.";
    }
  }
  poll();
  timer = setInterval(poll, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
})();

// 오늘 할 일: 30초마다 새로 불러옵니다(창이 보일 때만, 바뀐 것이 있을 때만 다시 그림).
// 자동 불러오기는 '사용 중'으로 치지 않으므로 자리를 비우면 원래대로 자동 로그아웃됩니다.
(() => {
  const live = document.getElementById("live");
  if (!live || !live.dataset.live) return;
  const note = document.querySelector(".poll-note");
  let last = null;
  let timer = null;
  async function refresh() {
    if (document.hidden) return;
    try {
      const res = await fetch(live.dataset.live, { credentials: "same-origin", cache: "no-store", headers: { "X-Poll": "1" } });
      if (res.redirected || !res.ok) {
        clearInterval(timer);
        if (note) note.textContent = "자동 새로고침을 멈췄습니다(로그인이 풀렸을 수 있음). 새로고침해 주세요.";
        return;
      }
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const fresh = doc.getElementById("live");
      if (!fresh) return;
      const html = fresh.innerHTML;
      if (last !== null && html !== last) {
        live.innerHTML = html;
        if (note) note.textContent = "방금 새로 불러왔습니다 (" + new Date().toLocaleTimeString("ko-KR") + ").";
      }
      last = html;
    } catch (e) {
      if (note) note.textContent = "연결이 끊겨 잠시 뒤 다시 시도합니다.";
    }
  }
  refresh();
  timer = setInterval(refresh, 30000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
})();
