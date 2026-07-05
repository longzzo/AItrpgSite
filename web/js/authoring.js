// 저작 공방 화면 로직
const SECTION_LABELS = {
  tone: "톤·분위기", geography: "지리", factions: "세력",
  history: "역사", magic: "마법 체계", npcs: "주요 NPC",
};
const SECTION_ORDER = ["tone", "geography", "factions", "history", "magic", "npcs"];

const state = {
  session: null,      // {id, kind, draft, messages}
  activeTab: null,    // world: 섹션명 / rules: "ruleset_md"
  dirty: false,       // 에디터 수정분이 세션 초안에 미반영
  previewMode: false,
};

const $ = (id) => document.getElementById(id);

// --- 세션 ---

async function newSession() {
  const kind = $("new-kind").value;
  const brief = $("new-brief").value.trim();
  const result = await api("/v1/authoring/sessions", { method: "POST", body: { kind, brief } });
  state.session = { id: result.id, kind: result.kind, draft: result.draft, messages: [] };
  state.activeTab = kind === "world" ? "tone" : "ruleset_md";
  appendMsg("user", brief || "(첫 제안 요청)");
  appendMsg("assistant", result.reply);
  renderAll();
  await loadSessionList();
  toast("새 저작 세션이 시작됐습니다");
}

async function openSession(id) {
  const s = await api(`/v1/authoring/sessions/${id}`);
  state.session = { id: s.id, kind: s.kind, draft: s.draft, messages: s.messages };
  state.activeTab = s.kind === "world" ? "tone" : "ruleset_md";
  $("chat-log").innerHTML = "";
  for (const m of s.messages) appendMsg(m.role, m.content);
  renderAll();
}

async function loadSessionList() {
  const sessions = await api("/v1/authoring/sessions");
  const sel = $("session-list");
  sel.innerHTML = '<option value="">— 세션 불러오기 —</option>';
  for (const s of sessions) {
    const opt = document.createElement("option");
    opt.value = s.id;
    opt.textContent = `#${s.id} ${s.kind === "world" ? "세계관" : "룰북"} · ${s.status === "saved" ? "저장됨" : "작업 중"}`;
    sel.appendChild(opt);
  }
  if (state.session) sel.value = state.session.id;
}

// --- 채팅 ---

