// 인증 가드 + 상단바 사용자 표시. 보호 페이지(index/authoring/play)에서 로드한다.
// 로그인 안 되어 있으면 /login.html 로 보낸다. 인증이 꺼져 있으면 통과.
(async function authGuard() {
  try {
    const resp = await fetch("/v1/auth/me");
    if (resp.status === 401) {
      location.href = "/login.html?next=" + encodeURIComponent(location.pathname);
      return;
    }
    const data = await resp.json();
    if (data.enabled && data.user) {
      window.__user = data.user;
      injectUserChip(data.user);
    }
  } catch (e) {
    // 서버 연결 불가 — 페이지는 그대로 두고 조용히 통과 (개별 API 호출에서 에러 표시됨)
  }
})();

function injectUserChip(user) {
  const nav = document.querySelector(".topbar nav");
  if (!nav) return;
  const chip = document.createElement("span");
  chip.style.cssText = "margin-left:18px;color:var(--ink-dim);font-size:.85rem";
  chip.innerHTML = `<b style="color:var(--gold-bright)">${escapeHtmlA(user.display_name)}</b>` +
    (user.is_admin ? " · 관리자" : "") +
    ` · <a href="#" id="logout-link">로그아웃</a>`;
  nav.appendChild(chip);
  document.getElementById("logout-link").addEventListener("click", async (e) => {
    e.preventDefault();
    await fetch("/v1/auth/logout", { method: "POST" });
    location.href = "/login.html";
  });
}

function escapeHtmlA(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
