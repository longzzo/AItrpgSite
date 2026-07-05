// 플레이 화면: 로비 + 캐릭터 생성 + WebSocket 멀티플레이 게임
const $ = (id) => document.getElementById(id);
const STANDARD_ARRAY = [15, 14, 13, 12, 10, 8];
const ABILITIES = ["STR", "DEX", "CON", "INT", "WIS", "CHA"];
const ABILITY_KO = { STR: "힘", DEX: "민첩", CON: "체력", INT: "지능", WIS: "지혜", CHA: "매력" };

const S = {
  campaigns: [],
  selectedCampaign: null,
  selectedChar: null,       // 방 만들기용
  joinChar: null,           // 참가용
  joinInfo: null,
  ws: null,
  me: null,                 // {character_id, player_name, client_token}
  roomCode: null,
  sessionId: null,
  party: [],
  combat: {},
  entities: [],
  streamEntry: null,
  streamText: "",
  reconnectTimer: null,
};

// ================= 로비 =================

async function loadCampaigns() {
  try {
    S.campaigns = await api("/v1/campaigns");
  } catch (e) { S.campaigns = []; }
  const sel = $("camp-select");
  sel.innerHTML = S.campaigns.length
    ? S.campaigns.map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join("")
    : '<option value="">— 캠페인이 없습니다. 새로 만드세요 —</option>';
  if (S.campaigns.length) {
    S.selectedCampaign = Number(sel.value);
    await loadCharacters();
  }
}

async function loadCharacters() {
  const box = $("char-list");
  if (!S.selectedCampaign) { box.innerHTML = '<div class="muted">캠페인을 선택하세요</div>'; return; }
  const chars = await api(`/v1/campaigns/${S.selectedCampaign}/characters`);
  if (!chars.length) { box.innerHTML = '<div class="muted">캐릭터가 없습니다. 아래에서 만드세요.</div>'; }
  else {
    box.innerHTML = chars.map((c) => charCardHTML(c) ).join("");
    box.querySelectorAll(".char-card").forEach((el) => {
      el.onclick = () => {
        box.querySelectorAll(".char-card").forEach((e) => e.classList.remove("selected"));
        el.classList.add("selected");
        S.selectedChar = Number(el.dataset.id);
        $("btn-create-room").disabled = false;
      };
      const del = el.querySelector(".char-del");
      if (del) del.onclick = async (e) => {
        e.stopPropagation();
        if (!confirm(`'${del.dataset.name}' 캐릭터를 삭제할까요?`)) return;
        try { await api(`/v1/characters/${el.dataset.id}`, { method: "DELETE" }); toast("삭제됨"); loadCharacters(); }
        catch (err) { toast(err.message, true); }
      };
    });
  }
  S.selectedChar = null;
  $("btn-create-room").disabled = true;
}

function charCardHTML(c) {
  const race = c.race && c.race !== "human" ? escapeHtml(c.race) + " " : "";
  return `<div class="char-card" data-id="${c.id}">
    <span class="cc-name">${escapeHtml(c.name)}</span>
    <span class="cc-meta">Lv${c.level} · ${race}${escapeHtml(c.class_name)} · HP ${c.hp}/${c.max_hp} · AC ${c.ac}</span>
    <button class="char-del" data-name="${escapeHtml(c.name)}" title="삭제">×</button>
  </div>`;
}

async function createRoom() {
  if (!S.selectedChar) return toast("캐릭터를 선택하세요", true);
  const room = await api("/v1/rooms", {
    method: "POST", body: { campaign_id: S.selectedCampaign, character_id: S.selectedChar },
  });
  enterGame(room.room_code, S.selectedChar, null);
}