function appendMsg(role, content) {
  const log = $("chat-log");
  const hint = log.querySelector(".empty-hint");
  if (hint) hint.remove();
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = content;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

async function sendMessage() {
  if (!requireSession()) return;
  const text = $("chat-text").value.trim();
  if (!text) return;
  await flushDraftIfDirty();
  $("chat-text").value = "";
  appendMsg("user", text);
  const result = await api(`/v1/authoring/sessions/${state.session.id}/chat`, {
    method: "POST", body: { message: text },
  });
  state.session.draft = result.draft;
  appendMsg("assistant", result.reply);
  renderDoc();
}

// --- 문서 편집 ---

function renderTabs() {
  const tabs = $("tabs");
  tabs.innerHTML = "";
  if (!state.session) return;
  if (state.session.kind === "world") {
    for (const name of SECTION_ORDER) {
      const btn = document.createElement("button");
      btn.className = "tab" + (state.activeTab === name ? " active" : "");
      const filled = (state.session.draft.sections?.[name] || "").trim();
      btn.innerHTML = SECTION_LABELS[name] + (filled ? "" : ' <span class="dot">·</span>');
      btn.onclick = () => { flushEditorToLocal(); state.activeTab = name; renderDoc(); };
      tabs.appendChild(btn);
    }
  } else {
    const btn = document.createElement("button");
    btn.className = "tab active";
    btn.textContent = "ruleset.md";
    tabs.appendChild(btn);
  }
}

function currentText() {
  if (!state.session) return "";
  if (state.session.kind === "world") {
    return state.session.draft.sections?.[state.activeTab] || "";
  }
  return state.session.draft.ruleset_md || "";
}

function flushEditorToLocal() {
  if (!state.session) return;
  const text = $("editor").value;
  if (state.session.kind === "world") {
    state.session.draft.sections = state.session.draft.sections || {};
    if (state.session.draft.sections[state.activeTab] !== text) {
      state.session.draft.sections[state.activeTab] = text;
      state.dirty = true;
    }
  } else if (state.session.draft.ruleset_md !== text) {
    state.session.draft.ruleset_md = text;
    state.dirty = true;
  }
}

async function flushDraftIfDirty() {
  flushEditorToLocal();
  if (!state.dirty || !state.session) return;
  const body = state.session.kind === "world"
    ? { draft: { sections: state.session.draft.sections } }
    : { draft: { ruleset_md: state.session.draft.ruleset_md } };
  await api(`/v1/authoring/sessions/${state.session.id}/draft`, { method: "PUT", body });
  state.dirty = false;
}

function renderDoc() {
  renderTabs();
  $("editor").value = currentText();
  if (state.previewMode) $("preview").innerHTML = renderMarkdown(currentText());
}

function renderAll() {
  $("session-label").textContent = state.session
    ? ` — #${state.session.id} (${state.session.kind === "world" ? "세계관" : "룰북"})`
    : "";
  $("warnings").innerHTML = "";
  renderDoc();
}

// --- 정합성 / 저장 / import ---

async function runConsistency() {
  if (!requireSession()) return;
  await flushDraftIfDirty();
  const result = await api(`/v1/authoring/consistency?session_id=${state.session.id}`, { method: "POST" });
  const box = $("warnings");
  if (!result.warnings.length) {
    box.innerHTML = '<div class="warn-empty">✓ 세계관과 룰 사이의 모순을 찾지 못했습니다.</div>';
    return;
  }
  box.innerHTML = result.warnings.map((w) => `
    <div class="warn-item ${w.severity}">
      <span class="sev">[${w.severity}]</span>${escapeHtml(w.topic || "")} — ${escapeHtml(w.description || "")}
      <span class="sugg">제안: ${escapeHtml(w.suggestion || "")}</span>
    </div>`).join("");
}

async function saveFinal() {
  if (!requireSession()) return;
  await flushDraftIfDirty();
  const result = await api(`/v1/authoring/sessions/${state.session.id}/save`, { method: "POST" });
  if (result.saved === "world") {
    toast(`세계관 저장 완료 — 파일 ${result.files.length}개, 색인 ${result.rag.chunks}청크`);
  } else {
    toast(`룰북 저장·적용 완료 (백업: ${result.backup ? "생성됨" : "없음"})`);
  }
  await loadSessionList();
}

function importDocument() {
  $("import-file").click();
}

async function onImportFile(file) {
  const content = await file.text();
  const suggested = file.name.replace(/\.(md|txt)$/i, "").toLowerCase().replace(/[^a-z0-9_-]/g, "_") || "imported";
  const category = prompt("저장할 카테고리 (소문자/숫자/_/-):", suggested);
  if (!category) return;
  const result = await api("/v1/authoring/import", { method: "POST", body: { category, content } });
  toast(`가져오기 완료: ${result.imported.split(/[\\/]/).pop()} (색인 ${result.rag.chunks}청크)`);
}

// --- 헬퍼 ---

function requireSession() {
  if (!state.session) { toast("먼저 저작 세션을 시작하세요", true); return false; }
  return true;
}
function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function wireButton(id, handler) {
  $(id).addEventListener("click", () =>
    busy($(id), handler).catch((e) => toast(e.message, true))
  );
}

// --- 이벤트 바인딩 ---

wireButton("btn-new", newSession);
wireButton("btn-send", sendMessage);
wireButton("btn-check", runConsistency);
wireButton("btn-save", saveFinal);
wireButton("btn-apply", async () => { await flushDraftIfDirty(); toast("편집 내용을 초안에 반영했습니다"); });
$("btn-import").addEventListener("click", importDocument);
$("import-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (f) onImportFile(f).catch((err) => toast(err.message, true));
});
$("btn-preview").addEventListener("click", () => {
  state.previewMode = !state.previewMode;
  flushEditorToLocal();
  $("editor").style.display = state.previewMode ? "none" : "";
  $("preview").style.display = state.previewMode ? "" : "none";
  $("btn-preview").textContent = state.previewMode ? "편집" : "프리뷰";
  renderDoc();
});
$("editor").addEventListener("input", () => { state.dirty = true; });
$("chat-text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("btn-send").click();
});
$("session-list").addEventListener("change", (e) => {
  if (e.target.value) openSession(Number(e.target.value)).catch((err) => toast(err.message, true));
});

loadSessionList().catch(() => toast("서버에 연결할 수 없습니다", true));
