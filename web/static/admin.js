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