// 방 참가
async function checkJoinCode() {
  const code = $("join-code").value.trim().toUpperCase();
  $("btn-join-room").disabled = true;
  S.joinChar = null;
  if (code.length !== 6) { $("join-info").textContent = ""; $("join-char-list").innerHTML = '<div class="muted">코드를 먼저 입력하세요</div>'; return; }
  try {
    const info = await api(`/v1/rooms/${code}`);
    S.joinInfo = info;
    $("join-info").textContent = `✓ "${info.campaign_name}" — 파티 ${info.party.length}명`;
    const chars = await api(`/v1/campaigns/${info.campaign_id}/characters`);
    const taken = new Set(info.party.map((p) => p.character_id));
    const box = $("join-char-list");
    box.innerHTML = chars.map((c) => {
      const isTaken = taken.has(c.id);
      return `<div class="char-card ${isTaken ? 'muted' : ''}" data-jid="${c.id}" ${isTaken ? 'style="opacity:.5;cursor:not-allowed"' : ''}>
        <span class="cc-name">${escapeHtml(c.name)}</span>
        <span class="cc-meta">${isTaken ? '참가중' : `Lv${c.level} · ${escapeHtml(c.class_name)}`}</span></div>`;
    }).join("") || '<div class="muted">이 캠페인에 캐릭터가 없습니다</div>';
    box.querySelectorAll(".char-card[data-jid]").forEach((el) => {
      if (el.getAttribute("style")) return;
      el.onclick = () => {
        box.querySelectorAll(".char-card").forEach((e) => e.classList.remove("selected"));
        el.classList.add("selected");
        S.joinChar = Number(el.dataset.jid);
        $("btn-join-room").disabled = false;
      };
    });
  } catch (e) {
    $("join-info").textContent = "✗ " + e.message;
    $("join-char-list").innerHTML = "";
  }
}

function joinRoom() {
  if (!S.joinChar) return toast("참가할 캐릭터를 선택하세요", true);
  enterGame($("join-code").value.trim().toUpperCase(), S.joinChar, null);
}

// ================= 캐릭터 생성 =================

function openCharModal() {
  if (!S.selectedCampaign) return toast("먼저 캠페인을 선택하거나 만드세요", true);
  $("cc-name").value = "";
  const rows = $("cc-ability-rows");
  rows.innerHTML = ABILITIES.map((ab) => `
    <div class="cc-ability-row">
      <span class="lbl">${ab}</span><span class="muted">${ABILITY_KO[ab]}</span>
      <select data-ab="${ab}">${STANDARD_ARRAY.map((v) => `<option value="${v}">${v}</option>`).join("")}</select>
      <span class="mod" id="mod-${ab}"></span>
    </div>`).join("");
  // 기본 배정: 표준 배열을 순서대로
  rows.querySelectorAll("select").forEach((sel, i) => { sel.value = STANDARD_ARRAY[i]; sel.onchange = updateCCBudget; });
  updateCCBudget();
  $("char-modal").hidden = false;
}

function updateCCBudget() {
  // 표준 배열 규칙: 각 값을 정확히 한 번씩 써야 함. 남은(미사용) 값 표시.
  const used = [...$("cc-ability-rows").querySelectorAll("select")].map((s) => Number(s.value));
  const pool = [...STANDARD_ARRAY];
  const leftover = [];
  for (const v of pool) {
    const idx = used.indexOf(v);
    if (idx >= 0) used.splice(idx, 1); else leftover.push(v);
  }
  $("cc-remaining").textContent = leftover.length ? leftover.join(", ") : "없음 (완료)";
  $("cc-remaining").style.color = leftover.length ? "var(--danger)" : "var(--ok)";
  ABILITIES.forEach((ab) => {
    const val = Number($("cc-ability-rows").querySelector(`[data-ab="${ab}"]`).value);
    const mod = Math.floor((val - 10) / 2);
    $(`mod-${ab}`).textContent = `수정치 ${mod >= 0 ? "+" : ""}${mod}`;
  });
}

async function createCharacter() {
  const name = $("cc-name").value.trim();
  if (!name) return toast("이름을 입력하세요", true);
  const abilities = {};
  ABILITIES.forEach((ab) => { abilities[ab] = Number($("cc-ability-rows").querySelector(`[data-ab="${ab}"]`).value); });
  const counts = {};
  Object.values(abilities).forEach((v) => (counts[v] = (counts[v] || 0) + 1));
  const valid = STANDARD_ARRAY.every((v) => counts[v] === 1) && Object.keys(counts).length === 6;
  if (!valid) return toast("표준 배열의 여섯 값을 각각 하나씩 배정하세요", true);
  await api("/v1/characters", {
    method: "POST",
    body: { campaign_id: S.selectedCampaign, name, class_name: $("cc-class").value, race: $("cc-race").value, abilities, armor_bonus: 2 },
  });
  $("char-modal").hidden = true;
  toast(`${name} 생성 완료`);
  await loadCharacters();
}

