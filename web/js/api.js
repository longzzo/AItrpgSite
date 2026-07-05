// fetch 래퍼: JSON 처리 + 에러 detail 추출 + 토스트/로딩 헬퍼
async function api(path, opts = {}) {
  const init = {
    method: opts.method || "GET",
    headers: { "Content-Type": "application/json" },
  };
  if (opts.body !== undefined) init.body = JSON.stringify(opts.body);
  let resp;
  try {
    resp = await fetch(path, init);
  } catch (e) {
    throw new Error("서버에 연결할 수 없습니다");
  }
  let data = null;
  try { data = await resp.json(); } catch (_) {}
  if (!resp.ok) {
    const detail = data && (data.detail || data.message);
    throw new Error(typeof detail === "string" ? detail : `요청 실패 (HTTP ${resp.status})`);
  }
  return data;
}

let _toastTimer = null;
function toast(message, isError = false) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = message;
  el.className = isError ? "show error" : "show";
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { el.className = ""; }, isError ? 5000 : 2600);
}

// 버튼을 로딩 상태로 감싸는 헬퍼: busy(btn, async fn)
async function busy(btn, fn) {
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> ' + btn.dataset.busyLabel || original;
  try {
    return await fn();
  } finally {
    btn.disabled = false;
    btn.innerHTML = original;
  }
}