async function newCampaign() {
  const name = prompt("새 캠페인 이름:");
  if (!name || !name.trim()) return;
  const r = await api("/v1/campaigns", { method: "POST", body: { name: name.trim() } });
  await loadCampaigns();
  $("camp-select").value = r.id;
  S.selectedCampaign = r.id;
  await loadCharacters();
}

// ================= 게임 (WebSocket) =================

function enterGame(roomCode, characterId, clientToken) {
  S.roomCode = roomCode;
  S.pendingChar = characterId;
  $("view-lobby").hidden = true;
  $("view-game").hidden = false;
  $("g-room-code").textContent = roomCode;
  $("narration-log").innerHTML = "";
  connectWS(characterId, clientToken || loadToken(roomCode));
}

function connectWS(characterId, clientToken) {
  setConn("wait", "연결 중…");
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/rooms/${S.roomCode}`);
  S.ws = ws;
  ws.onopen = () => {
    const myName = (window.__user && window.__user.display_name) || localStorage.getItem("playerName") || "모험가";
    const join = { type: "join", player_name: myName };
    if (clientToken) join.client_token = clientToken;
    else join.character_id = characterId;
    ws.send(JSON.stringify(join));
  };
  ws.onmessage = (ev) => handleMessage(JSON.parse(ev.data));
  ws.onclose = () => {
    setConn("bad", "연결 끊김 — 재접속 중…");
    if (!S.leaving) scheduleReconnect();
  };
  ws.onerror = () => setConn("bad", "연결 오류");
}

function scheduleReconnect() {
  clearTimeout(S.reconnectTimer);
  S.reconnectTimer = setTimeout(() => {
    if (S.me) connectWS(S.me.character_id, S.me.client_token);
  }, 2000);
}

function handleMessage(msg) {
  switch (msg.type) {
    case "joined": onJoined(msg); break;
    case "party_update": S.party = msg.party; renderParty(); break;
    case "turn_started": onTurnStarted(msg); break;
    case "turn_progress": setTurnHint(progressLabel(msg.stage)); break;
    case "narration_token": onNarrationToken(msg); break;
    case "turn_result": onTurnResult(msg); break;
    case "combat_state": S.combat = msg.combat; renderParty(); renderCombatBadge(); break;
    case "image_status": onImageStatus(msg.image); break;
    case "chat": onChat(msg); break;
    case "encounter": onEncounter(msg); break;
    case "rolled_back": onRolledBack(msg); break;
    case "error": toast(msg.message, true); setTurnHint(""); setActBusy(false); S.streamEntry = null; break;
    case "pong": break;
  }
}

// 스트리밍: 첫 토큰이 오면 DM 항목을 만들고, 이후 토큰을 이어붙인다
function onNarrationToken(msg) {
  if (!S.streamEntry) {
    const log = $("narration-log");
    const div = document.createElement("div");
    div.className = "entry dm streaming";
    div.innerHTML = `<div class="who">게임 마스터</div><div class="narr"></div>`;
    log.appendChild(div);
    S.streamEntry = div.querySelector(".narr");
    S.streamText = "";
  }
  S.streamText += msg.text;
  S.streamEntry.textContent = S.streamText;
  scrollLog();
}

function onChat(msg) {
  const log = $("ooc-log");
  const mine = msg.character_id === S.me?.character_id;
  const div = document.createElement("div");
  div.className = "ooc-msg" + (mine ? " mine" : "");
  div.innerHTML = `<span class="ooc-who">${escapeHtml(msg.player_name)}</span> ${escapeHtml(msg.text)}`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

function onEncounter(msg) {
  S.entities = msg.entities || [];
  $("g-scene").textContent = msg.scene || $("g-scene").textContent;
  const names = (msg.new || []).map((e) => e.name).join(", ");
  addSystemEntry(`⚔ 새로운 적 등장: ${names}`);
  renderParty();
  scrollLog();
}

function onRolledBack(msg) {
  S.party = msg.party || S.party;
  S.combat = msg.combat || {};
  S.entities = msg.entities || S.entities;
  addSystemEntry(`↶ ${msg.by}님이 턴 ${msg.turn_no}을(를) 되돌렸습니다.`);
  // 마지막 DM 항목 제거 (되돌린 턴의 서사)
  const entries = $("narration-log").querySelectorAll(".entry.dm");
  if (entries.length) entries[entries.length - 1].remove();
  renderParty(); renderCombatBadge(); renderMySheet();
  scrollLog();
}

function onJoined(msg) {
  S.me = msg.you;
  S.sessionId = msg.session_id;
  S.party = msg.party;
  S.combat = msg.combat || {};
  S.entities = msg.entities || [];
  saveToken(S.roomCode, S.me.client_token);
  setConn("ok", "연결됨");
  $("g-scene").textContent = msg.scene || "";
  renderParty();
  renderCombatBadge();
  renderMySheet();
  // 재접속 로그 복구
  $("narration-log").innerHTML = "";
  if (msg.recent && msg.recent.length) {
    addSystemEntry("— 이전 진행 복구 —");
    msg.recent.forEach((t) => addNarrationEntry(t, false));
  } else {
    addSystemEntry(msg.scene || "모험이 시작됩니다.");
  }
  (msg.images || []).forEach(onImageStatus);
  scrollLog();
}

function onTurnStarted(msg) {
  S.streamEntry = null;  // 새 턴 시작 → 이전 스트림 항목 확정 완료
  const mine = msg.character_id === S.me.character_id;
  setTurnHint(mine ? "당신의 행동을 처리 중…" : `${msg.player_name}의 행동: ${msg.input}`);
  if (!mine) setActBusy(true, true);
}

function onTurnResult(msg) {
  S.party = msg.party || S.party;
  S.combat = msg.combat || S.combat;
  if (msg.entities) S.entities = msg.entities;

  if (msg.clarify) {
    // 되묻기: 상태 변화 없음. DM 질문만 표시하고 스트림 항목은 버린다
    if (S.streamEntry) { S.streamEntry.closest(".entry").remove(); S.streamEntry = null; }
    addDMQuestion(msg.question || msg.narration);
    setTurnHint("행동을 더 구체적으로 입력하세요", true);
    setActBusy(false);
    scrollLog();
    return;
  }

  if (S.streamEntry) {
    // 스트리밍으로 이미 서사가 그려짐 → 최종 텍스트로 확정하고 행동 로그만 앞에 붙임
    const entry = S.streamEntry.closest(".entry");
    entry.classList.remove("streaming");
    if (msg.player_input) {
      const act = document.createElement("div");
      act.className = "act";
      act.textContent = "▶ " + msg.player_input;
      entry.querySelector(".who").after(act);
    }
    S.streamEntry.textContent = msg.narration || S.streamText;
    if (msg.blocked || (msg.mechanics && msg.mechanics.type === "blocked")) entry.classList.add("blocked");
    S.streamEntry = null;
  } else {
    addNarrationEntry(msg, true);
  }
  renderDice(msg.mechanics);
  renderParty();
  renderCombatBadge();
  renderMySheet();
  setTurnHint("");
  setActBusy(false);
  scrollLog();
}

function addDMQuestion(text) {
  const log = $("narration-log");
  const div = document.createElement("div");
  div.className = "entry dm clarify";
  div.innerHTML = `<div class="who">게임 마스터</div><div class="narr">❓ ${escapeHtml(text)}</div>`;
  log.appendChild(div);
}

// ================= 렌더링 =================

function renderMySheet() {
  const me = S.party.find((p) => p.character_id === S.me?.character_id);
  const box = $("char-sheet");
  if (!me) { box.innerHTML = '<div class="muted">캐릭터 정보 없음</div>'; return; }
  const hpPct = Math.max(0, Math.round((me.hp / me.max_hp) * 100));
  box.innerHTML = `
    <div class="sheet-name">${escapeHtml(me.name)}${me.alive ? "" : " ☠"}</div>
    <div class="sheet-sub">Lv${me.level} · ${escapeHtml(me.class_name)} · ${escapeHtml(me.player_name)}</div>
    <div class="hpbar"><span style="width:${hpPct}%"></span><span class="hp-text">HP ${me.hp} / ${me.max_hp}</span></div>
    <div class="stat-line"><span>AC (방어도)</span><b>${me.ac}</b></div>
    <div class="abilities-grid">
      ${ABILITIES.map((ab) => {
        const v = me.abilities[ab]; const m = Math.floor((v - 10) / 2);
        return `<div class="ab-cell"><div class="k">${ab}</div><div class="v">${v}</div><div class="m">${m >= 0 ? "+" : ""}${m}</div></div>`;
      }).join("")}
    </div>
    <div class="sheet-section"><h4>인벤토리</h4>${
      me.inventory.length ? me.inventory.map((i) => `<span class="tag">${escapeHtml(i.name || i)}</span>`).join("") : '<span class="muted">비어 있음</span>'
    }</div>
    <div class="sheet-section"><h4>상태</h4>${
      me.conditions && me.conditions.length ? me.conditions.map((c) => `<span class="tag cond">${escapeHtml(c)}</span>`).join("") : '<span class="muted">정상</span>'
    }</div>`;
}

function renderParty() {
  const box = $("party-list");
  const order = S.combat && S.combat.active ? S.combat.order : null;
  const currentCid = order && order.length ? order[(S.combat.turn_idx || 0) % order.length].character_id : null;
  box.innerHTML = S.party.map((p) => {
    const initEntry = order && order.find((o) => o.character_id === p.character_id);
    const hpPct = Math.max(0, Math.round((p.hp / p.max_hp) * 100));
    return `<div class="pmember ${p.character_id === currentCid ? "current" : ""} ${p.alive ? "" : "dead"}">
      <span class="dot ${p.online ? "online" : ""}" title="${p.online ? "접속 중" : "오프라인"}"></span>
      <div class="pinfo">
        <div class="pname">${escapeHtml(p.name)}${initEntry ? `<span class="init">▶ ${initEntry.initiative}</span>` : ""}</div>
        <div class="pmeta">Lv${p.level} · HP ${p.hp}/${p.max_hp} · AC ${p.ac}${p.alive ? "" : " · 쓰러짐"}</div>
        <div class="mini-hp"><span style="width:${hpPct}%"></span></div>
      </div>
    </div>`;
  }).join("");
  renderEnemies();
}

function renderEnemies() {
  let box = document.getElementById("enemy-list");
  if (!box) {
    const wrap = document.querySelector(".party-box");
    if (!wrap) return;
    const h = document.createElement("h3");
    h.style.marginTop = "12px";
    h.innerHTML = '적';
    box = document.createElement("div");
    box.id = "enemy-list";
    wrap.appendChild(h); wrap.appendChild(box);
  }
  const living = (S.entities || []).filter((e) => e.hostile);
  box.innerHTML = living.length ? living.map((e) => {
    const pct = Math.max(0, Math.round((e.hp / (e.max_hp || e.hp || 1)) * 100));
    return `<div class="pmember enemy ${e.alive ? "" : "dead"}">
      <span class="dot" style="background:${e.alive ? "var(--danger)" : "var(--ink-dim)"}"></span>
      <div class="pinfo">
        <div class="pname">${escapeHtml(e.name)}${e.alive ? "" : " ☠"}</div>
        <div class="pmeta">HP ${e.hp}/${e.max_hp || e.hp} · AC ${e.ac}</div>
        <div class="mini-hp"><span style="width:${pct}%;background:#b0432f"></span></div>
      </div>
    </div>`;
  }).join("") : '<div class="muted" style="font-size:.82rem">적 없음</div>';
}

function renderCombatBadge() {
  const badge = $("combat-badge");
  if (S.combat && S.combat.active) {
    badge.hidden = false;
    badge.textContent = `전투 · 라운드 ${S.combat.round}`;
  } else badge.hidden = true;
  // 내 차례면 입력 강조
  updateTurnGate();
}

function updateTurnGate() {
  if (!S.combat || !S.combat.active) { setTurnHint(""); return; }
  const order = S.combat.order || [];
  if (!order.length) return;
  const currentCid = order[(S.combat.turn_idx || 0) % order.length].character_id;
  if (currentCid === S.me?.character_id) setTurnHint("⚔ 당신의 차례입니다!", true);
  else {
    const name = (S.party.find((p) => p.character_id === currentCid) || {}).name || "?";
    setTurnHint(`${name}의 차례를 기다리는 중…`);
  }
}

function renderDice(mechanics) {
  const tray = $("dice-tray");
  tray.innerHTML = "";
  if (!mechanics || !mechanics.rolls) return;
  mechanics.rolls.forEach((r) => {
    if (r.kind === "attack" || r.kind === "skill_check" || r.kind === "counterattack") {
      const hit = r.hit ?? r.success;
      const cls = r.critical ? "crit" : r.fumble ? "fail" : hit ? "success" : "fail";
      const label = r.kind === "counterattack" ? "적 반격" : r.kind === "attack" ? "공격" : "판정";
      tray.innerHTML += dieHTML(`d20 ${label}`, `${r.d20}${r.modifier >= 0 ? "+" : ""}${r.modifier}=${r.total}`, cls);
    } else if (r.kind === "damage") {
      tray.innerHTML += dieHTML("데미지", r.total, "");
    } else if (r.kind === "heal") {
      tray.innerHTML += dieHTML("회복", r.total, "success");
    }
  });
}

function dieHTML(label, val, cls) {
  return `<div class="die ${cls}"><span class="label">${label}</span><span class="val">${val}</span></div>`;
}

function onImageStatus(img) {
  const panel = $("image-panel");
  if (img.status === "done" && img.url) {
    panel.innerHTML = `<div><img src="${img.url}" alt="삽화"><div class="image-prompt">${escapeHtml(img.prompt || "")}</div></div>`;
  } else if (img.status === "generating") {
    panel.innerHTML = `<div class="image-loading"><div class="spin"></div>삽화 생성 중… (${escapeHtml(triggerKo(img.trigger))})</div>`;
  } else if (img.status === "unavailable") {
    panel.innerHTML = `<div class="image-loading">🎨 이미지 서버(ComfyUI) 꺼짐<div class="image-prompt">준비된 프롬프트: ${escapeHtml(img.prompt || "")}</div></div>`;
  } else if (img.status === "failed") {
    panel.innerHTML = `<div class="image-loading">삽화 생성 실패</div>`;
  } else if (img.status === "pending") {
    panel.innerHTML = `<div class="image-loading"><div class="spin"></div>삽화 준비 중…</div>`;
  }
}

// ================= 로그 헬퍼 =================

function addNarrationEntry(t, isDM) {
  const log = $("narration-log");
  const div = document.createElement("div");
  const blocked = t.blocked || (t.mechanics && t.mechanics.type === "blocked");
  div.className = `entry dm ${blocked ? "blocked" : ""}`;
  const actor = t.player_input ? `<div class="act">▶ ${escapeHtml(t.player_input)}</div>` : "";
  div.innerHTML = `<div class="who">게임 마스터</div>${actor}<div class="narr">${escapeHtml(t.narration || "")}</div>`;
  log.appendChild(div);
}

function addSystemEntry(text) {
  const log = $("narration-log");
  const div = document.createElement("div");
  div.className = "entry system";
  div.textContent = text;
  log.appendChild(div);
}

function sendAction() {
  const input = $("action-input");
  const text = input.value.trim();
  if (!text) return;
  if (!S.ws || S.ws.readyState !== WebSocket.OPEN) return toast("연결이 끊겼습니다", true);
  S.ws.send(JSON.stringify({ type: "action", input: text }));
  input.value = "";
  setActBusy(true);
  setTurnHint("행동을 전송했습니다…");
}

// ================= 작은 헬퍼 =================

function setConn(cls, text) { const el = $("g-conn"); el.className = "conn-status " + cls; el.textContent = text; }
function setTurnHint(text, warn = false) { const el = $("turn-hint"); el.textContent = text; el.className = "turn-hint" + (warn ? " warn" : ""); }
function setActBusy(busy, otherPlayer = false) {
  const btn = $("btn-act"); const input = $("action-input");
  btn.disabled = busy; input.disabled = busy;
  btn.innerHTML = busy ? '<span class="spin"></span>' : "행동";
  if (busy && !otherPlayer) input.blur();
}
function progressLabel(stage) {
  return { coherence: "개연성 확인 중…", intent: "행동 분석 중…", resolving: "주사위 굴리는 중…", narrating: "DM이 서술 중…" }[stage] || "처리 중…";
}
function triggerKo(t) { return { scene: "장면 도입", combat: "전투", kill: "적 처치", interval: "정경" }[t] || t; }
function scrollLog() { const l = $("narration-log"); l.scrollTop = l.scrollHeight; }
function escapeHtml(s) { return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
function saveToken(code, token) { localStorage.setItem("token_" + code, token); }
function loadToken(code) { return localStorage.getItem("token_" + code); }

function leaveGame() {
  S.leaving = true;
  if (S.ws) S.ws.close();
  clearTimeout(S.reconnectTimer);
  S.leaving = false;
  $("view-game").hidden = true;
  $("view-lobby").hidden = false;
  loadCampaigns();
}

// ================= 이벤트 바인딩 =================

$("camp-select").addEventListener("change", (e) => { S.selectedCampaign = Number(e.target.value); loadCharacters().catch((err) => toast(err.message, true)); });
$("btn-new-camp").addEventListener("click", () => newCampaign().catch((e) => toast(e.message, true)));
$("btn-new-char").addEventListener("click", openCharModal);
$("btn-create-room").addEventListener("click", () => busy($("btn-create-room"), createRoom).catch((e) => toast(e.message, true)));
$("join-code").addEventListener("input", () => checkJoinCode().catch(() => {}));
$("btn-join-room").addEventListener("click", () => joinRoom());
$("cc-cancel").addEventListener("click", () => { $("char-modal").hidden = true; });
$("cc-create").addEventListener("click", () => busy($("cc-create"), createCharacter).catch((e) => toast(e.message, true)));
$("btn-act").addEventListener("click", sendAction);
$("action-input").addEventListener("keydown", (e) => { if (e.key === "Enter") sendAction(); });
$("btn-leave").addEventListener("click", leaveGame);

// OOC 채팅
function sendOOC() {
  const el = $("ooc-text");
  const text = el.value.trim();
  if (!text || !S.ws || S.ws.readyState !== WebSocket.OPEN) return;
  S.ws.send(JSON.stringify({ type: "chat", text }));
  el.value = "";
}
$("btn-ooc").addEventListener("click", sendOOC);
$("ooc-text").addEventListener("keydown", (e) => { if (e.key === "Enter") sendOOC(); });

// GM 도구: 인카운터 생성
$("btn-encounter").addEventListener("click", async () => {
  const cr = prompt("적의 CR (예: 0.25, 1, 3)", "0.25");
  if (cr === null) return;
  const count = prompt("몇 마리?", "2");
  if (count === null) return;
  try {
    await api(`/v1/rooms/${S.roomCode}/encounter`, { method: "POST", body: { cr: Number(cr) || 0.25, count: Number(count) || 1 } });
  } catch (e) { toast(e.message, true); }
});

// 되돌리기
$("btn-rollback").addEventListener("click", () => {
  if (!S.ws || S.ws.readyState !== WebSocket.OPEN) return;
  if (confirm("마지막 턴을 되돌릴까요?")) S.ws.send(JSON.stringify({ type: "rollback" }));
});
$("btn-copy-code").addEventListener("click", () => {
  navigator.clipboard.writeText(S.roomCode).then(() => toast("접속 코드를 복사했습니다"));
});

// 이름 1회 설정
if (!localStorage.getItem("playerName")) {
  const n = "모험가" + Math.floor(Math.random() * 900 + 100);
  localStorage.setItem("playerName", n);
}

loadCampaigns()
  .then(() => {
    const who = (window.__user && window.__user.display_name) || localStorage.getItem("playerName");
    $("lobby-status").textContent = `플레이어: ${who}`;
  })
  .catch(() => $("lobby-status").textContent = "서버에 연결할 수 없습니다.");

// 하트비트 (유휴 연결 유지)
setInterval(() => { if (S.ws && S.ws.readyState === WebSocket.OPEN) S.ws.send(JSON.stringify({ type: "ping" })); }, 25000);
