const $ = (id) => document.getElementById(id);

// Safari 私密模式、停用網站儲存或配額不足都不應中斷整頁啟動。
// 每次寫入先保留本頁副本，再依 local → session → memory 降級。
const browserStore = (() => {
  const memory = new Map();
  let mode = "memory", sequence = 0;
  const stores = ["localStorage", "sessionStorage"];
  function decode(raw) {
    if (raw === null) return null;
    try {
      const item = JSON.parse(raw);
      if (item && item.storage_format === "investment-v1" && Number.isSafeInteger(item.revision) && item.revision > 0 && (typeof item.value === "string" || item.value === null)) return item;
    } catch (_) { /* 相容原有純字串值。 */ }
    return {revision: 0, value: raw};
  }
  function readStored(key) {
    const candidates = [];
    let available = null;
    for (const name of stores) {
      try {
        const item = decode(window[name].getItem(key));
        if (!available) available = name;
        if (item) { candidates.push({...item, mode: name}); sequence = Math.max(sequence, item.revision); }
      } catch (_) { /* 使用下一層儲存。 */ }
    }
    candidates.sort((a, b) => b.revision - a.revision || (a.mode === "sessionStorage" ? -1 : 1));
    return candidates[0] || {value: null, mode: available || "memory"};
  }
  function write(key, value) {
    readStored(key);
    sequence = Math.max(Date.now(), sequence + 1);
    const record = JSON.stringify({storage_format: "investment-v1", revision: sequence, value});
    for (const name of stores) {
      try {
        window[name].setItem(key, record);
        mode = name;
        memory.set(key, {value, mode});
        return;
      } catch (_) { /* 新版 session 記錄可覆蓋唯讀 local 的舊版。 */ }
    }
    mode = "memory";
    memory.set(key, {value, mode});
  }
  window.addEventListener("storage", event => { if (event.key) memory.delete(event.key); else memory.clear(); });
  return {
    getItem(key) {
      const item = memory.get(key) || readStored(key);
      mode = item.mode;
      memory.set(key, item);
      return item.value;
    },
    setItem(key, value) { write(key, String(value)); },
    // 寫入有版本的 tombstone，不能 removeItem 的唯讀舊值也不會復活。
    removeItem(key) { write(key, null); },
    get mode() { return mode; }
  };
})();

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[ch]);
}

function isValidSymbol(value) {
  return /^[A-Z0-9^.-]{1,20}$/.test(String(value || "").toUpperCase());
}

function taipeiDateString(date = new Date()) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit"
  }).formatToParts(date);
  const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}`;
}

// 盤前清單的分組名與個股判定常常重疊（「可分批研究｜可分批研究」、「等待止跌／觀察｜等待止跌」）；
// 一方包含另一方時只留個股判定，兩者不同時才都顯示。
function premarketLabels(bucketLabel, decision) {
  const bucket = String(bucketLabel || "").trim(), own = String(decision || "").trim();
  if (!bucket) return own ? [own] : [];
  if (!own) return [bucket];
  return bucket.includes(own) || own.includes(bucket) ? [own] : [bucket, own];
}

// 價格一律顯示到分；Yahoo 分鐘線是 float32（例 38.599998474121094），不可原樣輸出。
function fmtPrice(value) {
  const number = Number(value);
  return value == null || value === "" || !Number.isFinite(number) ? "—" : number.toFixed(2);
}

// 報價時間：今日只顯示時分秒；不是今天就連日期一起標，並註明非今日成交。
function quoteTimeLabel(epochSeconds) {
  if (epochSeconds == null || !Number.isFinite(Number(epochSeconds))) return {text: "", today: true};
  const at = new Date(Number(epochSeconds) * 1000);
  const time = new Intl.DateTimeFormat("zh-TW", {timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false}).format(at);
  const day = taipeiDateString(at);
  if (day === taipeiDateString()) return {text: time, today: true};
  return {text: `${day.slice(5).replace("-", "/")} ${time.slice(0, 5)}`, today: false};
}
const POSITION_STORAGE_KEY = "investment_strategy_positions";
const POSITION_SYNC_TOKEN_KEY = "investment_strategy_positions_sync_token";
const POSITION_SYNC_EXPIRY_KEY = "investment_strategy_positions_sync_expires";
let positionCloudVersion = 0;
let positionSyncGeneration = 0;
let brokerSyncGeneration = 0;
let portfolioNavGeneration = 0;
let holdingsRenderVersion = 0;
// 投資計畫狀態宣告在檔案前段：持股與大跌卡的非同步流程都會讀到。
const PLAN_STORAGE_KEY = "investment_strategy_plan";
let investmentPlan = null, investmentPlanVersion = 0;
let lastHoldingValues = [], lastMarketStress = null;
let brokerInventory = null;
let brokerLastReadable = null; // 僅供核對舊日期與數量，永不直接送入 effectiveHoldings。
let brokerPositionsEnabled = browserStore.getItem("investment_strategy_broker_enabled") === "true";

function positionSyncToken() {
  try { return browserStore.getItem(POSITION_SYNC_TOKEN_KEY) || ""; }
  catch (err) { return ""; }
}

function setPositionCloudStatus(message, ok = null) {
  const status = $("homePositionCloudStatus");
  if (!status) return;
  const connected = Boolean(positionSyncToken());
  const hint = browserStore.mode === "sessionStorage" ? " · 此分頁暫存，關閉後須重連" : browserStore.mode === "memory" ? " · 僅此頁暫存，重整須重連" : "";
  status.textContent = message + (connected ? hint : "");
  status.style.color = ok === true ? "#137333" : ok === false ? "#c5221f" : "var(--muted)";
}

function positionsToRaw(items) {
  return asArray(items).map(item => `${item.symbol}:${Number(item.shares)}@${Number(item.cost)}`).join(", ");
}

function applyCloudPositions(items, brokerEnabled = brokerPositionsEnabled) {
  brokerPositionsEnabled = brokerEnabled === true;
  browserStore.setItem("investment_strategy_broker_enabled", String(brokerPositionsEnabled));
  const raw = positionsToRaw(items);
  if (raw) browserStore.setItem(POSITION_STORAGE_KEY, raw);
  else browserStore.removeItem(POSITION_STORAGE_KEY);
  const home = $("homePositionInput"), lab = $("positionInput");
  if (home) home.value = raw;
  if (lab) lab.value = raw;
  _heldSet = null;
  updatePositionSaveStatus();
  if ($("myHoldingsPanel")) renderMyHoldings();
  if (ledgerSignals.length) renderLedger(document.querySelector(".ledger-filter.active")?.dataset.filter || "all");
}

// 同步失敗有三種完全不同的成因，修法也完全不同：伺服器端閘門沒開、
// 伺服器沒設定憑證、密鑰打錯。全部收斂成一句「同步失敗」會讓人往錯的地方查
// （實測：閘門關著時使用者只看到「同步失敗，保留本機」，無從得知要去改 Render 環境變數）。
function syncFailureMessage(status, errorText) {
  const text = String(errorText || "");
  if (status === 503 && text.includes("temporarily disabled")) return "雲端同步未啟用：伺服器端閘門關閉中";
  if (status === 503 && text.includes("not configured")) return "伺服器尚未設定同步憑證";
  if (status === 401) return "連接已到期或憑證無效，請重新連接";
  return "同步失敗，保留本機";
}

async function loadCloudPositions() {
  const token = positionSyncToken();
  const generation = ++positionSyncGeneration;
  const draft = $("homePositionInput")?.value;
  if (!token) { setPositionCloudStatus("僅此瀏覽器"); return false; }
  setPositionCloudStatus("同步中…");
  // 手動清單與券商快照各自驗證；一項失敗不能擋住其他私有區塊讀取。
  const brokerReload = reloadBrokerViews();
  try {
    const response = await fetch("/api/positions", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
    if (response.status === 401) { requireOwnerReconnect(token); return false; }
    const data = await response.json();
    if (generation !== positionSyncGeneration || token !== positionSyncToken()) return false;
    if (!response.ok || data.error) {
      setPositionCloudStatus(syncFailureMessage(response.status, data.error), false);
      console.warn("Private position sync failed:", response.status, data.error);
      return false;
    }
    if (data.storage?.durable !== true) {
      setPositionCloudStatus("雲端不可驗證；未覆蓋本機持股", false);
      return false;
    }
    const version = Number(data.version || 0);
    if (!Number.isSafeInteger(version) || version < positionCloudVersion) return false;
    if ($("homePositionInput")?.value !== draft) {
      setPositionCloudStatus("持股編輯中，未覆蓋草稿；請完成編輯後再同步", false);
      return false;
    }
    positionCloudVersion = version;
    if (positionCloudVersion > 0) applyCloudPositions(data.positions || [], data.broker_enabled);
    else {
      setPositionCloudStatus("雲端尚無持股；本機清單未上傳，請核對後按儲存", false);
      return false;
    }
    setPositionCloudStatus(`私有同步 v${positionCloudVersion} · 已從雲端載入 · ${data.updated_at ? new Date(data.updated_at).toLocaleString("zh-TW", {timeZone: "Asia/Taipei"}) : "未記錄日期"} · 手動清單`, true);
    return true;
  } catch (err) {
    if (generation !== positionSyncGeneration || token !== positionSyncToken()) return false;
    console.warn("Private position sync failed:", err);
    setPositionCloudStatus("同步失敗，保留本機", false);
    return false;
  } finally {
    await brokerReload;
  }
}

async function saveCloudPositions(items, brokerEnabled = brokerPositionsEnabled) {
  const token = positionSyncToken();
  const generation = ++positionSyncGeneration;
  if (!token) { setPositionCloudStatus("僅此瀏覽器"); return false; }
  setPositionCloudStatus("上傳中…");
  try {
    const response = await fetch("/api/positions", {
      method: "POST",
      headers: {"Content-Type": "application/json", Authorization: `Bearer ${token}`},
      body: JSON.stringify({version: positionCloudVersion, positions: items, broker_enabled: brokerEnabled})
    });
    const data = await response.json();
    if (generation !== positionSyncGeneration || token !== positionSyncToken()) return false;
    if (response.status === 401) { requireOwnerReconnect(token); return false; }
    if (response.status === 409) {
      setPositionCloudStatus("雲端已有較新版本，未覆蓋目前草稿；請核對後重新連接同步", false);
      return false;
    }
    if (!response.ok || data.error) {
      setPositionCloudStatus(syncFailureMessage(response.status, data.error).replace("同步失敗", "上傳失敗"), false);
      console.warn("Private position save failed:", response.status, data.error);
      return false;
    }
    if (data.storage?.durable !== true) {
      setPositionCloudStatus("未寫入雲端；只保留此瀏覽器", false);
      return false;
    }
    const version = Number(data.version);
    if (!Number.isSafeInteger(version) || version <= positionCloudVersion) return false;
    positionCloudVersion = version;
    setPositionCloudStatus(`私有同步 v${positionCloudVersion} · 已更新雲端`, true);
    return true;
  } catch (err) {
    if (generation !== positionSyncGeneration || token !== positionSyncToken()) return false;
    console.warn("Private position save failed:", err);
    setPositionCloudStatus("上傳失敗，保留本機", false);
    return false;
  }
}

async function configurePositionCloud() {
  const input = $("homePositionSyncKey");
  const key = input?.value.trim() || "";
  if (!key) { setPositionCloudStatus("請輸入同步密鑰", false); return; }
  acceptPositionToken(key);
  input.value = "";
  await loadCloudPositions();
  resumePendingWorkflows();
  if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
}

function acceptPositionToken(token, expiresIn = null) {
  resetSignalScan();
  positionSyncGeneration++;
  brokerSyncGeneration++;
  clearPortfolioNav("連接已變更，正在重新讀取私有紀錄。");
  brokerInventory = null;
  brokerLastReadable = null;
  positionCloudVersion = 0;
  browserStore.setItem(POSITION_SYNC_TOKEN_KEY, token);
  if (Number.isFinite(expiresIn) && expiresIn > 0) browserStore.setItem(POSITION_SYNC_EXPIRY_KEY, String(Date.now() + expiresIn * 1000));
  else browserStore.removeItem(POSITION_SYNC_EXPIRY_KEY);
}

function requireOwnerReconnect(token) {
  if (token && token !== positionSyncToken()) return;
  resetSignalScan();
  browserStore.removeItem(POSITION_SYNC_TOKEN_KEY);
  browserStore.removeItem(POSITION_SYNC_EXPIRY_KEY);
  brokerInventory = null;
  brokerSyncGeneration++;
  clearPortfolioNav("授權已失效，請使用上方的裝置配對重新連接。");
  setPositionCloudStatus("連接已到期或憑證無效，請用 8 位連接碼重新連接", false);
  if ($("ownerPairingStatus")) $("ownerPairingStatus").textContent = "請在已連接的裝置重新產生 8 位連接碼，或使用原同步密鑰連接。";
  if ($("brokerPositionPanel")) $("brokerPositionPanel").textContent = "授權已失效，請重新連接；手動持股仍保留。";
  if ($("brokerLedgerPanel")) $("brokerLedgerPanel").textContent = "授權已失效，請重新連接後讀取帳務。";
  if ($("timingResearchPanel")) $("timingResearchPanel").textContent = "授權已失效，請重新連接後讀取時機研究。";
  if ($("ownerPairingCode")) { $("ownerPairingCode").textContent = ""; $("ownerPairingCode").hidden = true; }
  clearInterval(pairingTimer);
  for (const pending of Object.values(manualPending)) pending.text = "連接已失效；重新連接後續查本輪，不會重派。";
  persistManualPending();
  if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
}

let pairingTimer = null;
async function createOwnerPairing() {
  const token = positionSyncToken(), status = $("ownerPairingStatus"), output = $("ownerPairingCode"), button = $("ownerPairingCreate");
  if (!token) { if (status) status.textContent = "此裝置須先連接，才能產生手機連接碼。"; return; }
  if (button) button.disabled = true;
  clearInterval(pairingTimer);
  if (output) { output.textContent = ""; output.hidden = true; }
  if (status) status.textContent = "正在產生一次性連接碼…";
  try {
    const response = await fetch("/api/owner/pairing", {method: "POST", headers: {"Content-Type": "application/json", Authorization: `Bearer ${token}`}, body: "{}", cache: "no-store"});
    if (response.status === 401) { requireOwnerReconnect(token); return; }
    const data = await response.json();
    if (token !== positionSyncToken()) return;
    if (!response.ok || !/^\d{8}$/.test(String(data.code || "")) || !(Number(data.expires_in) > 0 && Number(data.expires_in) <= 300)) throw new Error("目前無法產生連接碼，請稍後再試。");
    const expires = Date.now() + Number(data.expires_in) * 1000;
    if (output) { output.textContent = String(data.code); output.hidden = false; }
    const tick = () => {
      const seconds = Math.max(0, Math.ceil((expires - Date.now()) / 1000));
      if (status) status.textContent = seconds ? `請在手機輸入此碼；剩 ${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒，只能使用一次。請勿轉傳。` : "連接碼已到期，請重新產生。";
      if (!seconds) { clearInterval(pairingTimer); if (output) { output.textContent = ""; output.hidden = true; } }
    };
    tick(); pairingTimer = setInterval(tick, 1000);
  } catch (error) { if (status) status.textContent = "無法產生連接碼，請確認連線後重試。"; }
  finally { if (button) button.disabled = false; }
}

async function claimOwnerPairing() {
  const input = $("ownerPairingInput"), status = $("ownerPairingStatus"), button = $("ownerPairingClaim");
  const code = String(input?.value || "").replace(/\s/g, "");
  if (!/^\d{8}$/.test(code)) { if (status) status.textContent = "請輸入完整 8 位數連接碼。"; return; }
  if (button) button.disabled = true;
  if (status) status.textContent = "正在連接此裝置…";
  try {
    const response = await fetch("/api/owner/pairing/claim", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({code}), cache: "no-store"});
    const data = await response.json();
    if (!response.ok || typeof data.token !== "string" || !data.token || !(Number(data.expires_in) > 0)) {
      if (status) status.textContent = response.status === 429 ? "嘗試次數過多，請稍後再試。" : "連接碼無效、已使用或已到期，請重新產生。";
      return;
    }
    acceptPositionToken(data.token, Number(data.expires_in));
    if (input) input.value = "";
    if (status) status.textContent = "此裝置已連接，授權最長 30 天；正在讀取各項資料。";
    await loadCloudPositions();
    resumePendingWorkflows();
    if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
  } catch (error) { if (status) status.textContent = "連線未完成，請確認網路後再試；若代碼已使用請重新產生。"; }
  finally { if (button) button.disabled = false; }
}

function restorePositionInput() {
  const input = $("positionInput");
  if (!input) return;
  try {
    const saved = browserStore.getItem(POSITION_STORAGE_KEY);
    if (saved && !input.value.trim()) input.value = saved;
    updatePositionSaveStatus();
  } catch (err) {
    console.warn("Unable to restore positions from this browser:", err);
  }
}

function persistPositionInput() {
  const input = $("positionInput");
  if (!input) return;
  try {
    const value = input.value.trim();
    if (value) browserStore.setItem(POSITION_STORAGE_KEY, value);
    else browserStore.removeItem(POSITION_STORAGE_KEY);
    updatePositionSaveStatus();
  } catch (err) {
    console.warn("Unable to save positions in this browser:", err);
  }
}

function updatePositionSaveStatus() {
  const status = $("positionSaveStatus");
  if (!status) return;
  const count = positions().length;
  status.textContent = count
    ? `已在此瀏覽器保存 ${count} 筆持股；按「明日計畫」產生持股決策。`
    : "尚未輸入持股";
}

function symbols() {
  return $("symbolInput").value.split(",").map(s => s.trim()).filter(Boolean);
}

function roles() {
  const list = [];
  if ($("roleC1").checked) list.push("C-1");
  if ($("roleC2").checked) list.push("C-2");
  return list;
}

function positions() {
  return effectiveHoldings();
}

// 三家 Agent 最近一次選股的所有推薦代碼(由 discoverToday 更新)
let lastAgentPicks = [];

// 即時報價的股票清單 = 三家 Agent 推薦 ∪ 明日決策中心代號 ∪ 持股(去重)
function quoteSymbols() {
  const set = [];
  const add = (s) => { s = (s || "").trim(); if (s && !set.includes(s)) set.push(s); };
  lastAgentPicks.forEach(add);
  symbols().forEach(add);
  positions().forEach(p => add(p.symbol));
  return set;
}

function pct(value) {
  return `${(Number(value || 0) * 100).toFixed(2)}%`;
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

// 舊版理由字串含未四捨五入的浮點數（例：現值 5.717323008849558）；帳本卡片不可改寫，顯示時再修整。
function tidyNumbers(text) {
  return String(text ?? "").replace(/-?\d+\.\d{4,}/g, match => Number(match).toFixed(2));
}

async function readJson(res) {
  const data = await res.json();
  if (!res.ok || data.error) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

// value-current 未壓縮約 235 KB；同一次載入的各區塊共用一份回應，盤後流程完成時才重抓。
// 宣告須早於檔案中段的頂層 loadDataFreshness()／loadDailyValueState() 呼叫。
let valueCurrentRequest = null;
function fetchValueCurrent(fresh = false) {
  if (fresh || !valueCurrentRequest) {
    valueCurrentRequest = fetch("/api/value-current").then(readJson);
    valueCurrentRequest.catch(() => { valueCurrentRequest = null; });
  }
  return valueCurrentRequest;
}

function setBusy(buttonId, busy) {
  const button = $(buttonId);
  if (button) button.disabled = busy;
}

function getModelConfidence(prob) {
  if (prob === undefined || prob === null) return "未知";
  const dist = Math.abs(prob - 50);
  if (dist >= 10) return "高";
  if (dist >= 5) return "中";
  return "低";
}

// 注意：此處反映的是「大盤風險狀態」，非「模型本身的預測有效性」。
// 模型自身有效性(滾動 AUC 監控)屬 Phase 2 (P2-1)，與大盤燈號脫鉤，尚未上線。
function getMarketState(riskLevel) {
  if (riskLevel === "RED" || riskLevel === "BLACK") {
    return "<span class='neg' style='font-weight: bold;'>避險/轉守 (大盤急停或空頭)</span>";
  }
  return "<span class='pos' style='font-weight: bold;'>正常 (正常交易)</span>";
}

function modelLine(model, riskLevel) {
  if (!model) return "";
  const calibrated = model.calibrated ? ` · 歷史同類勝率 ${(Number(model.calibrated.empirical_up_rate || 0) * 100).toFixed(1)}% (樣本數 ${model.calibrated.sample_count || 0})` : "";
  const confidence = getModelConfidence(model.calibrated_probability_up ?? model.probability_up);
  const marketState = getMarketState(riskLevel);
  const reasons = asArray(model.calibrated_reasons).slice(0, 3).join("；");
  return `
    <p class="modelLine">AI 模型信心：<strong>${confidence}</strong> · 市場狀態：${marketState} · 趨勢 ${model.trend_points ?? "-"} · 動能 ${model.momentum_points ?? "-"}${calibrated}</p>
    ${reasons ? `<p class="modelReason">校準理由：${reasons}</p>` : ""}
  `;
}

function renderShapBars(contributions) {
  if (!contributions || contributions.length === 0) return "";
  const top = contributions.slice(0, 5);
  const maxVal = Math.max(...top.map(c => Math.abs(c.contribution || 0))) || 0.01;
  
  const rows = top.map(c => {
    const val = Number(c.contribution || 0);
    const widthPct = Math.min(100, (Math.abs(val) / maxVal * 100)).toFixed(0) + "%";
    const isPos = val >= 0;
    
    const leftBar = isPos ? "" : `<div style="background: #10b981; height: 8px; border-radius: 4px; width: ${widthPct}; margin-left: auto;"></div>`;
    const rightBar = isPos ? `<div style="background: #ef4444; height: 8px; border-radius: 4px; width: ${widthPct};"></div>` : "";
    const valClass = isPos ? "pos" : "neg";
    const valSign = val >= 0 ? "+" : "";
    
    return `
      <div style="display: grid; grid-template-columns: 100px 1fr 10px 1fr 60px; gap: 8px; align-items: center; font-family: monospace; font-size: 11px; margin-top: 4px;">
        <span style="text-overflow: ellipsis; overflow: hidden; white-space: nowrap; font-weight: bold; color: var(--ink);" title="${c.label}">${c.label}</span>
        <div style="display: flex; align-items: center; justify-content: flex-end;">${leftBar}</div>
        <div style="background: var(--line); width: 2px; height: 12px; margin: 0 auto;"></div>
        <div style="display: flex; align-items: center;">${rightBar}</div>
        <span class="${valClass}" style="text-align: right; font-weight: bold;">${valSign}${val.toFixed(3)}</span>
      </div>
    `;
  }).join("");
  
  return `
    <div class="shap-container" style="margin-top: 8px; border-top: 1px dashed var(--line); padding-top: 8px;">
      <div style="font-size: 12px; font-weight: 700; color: #1e3a8a; display: flex; justify-content: space-between; margin-bottom: 4px;">
        <span>📊 Saabas (TreeSHAP) 特徵貢獻度</span>
        <span style="font-size: 10px; color: var(--muted); font-weight: 400;">(左偏空 綠 | 右偏多 紅)</span>
      </div>
      ${rows}
    </div>
  `;
}

function calibratedModelPanel(model, riskLevel) {
  if (!model || !model.calibrated_probability_up) return "";
  
  const prob = model.calibrated_probability_up;
  const cal = model.calibrated; // prob_bucket, empirical_up_rate, avg_fwd_return, sample_count, horizon_days
  const reasons = model.calibrated_reasons || [];
  const metrics = model.calibrated_evidence || {};

  const isUp = prob >= 50.0;
  const badgeClass = isUp ? "pos" : "neg";
  const predictionText = isUp ? "看漲" : "看跌";
  const confidence = getModelConfidence(prob);
  const marketState = getMarketState(riskLevel);
  
  let calEvidenceHtml = "";
  if (cal && cal.empirical_up_rate !== undefined) {
    const avgFwdReturn = cal.avg_fwd_return;
    const returnClass = avgFwdReturn >= 0 ? "pos" : "neg";
    const upRatePercent = (cal.empirical_up_rate * 100).toFixed(1);
    const avgReturnPercent = (avgFwdReturn * 100).toFixed(2);
    calEvidenceHtml = `
      <div style="font-size: 13px; color: var(--muted); margin-top: 8px; border-top: 1px dashed var(--line); padding-top: 6px;">
        📊 <strong>樣本外前向校準驗證：</strong><br />
        模型信心：<strong>${confidence}</strong><br />
        目前市場狀態：${marketState}<br />
        前向預測天數：<strong>${cal.horizon_days || 5} 天</strong><br />
        所屬機率區間：<strong>${cal.prob_bucket}</strong><br />
        歷史同類情境勝率 (實際上漲率)：<strong class="pos" style="font-weight: bold;">${upRatePercent}%</strong><br />
        平均持有報酬率：<strong class="${returnClass}" style="font-weight: bold;">${avgReturnPercent}%</strong> 
        (歷史樣本數：${cal.sample_count})
      </div>
    `;
  }

  const reasonsHtml = reasons.map(r => {
    const cls = r.includes("偏多") ? "pos" : r.includes("偏空") ? "neg" : "";
    return `<li style="font-size: 13px; margin-top: 2px;">
      <span class="${cls}">${r}</span>
    </li>`;
  }).join("");

  return `
    <div class="calibrated-model-card" style="
      margin-top: 10px; 
      padding: 10px; 
      background: #faf5ff; 
      border: 1px solid #e9d5ff; 
      border-radius: 6px;
      text-align: left;
    ">
      <div style="display: flex; justify-content: space-between; align-items: center; font-size: 13px; font-weight: 700; color: #6d28d9; margin-bottom: 6px;">
        <span>🎯 離線訓練校準模型 (logit_v1)</span>
        <span class="${badgeClass}">${predictionText} (${prob.toFixed(1)}%)</span>
      </div>
      
      <div style="font-size: 13px; color: var(--muted); margin-bottom: 6px;">
        <strong>主要因子貢獻 (前 4 項)：</strong>
        <ul style="margin: 4px 0 0 15px; padding: 0; list-style-type: disc;">
          ${reasonsHtml}
        </ul>
      </div>
      
      ${calEvidenceHtml}
      ${renderShapBars(model.contributions)}
    </div>
  `;
}

function renderStatusBadge(source, status) {
  if (!source) return "<td></td><td></td>";
  
  let sourceHtml = "";
  let statusHtml = "";
  
  const isTwse = source.includes("TWSE MIS") || source.includes("TPEx");
  const isYahoo1m = source.includes("Yahoo 1m") || (status && status.includes("分鐘線"));
  
  if (isTwse) {
    sourceHtml = `<span class="pill" style="border-color: var(--green); color: var(--green); font-weight: bold; background: #e6f4ea;">${source}</span>`;
    statusHtml = `<span style="color: var(--green); font-weight: bold;">${status || "即時盤中"}</span>`;
  } else if (isYahoo1m) {
    sourceHtml = `<span class="pill" style="border-color: var(--amber); color: var(--amber); background: #fef7e0;">${source}</span>`;
    statusHtml = `<span style="color: var(--amber);">${status || "盤中分鐘線"}</span>`;
  } else {
    sourceHtml = `<span class="pill" style="color: var(--muted); background: #f1f3f4;">${source}</span>`;
    statusHtml = `<span style="color: var(--muted);">${status || "延遲或日線備援"}</span>`;
  }
  
  return `<td>${sourceHtml}</td><td>${statusHtml}</td>`;
}

function renderLearningPanel(data) {
  const summary = data.model_training || {};
  const results = asArray(data.results);
  const optimizations = asArray(data.optimization);
  const thresholdReviews = asArray(data.threshold_reviews);
  if (!summary.available) {
    $("learningStatus").textContent = "模型 artifact 不可用";
    $("learningPanel").innerHTML = `<p>${summary.summary || "尚無模型訓練資訊"}</p>`;
    return;
  }

  const best = summary.best_bucket || {};
  const topFactors = asArray(summary.top_factors).map(item => `
    <li>
      <strong>${item.label}</strong>
      <span class="${item.direction === "偏多" ? "pos" : "neg"}">${item.direction} ${Number(item.weight || 0).toFixed(3)}</span>
    </li>
  `).join("");
  const process = asArray(summary.thinking_process).map(item => `<li>${item}</li>`).join("");
  const limits = asArray(summary.limitations).map(item => `<li>${item}</li>`).join("");
  const nextSteps = asArray(summary.next_steps).map(item => `<li>${item}</li>`).join("");
  const reviews = results.map(row => {
    const review = row.learning_review || {};
    const findings = asArray(review.findings).map(item => `<li>${item}</li>`).join("");
    const next = asArray(review.next_adjustments).map(item => `<li>${item}</li>`).join("");
    return `
      <article class="learningCard">
        <strong>${row.symbol} · ${row.role}</strong>
        <p>策略報酬 ${pct(row.total_return)}；買進持有 ${pct(review.buy_hold_return)}；差距 ${pct(review.gap_vs_buy_hold)}；交易 ${row.trade_count} 次。</p>
        <ul>${findings}</ul>
        <p class="learningSubtitle">下一輪優化</p>
        <ul>${next}</ul>
      </article>
    `;
  }).join("");
  const optimizationHtml = optimizations.map(item => {
    const best = item.best_variant || {};
    const params = best.params ? Object.entries(best.params).map(([key, value]) => `${key}=${value}`).join("，") : "-";
    return `
      <article class="learningCard">
        <strong>${item.symbol} · ${item.role} 參數競賽</strong>
        <p>目前規則 ${pct(item.baseline_return)}；最佳候選 ${pct(best.total_return)}；改善 ${pct(item.improvement)}。</p>
        <p>最佳參數：${params}</p>
        <p>${item.recommendation || ""}</p>
      </article>
    `;
  }).join("");
  const thresholdHtml = thresholdReviews.map(review => {
    const rows = asArray(review.thresholds).map(item => `
      <tr>
        <td>${item.threshold}%</td>
        <td>${item.signals}</td>
        <td>${item.hit_rate === null || item.hit_rate === undefined ? "-" : pct(item.hit_rate)}</td>
        <td>${pct(item.avg_forward_return)}</td>
      </tr>
    `).join("");
    const best = review.best_threshold;
    return `
      <article class="learningCard">
        <strong>${review.symbol} · 機率門檻審計</strong>
        <p>${review.interpretation || ""}</p>
        ${best ? `<p>本區間最佳門檻：${best.threshold}%；命中率 ${pct(best.hit_rate)}；5日均報酬 ${pct(best.avg_forward_return)}。</p>` : "<p>訊號不足，暫無可靠門檻。</p>"}
        <div class="tableWrap">
          <table>
            <thead><tr><th>門檻</th><th>訊號</th><th>命中率</th><th>5日均報酬</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </article>
    `;
  }).join("");

  $("learningStatus").textContent = `${summary.name} · 樣本外 ${summary.oos_sample_count || "-"} 筆`;
  $("learningPanel").innerHTML = `
    <div class="learningGrid">
      <article class="learningCard">
        <strong>校準模型證據</strong>
        <p>訓練股票 ${summary.train_symbol_count} 檔；訓練樣本 ${summary.train_sample_count}；樣本外 AUC ${Number(summary.oos_auc || 0).toFixed(3)}；基準上漲率 ${(Number(summary.base_rate_up || 0) * 100).toFixed(1)}%。</p>
        <p>最佳校準桶 ${best.lo !== undefined ? `${(best.lo * 100).toFixed(0)}-${(best.hi * 100).toFixed(0)}%` : "-"}：歷史上漲率 ${(Number(best.empirical_up_rate || 0) * 100).toFixed(1)}%，5日均報酬 ${(Number(best.avg_fwd_return || 0) * 100).toFixed(2)}%。</p>
      </article>
      <article class="learningCard">
        <strong>目前主要權重</strong>
        <ul>${topFactors}</ul>
      </article>
      <article class="learningCard">
        <strong>模型怎麼學</strong>
        <ul>${process}</ul>
      </article>
      <article class="learningCard">
        <strong>限制與風險</strong>
        <ul>${limits}</ul>
      </article>
    </div>
    <div class="learningReviews">${reviews}</div>
    <div class="learningReviews">${optimizationHtml}</div>
    <div class="learningReviews">${thresholdHtml}</div>
    <article class="learningCard">
      <strong>下一步總體優化</strong>
      <ul>${nextSteps}</ul>
    </article>
  `;
}

function aiPredictorLine(pred) {
  if (!pred) return "";

  const prediction = String(pred.prediction || "中性觀察");
  const probability = Number(pred.probability || 0);
  const isUp = prediction.includes("Uptrend") || prediction.includes("看漲");
  const isDown = prediction.includes("Downtrend") || prediction.includes("看跌");
  const predClass = isUp ? "pos" : isDown ? "neg" : "watch";
  const featuresHtml = asArray(pred.features).map(f => {
    const weight = Math.max(0, Math.min(100, Number(f.weight || 0)));
    return `
      <div class="aiFeature">
        <div class="aiFeatureHead">
          <span>${f.name || "factor"}</span>
          <span>${weight.toFixed(0)}%</span>
        </div>
        <div class="aiFeatureBar"><div style="width: ${weight}%;"></div></div>
      </div>
    `;
  }).join("");

  return `
    <div class="ai-predictor-card">
      <div class="aiPredictorHead">
        <span>AI 預測模型官</span>
        <span class="${predClass}">${prediction} (${probability.toFixed(0)}%)</span>
      </div>
      <p>預估明日價格區間：<strong>${pred.predicted_range || "-"}</strong></p>
      <p><strong>數理理由：</strong>${pred.rationale || "尚無補充理由"}</p>
      ${featuresHtml}
    </div>
  `;
}

async function refreshQuotes() {
  try {
    setBusy("refreshQuotes", true);
    const qsList = quoteSymbols();
    const qs = (qsList.length ? qsList : symbols()).join(",");
    $("quoteTime").textContent = "更新中";
    const res = await fetch(`/api/quote?symbols=${encodeURIComponent(qs)}`);
    const data = await readJson(res);
    const rows = asArray(data.quoteResponse?.result);
    $("quoteRows").innerHTML = rows.map(row => {
      const change = Number(row.regularMarketChangePercent ?? 0);
      const cls = change >= 0 ? "pos" : "neg";
      const time = row.regularMarketTime ? new Date(row.regularMarketTime * 1000).toLocaleString() : "";
      return `<tr>
        <td>${row.symbol}</td>
        <td>${row.shortName || ""}</td>
        <td>${row.regularMarketPrice ?? ""}</td>
        <td class="${cls}">${change.toFixed(2)}%</td>
        <td>${time}</td>
        ${renderStatusBadge(row.source, row.realtimeStatus)}
      </tr>`;
    }).join("");
    $("quoteTime").textContent = `${new Date().toLocaleString()} · ${data.quotePolicy || ""}`;
  } catch (err) {
    $("quoteTime").textContent = `報價失敗：${err.message}`;
  } finally {
    setBusy("refreshQuotes", false);
  }
}

async function runTraining() {
  try {
    setBusy("runTraining", true);
    $("trainingStatus").textContent = "訓練中，完整區間可能需要 30-90 秒";
    $("trainingRows").innerHTML = "";
    
    // Clear console and hide optimized weights banner
    $("trainConsole").textContent = "🔍 正在啟動在線優化訓練器...\n";
    $("optimizedWeights").style.display = "none";
    $("trainProgress").textContent = "優化狀態：計算特徵中";

    const res = await fetch("/api/train", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        symbols: symbols(),
        roles: roles(),
        start: $("startDate").value,
        end: $("endDate").value,
        initial_cash: 1000000,
        fee: Number($("feeRate").value),
        tax: Number($("taxRate").value),
        slippage: Number($("slippageRate").value)
      })
    });
    const data = await readJson(res);
    const results = asArray(data.results);
    renderLearningPanel(data);
    $("trainingRows").innerHTML = results.map(row => `
      <tr>
        <td>${row.symbol}</td>
        <td>${row.role}</td>
        <td>${row.start} - ${row.end}</td>
        <td class="${row.total_return >= 0 ? "pos" : "neg"}">${pct(row.total_return)}</td>
        <td class="neg">${pct(row.max_drawdown)}</td>
        <td>${row.trade_count}</td>
        <td><span title="${row.training_note || ""}">${row.model_basis || ""}</span></td>
        <td>${row.future_knowledge_used ? "異常" : "未使用"}</td>
      </tr>
    `).join("");
    $("trainingStatus").textContent = results.length ? "完成" : "完成，但沒有可顯示結果";
    
    // Trigger terminal scrolling output for model training
    const mt = data.model_training;
    if (mt && mt.epoch_logs && mt.epoch_logs.length > 0) {
      $("trainProgress").textContent = "優化狀態：回傳迭代日誌中";
      const logs = mt.epoch_logs;
      const terminal = $("trainConsole");
      terminal.textContent = "🔍 [1/4] 特徵提取完成，共收集 " + (logs.length * 10) + " 個跨股票歷史交易日樣本。\n";
      terminal.textContent += "⚙️ [2/4] 啟動隨機梯度下降 L2 擬合器 (Learning Rate=0.1, L2=0.01, Epochs=500)...\n\n";
      
      let idx = 0;
      function printEpochLog() {
        if (idx < logs.length) {
          const log = logs[idx];
          terminal.textContent += `[Epoch ${log.epoch}/500] BCE損失值 (Loss): ${log.loss.toFixed(6)} | 訓練擬合度 (Accuracy): ${log.accuracy.toFixed(2)}%\n`;
          terminal.scrollTop = terminal.scrollHeight;
          idx++;
          setTimeout(printEpochLog, 50);
        } else {
          terminal.textContent += `\n🎉 [3/4] AI 預測模型在線優化成功！\n`;
          const weights = mt.weights;
          terminal.textContent += `優化權重：Bias = ${weights.bias.toFixed(4)}, RSI = ${weights.rsi.toFixed(4)}, Slope = ${weights.slope.toFixed(4)}, MACD = ${weights.macd_hist.toFixed(4)}\n`;
          terminal.textContent += `[4/4] 權重已持久化存檔。更新後的預測特徵貢獻佔比條已就緒。\n`;
          terminal.scrollTop = terminal.scrollHeight;
          
          $("trainProgress").textContent = "優化狀態：已完成且套用新權重";
          $("optimizedWeights").style.display = "block";
          $("weightsDetail").innerHTML = `RSI權重: <strong>${weights.rsi.toFixed(3)}</strong> | 5日斜率權重: <strong>${weights.slope.toFixed(3)}</strong> | MACD權重: <strong>${weights.macd_hist.toFixed(3)}</strong> | 偏置值: <strong>${weights.bias.toFixed(3)}</strong> | 最終歷史擬合準確率: <strong>${mt.accuracy.toFixed(1)}%</strong>`;
          
          // Re-render recommendations & plans using the new weights!
          recommendToday();
          nextDayPlan();
          saveSnapshot("train");
        }
      }
      setTimeout(printEpochLog, 300);
    } else {
      $("trainConsole").textContent = "無法載入優化訓練過程，請確認股票代號。";
      $("trainProgress").textContent = "優化狀態：失敗";
    }

  } catch (err) {
    $("trainingStatus").textContent = `訓練失敗：${err.message}`;
    $("learningStatus").textContent = "訓練失敗";
    $("learningPanel").innerHTML = `<p>${err.message}</p>`;
    $("trainConsole").textContent = `❌ 錯誤: ${err.message}`;
    $("trainProgress").textContent = "優化狀態：錯誤";
  } finally {
    setBusy("runTraining", false);
  }
}

function updateMarketRiskPanel(m) {
  const panel = $("marketRiskPanel");
  if (!panel) return;
  if (!m) {
    panel.style.display = "none";
    return;
  }
  panel.style.display = "block";

  // Reset all lights
  const lights = ["GREEN", "YELLOW", "RED", "BLACK"];
  lights.forEach(color => {
    const el = $(`light${color}`);
    if (el) el.className = "light";
  });

  // Activate corresponding light
  const riskLevel = m.risk_level || "GREEN";
  const activeLight = $(`light${riskLevel}`);
  if (activeLight) {
    activeLight.className = `light active ${riskLevel.toLowerCase()}`;
  }

  // Set text labels
  $("riskLabel").textContent = m.risk_label || "🟢 綠色 · 正常選股";
  $("riskStance").textContent = m.risk_stance || "多頭常態，正常選股";

  // Tomorrow's decision
  const tomorrowDecision = $("tomorrowDecision");
  if (tomorrowDecision) {
    const dateStr = m.date || new Date().toISOString().split("T")[0];
    let decisionText = `${dateStr}：`;
    if (riskLevel === "BLACK") {
      decisionText += "市場急停，停止所有新買進，清空部位或極限避險！";
      tomorrowDecision.style.color = "#111827"; // Black
    } else if (riskLevel === "RED") {
      decisionText += "市場停止新買進，減碼防守！";
      tomorrowDecision.style.color = "var(--red)";
    } else if (riskLevel === "YELLOW") {
      decisionText += "大盤整理中，減半觀察操作！";
      tomorrowDecision.style.color = "var(--amber)";
    } else {
      decisionText += "大盤安全，可正常選股買進！";
      tomorrowDecision.style.color = "var(--green)";
    }
    tomorrowDecision.textContent = decisionText;
  }

  // Decision reasons
  const reasonsDiv = $("decisionReasons");
  if (reasonsDiv) {
    const reasons = asArray(m.decision_reasons);
    reasonsDiv.innerHTML = reasons.length 
      ? `<ul style="margin: 4px 0 0; padding-left: 16px;">${reasons.map(r => `<li>${r}</li>`).join("")}</ul>`
      : "<p style='margin: 4px 0 0; color: var(--muted);'>無特別系統性風險警訊</p>";
  }

  // Position Suggestions
  $("buyExposureSuggest").textContent = m.buy_exposure || "100%";
  if (riskLevel === "BLACK" || riskLevel === "RED") {
    $("buyExposureSuggest").style.color = "var(--red)";
  } else if (riskLevel === "YELLOW") {
    $("buyExposureSuggest").style.color = "var(--amber)";
  } else {
    $("buyExposureSuggest").style.color = "var(--green)";
  }
  
  $("holdExposureSuggest").textContent = m.hold_exposure || "正常續抱";
  $("openGuideSuggest").textContent = m.open_guide || "低接不追高";
}

async function recommendToday() {
  try {
    setBusy("recommendToday", true);
    
    // 清空 A/B/C 三個列表
    const listA = $("candidateListA");
    const listB = $("candidateListB");
    const listC = $("candidateListC");
    if (listA) listA.innerHTML = "<p>分析中...</p>";
    if (listB) listB.innerHTML = "<p>分析中...</p>";
    if (listC) listC.innerHTML = "<p>分析中...</p>";
    
    const res = await fetch("/api/recommend", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        symbols: symbols(),
        end: $("endDate").value,
        limit: 5,
        lookback_days: 320
      })
    });
    const data = await readJson(res);
    
    // 更新頂部市場風險與總決策面板
    updateMarketRiskPanel(data.market_index);
    
    // 渲染大盤導引狀態舊卡片 (保留相容性，如果有的話)
    const m = data.market_index;
    const mCard = $("marketStatusCard");
    if (m && mCard) {
      mCard.style.display = "block";
      const changeClass = m.change_percent >= 0 ? "pos" : "neg";
      const changePrefix = m.change_percent >= 0 ? "+" : "";
      
      let badgeClass = "consolidation";
      if (m.regime === "強勢多頭") badgeClass = "bullish";
      else if (m.regime === "弱勢空頭") badgeClass = "bearish";
      else if (m.regime === "高波動震盪") badgeClass = "volatility";
      
      mCard.className = `market-status-card ${badgeClass}`;
      mCard.innerHTML = `
        <div style="font-weight: bold; font-size: 14px; display: flex; align-items: center; justify-content: space-between;">
          <span>📈 ${m.name} (${m.symbol}) 收盤：${m.close.toLocaleString()} <span class="${changeClass}" style="font-weight: bold;">${changePrefix}${m.change_percent}%</span></span>
          <span class="market-badge ${badgeClass}">${m.regime}</span>
        </div>
        <div style="margin-top: 6px; font-size: 13px; opacity: 0.95;">
          🎯 <strong>大盤引導決策：</strong>${m.regime_note}
        </div>
      `;
    } else if (mCard) {
      mCard.style.display = "none";
    }

    const candidates = asArray(data.candidates);
    
    // 渲染空輸入時的提示 note
    const noteEl = $("candidateNote");
    if (noteEl) {
      if (symbols().length === 0 && candidates.length > 0) {
        noteEl.style.display = "block";
        noteEl.innerHTML = `<div style="font-size: 13px; color: var(--amber); margin-bottom: 10px; font-weight: bold; background: #fffdf5; border: 1px solid #fef3c7; padding: 10px; border-radius: 6px;">💡 偵測到股票代號輸入為空，系統已自動載入跨產業指標股池，並依今日大盤環境動態篩選出潛力股進行排序：</div>`;
      } else {
        noteEl.style.display = "none";
      }
    }

    // 分組 A, B, C
    const gradeA = [];
    const gradeB = [];
    const gradeC = [];
    
    candidates.forEach(item => {
      const g = item.grade || "B";
      if (g === "A") gradeA.push(item);
      else if (g === "C") gradeC.push(item);
      else gradeB.push(item);
    });

    const riskLevel = m ? m.risk_level : null;
    const renderCard = (item) => `
      <article class="candidate">
        <strong>
          <span>${item.symbol} · ${item.action}</span>
          <span class="${item.score >= 5 ? "pos" : item.score <= -2 ? "neg" : "watch"}">分數 ${item.score}</span>
        </strong>
        <p>截至 ${item.last_date}，收盤 ${item.last_close}</p>
        ${modelLine(item.model, riskLevel)}
        <ul>${asArray(item.reasons).map(reason => `<li>${tidyNumbers(reason)}</li>`).join("")}</ul>
        ${aiPredictorLine(item.ai_predictor)}
        ${calibratedModelPanel(item.model, riskLevel)}
      </article>
    `;

    if (listA) {
      listA.innerHTML = gradeA.length 
        ? gradeA.map(renderCard).join("") 
        : "<p style='color: var(--muted); padding: 8px;'>無 A 級候選股</p>";
    }
    if (listB) {
      listB.innerHTML = gradeB.length 
        ? gradeB.map(renderCard).join("") 
        : "<p style='color: var(--muted); padding: 8px;'>無 B 級觀察股</p>";
    }
    if (listC) {
      listC.innerHTML = gradeC.length 
        ? gradeC.map(renderCard).join("") 
        : "<p style='color: var(--muted); padding: 8px;'>無 C 級禁買股</p>";
    }
    
    // 渲染中期潛力股
    const potentials = asArray(data.potentials);
    const midTermRows = $("midTermPotentialRows");
    const midTermStatus = $("midTermStatus");
    if (midTermRows) {
      if (potentials.length === 0) {
        midTermRows.innerHTML = `<tr><td colspan="10" style="text-align: center; color: var(--muted); padding: 20px;">目前無符合條件的中期潛力股資料。</td></tr>`;
        if (midTermStatus) midTermStatus.textContent = "無資料";
      } else {
        if (midTermStatus) midTermStatus.textContent = `已完成 (${potentials.length} 檔)`;
        
        midTermRows.innerHTML = potentials.map(item => {
          let gradeColor = "#ef4444";
          let gradeBg = "rgba(239, 68, 68, 0.1)";
          if (item.grade === "A") {
            gradeColor = "#10b981";
            gradeBg = "rgba(16, 185, 129, 0.1)";
          } else if (item.grade === "B") {
            gradeColor = "#f59e0b";
            gradeBg = "rgba(245, 158, 11, 0.1)";
          } else if (item.grade === "C") {
            gradeColor = "#3b82f6";
            gradeBg = "rgba(59, 130, 246, 0.1)";
          }
          
          const warningsHtml = asArray(item.warnings).map(w => {
            const isDanger = w.includes("警告") || w.includes("陷阱") || w.includes("警訊") || w.includes("⚠️");
            const wColor = isDanger ? "#dc2626" : "var(--muted)";
            return `<div style="color: ${wColor}; font-size: 11px; margin-bottom: 2px; text-align: left;">${w}</div>`;
          }).join("");
          
          const safetyColor = item.safety_margin >= 20 ? "#10b981" : item.safety_margin >= 0 ? "var(--ink)" : "#ef4444";
          
          return `
            <tr>
              <td class="js-toggle-symbol" data-symbol="${escapeHtml(item.symbol)}" style="font-weight: bold; cursor: pointer; color: var(--blue);" title="點擊即可加入/移除 ${escapeHtml(item.symbol)}">
                ${item.symbol}<br><span style="font-size: 11px; color: var(--muted); font-weight: normal;">${item.name}</span>
              </td>
              <td style="text-align: center;">
                <span class="pill" style="background: ${gradeBg}; color: ${gradeColor}; border-color: ${gradeColor}; font-weight: bold; font-size: 11px; padding: 3px 6px;">
                  ${item.grade_label}
                </span>
                <div style="font-weight: bold; margin-top: 4px; font-size: 12px; color: ${gradeColor};">${item.score} 分</div>
                <div style="font-size: 9px; color: var(--muted); margin-top: 4px; line-height: 1.2; font-family: monospace; text-align: left;">
                  估值:${item.valuation_score} 成長:${item.growth_score}<br>
                  品質:${item.quality_score} 催化:${item.catalyst_score}<br>
                  風險:${item.risk_score}
                </div>
              </td>
              <td style="font-weight: bold; font-family: monospace; text-align: right;">${item.close} 元</td>
              <td style="font-family: monospace; text-align: center;">${item.fair_range[0]} - ${item.fair_range[1]} 元</td>
              <td style="font-weight: bold; color: ${safetyColor}; font-family: monospace; text-align: right;">
                ${item.safety_margin >= 0 ? "+" : ""}${item.safety_margin}%
              </td>
              <td style="font-size: 12px; max-width: 180px; word-wrap: break-word; white-space: normal; line-height: 1.4; text-align: left;">
                ${item.catalysts}
              </td>
              <td style="max-width: 200px; word-wrap: break-word; white-space: normal; line-height: 1.3;">
                ${warningsHtml}
              </td>
              <td style="font-size: 12px; font-family: monospace; line-height: 1.3; text-align: center;">${item.buy_range}</td>
              <td style="font-size: 11px; color: var(--muted); max-width: 200px; word-wrap: break-word; white-space: normal; line-height: 1.3; text-align: left;">
                <strong>停損：</strong>${item.stop_loss}<br>
                <strong>重檢：</strong>${item.take_profit}
              </td>
              <td style="text-align: center;">
                <button class="js-ai-analysis" data-symbol="${escapeHtml(item.symbol)}" type="button" style="font-size: 11px; padding: 4px 8px; margin: 0; background-color: var(--blue); color: white; border-color: var(--blue); border-radius: 4px; cursor: pointer;">🤖 AI 診斷</button>
              </td>
            </tr>
          `;
        }).join("");
      }
    }

    const codexLongTerm = data.codex_long_term || {};
    const codexLongTermPicks = asArray(codexLongTerm.picks);
    const codexLongTermRows = $("codexLongTermRows");
    const codexLongTermStatus = $("codexLongTermStatus");
    if (codexLongTermRows) {
      if (codexLongTermPicks.length === 0) {
        codexLongTermRows.innerHTML = `<tr><td colspan="10" style="text-align: center; color: var(--muted); padding: 20px;">目前無 Codex 長投評分資料。</td></tr>`;
        if (codexLongTermStatus) codexLongTermStatus.textContent = codexLongTerm.error ? `錯誤: ${codexLongTerm.error}` : "無資料";
      } else {
        if (codexLongTermStatus) codexLongTermStatus.textContent = `已完成 (${codexLongTerm.scanned || codexLongTermPicks.length} 檔)`;
        codexLongTermRows.innerHTML = codexLongTermPicks.map(item => {
          let gradeColor = "#ef4444";
          let gradeBg = "rgba(239, 68, 68, 0.1)";
          if (item.grade === "A") {
            gradeColor = "#10b981";
            gradeBg = "rgba(16, 185, 129, 0.1)";
          } else if (item.grade === "B") {
            gradeColor = "#0369a1";
            gradeBg = "rgba(14, 165, 233, 0.12)";
          } else if (item.grade === "C") {
            gradeColor = "#f59e0b";
            gradeBg = "rgba(245, 158, 11, 0.1)";
          }
          const scores = item.scores || {};
          const reasonsHtml = asArray(item.reasons).map(r => `<div style="font-size: 11px; line-height: 1.35;">${tidyNumbers(r)}</div>`).join("");
          const warningsHtml = asArray(item.warnings).map(w => {
            const danger = w.includes("陷阱") || w.includes("不足") || w.includes("偏弱");
            return `<div style="font-size: 11px; line-height: 1.35; color: ${danger ? "#dc2626" : "var(--muted)"};">${w}</div>`;
          }).join("");
          const margin = Number(item.margin_of_safety || 0);
          const marginColor = margin >= 15 ? "#10b981" : margin >= 0 ? "var(--ink)" : "#ef4444";
          return `
            <tr>
              <td class="js-toggle-symbol" data-symbol="${escapeHtml(item.symbol)}" style="font-weight: bold; cursor: pointer; color: var(--blue);" title="點擊即可加入/移除 ${escapeHtml(item.symbol)}">
                ${item.symbol}<br><span style="font-size: 11px; color: var(--muted); font-weight: normal;">${item.name || item.symbol}</span>
              </td>
              <td style="text-align: center;">
                <span class="pill" style="background: ${gradeBg}; color: ${gradeColor}; border-color: ${gradeColor}; font-weight: bold; font-size: 11px; padding: 3px 6px;">
                  ${item.grade_label}
                </span>
                <div style="font-weight: bold; margin-top: 4px; font-size: 12px; color: ${gradeColor};">${item.score} 分</div>
                <div style="font-size: 10px; color: var(--muted); margin-top: 4px; font-family: monospace;">${item.action || ""}</div>
              </td>
              <td style="font-weight: bold; font-family: monospace; text-align: right;">${item.close} 元</td>
              <td style="font-family: monospace; text-align: center;">${item.fair_range?.[0] ?? "-"} - ${item.fair_range?.[1] ?? "-"} 元</td>
              <td style="font-weight: bold; color: ${marginColor}; font-family: monospace; text-align: right;">${margin >= 0 ? "+" : ""}${margin}%</td>
              <td style="font-size: 10px; color: var(--muted); line-height: 1.35; font-family: monospace; text-align: left;">
                估值:${scores.valuation ?? "-"} 成長:${scores.growth ?? "-"}<br>
                品質:${scores.quality ?? "-"} 催化:${scores.catalyst ?? "-"}<br>
                風險:${scores.risk ?? "-"}
              </td>
              <td style="max-width: 190px; word-wrap: break-word; white-space: normal; text-align: left;">${reasonsHtml}</td>
              <td style="max-width: 210px; word-wrap: break-word; white-space: normal; text-align: left;">${warningsHtml}</td>
              <td style="font-size: 12px; font-family: monospace; text-align: center;">${item.buy_range || "-"}</td>
              <td style="text-align: center;">
                <button class="js-ai-analysis" data-symbol="${escapeHtml(item.symbol)}" type="button" style="font-size: 11px; padding: 4px 8px; margin: 0; background-color: var(--blue); color: white; border-color: var(--blue); border-radius: 4px; cursor: pointer;">🤖 AI 診斷</button>
              </td>
            </tr>
          `;
        }).join("");
      }
    }
    
    // Update portfolio allocation
    updatePortfolioAllocation(data.market_index, candidates);
  } catch (err) {
    const listA = $("candidateListA");
    if (listA) {
      listA.innerHTML = `<p>候選分析失敗：${err.message}</p>`;
    }
  } finally {
    setBusy("recommendToday", false);
  }
}

async function discoverToday() {
  const end = encodeURIComponent($("endDate").value);
  $("discoverStatus").textContent = "三家 Agent 正在並行計算選股中...";
  $("codexList").innerHTML = "<p>計算中</p>";
  $("antigravityList").innerHTML = "<p>計算中</p>";
  $("claudeList").innerHTML = "<p>計算中</p>";
  setBusy("discoverToday", true);

  try {
    const response = await fetch("/api/agent-signals", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({end, limit: 5}),
    });
    const combined = await readJson(response);
    const codexData  = combined.codex || {};
    const antiData   = combined.antigravity || [];
    const claudeData = combined.claude || [];

    // Codex returns a discover-style wrapper; Antigravity/Claude return plain arrays
    const codexCands  = asArray(codexData.candidates || codexData);
    const antiCands   = asArray(antiData);
    const claudeCands = asArray(claudeData);

    // 記錄三家所有推薦代碼(供即時報價取用)
    lastAgentPicks = [];
    [...codexCands, ...antiCands, ...claudeCands].forEach(c => {
      const s = (c.symbol || "").trim();
      if (s && !lastAgentPicks.includes(s)) lastAgentPicks.push(s);
    });

    // 預設:三家各取前 2 名(去重),取代過去只填 Codex 的清單
    const executablePick = (c) => c && c.symbol && c.grade !== "C";
    const topSyms = (arr) => asArray(arr).filter(executablePick).slice(0, 2).map(c => c.symbol).filter(Boolean);
    const merged = [];
    [...topSyms(codexCands), ...topSyms(antiCands), ...topSyms(claudeCands)].forEach(s => {
      if (s && !merged.includes(s)) merged.push(s);
    });
    if (merged.length) {
      $("symbolInput").value = merged.join(",");
    }

    $("discoverStatus").textContent =
      `Codex ${codexCands.length}｜Antigravity ${antiCands.length}｜Claude ${claudeCands.length} 檔 · ` +
      `決策帳本 ${combined.ledger?.status || "unknown"} · 分數已標準化(校準機率基準 0–10,三家可比)`;

    $("codexList").innerHTML = codexCands.length
      ? codexCands.map(c => renderAgentCard(c, "codex")).join("")
      : "<p>無候選股</p>";
    $("antigravityList").innerHTML = antiCands.length
      ? antiCands.map(c => renderAgentCard(c, "anti")).join("")
      : "<p>無候選股</p>";
    $("claudeList").innerHTML = claudeCands.length
      ? claudeCands.map(c => renderAgentCard(c, "claude")).join("")
      : "<p>無候選股 (目前 regime 建議持守現金)</p>";

    refreshQuotes();   // 報價改用 三家推薦 ∪ 決策中心 ∪ 持股
    recommendToday();
    nextDayPlan();
  } catch (err) {
    $("discoverStatus").textContent = "Agent 選股失敗: " + err.message;
    const errHtml = `<p>${err.message}</p>`;
    $("codexList").innerHTML = $("antigravityList").innerHTML = $("claudeList").innerHTML = errHtml;
  } finally {
    setBusy("discoverToday", false);
  }
}

// 共同錨定校準機率 → 0–10 標準化分(三家同基準,才可跨家比較)
// 50%→5、58%→7、62%→8、70%→10、42%→3,夾在 0–10
function standardizedScore(item) {
  let prob = item.probability_up;
  if (prob === undefined || prob === null) {
    const m = item.model || {};
    prob = (m.calibrated_probability_up !== undefined && m.calibrated_probability_up !== null)
      ? m.calibrated_probability_up : m.probability_up;
  }
  if (prob === undefined || prob === null) return null;
  return Math.max(0, Math.min(10, 5 + (Number(prob) - 50) * 0.25));
}

function renderAgentCard(item, agentType) {
  const nativeVal = item.discovery_score !== undefined ? item.discovery_score : item.score;
  const nativeScore = Number(nativeVal || 0);
  const std = standardizedScore(item);                 // 標準化分(可比較)
  const shown = std !== null ? std : nativeScore;
  const cls = shown >= 6.5 ? "pos" : shown <= 4 ? "neg" : "watch";
  const symbol = item.symbol || "";
  const name = item.name || "";
  const sector = item.sector ? `<span class="pill">${item.sector}</span>` : "";
  const gradePill = item.grade_label ? `<span class="pill">${item.grade_label}</span>` : "";
  const codexPill = item.codex_score !== undefined && item.codex_score !== null
    ? `<span class="pill">Codex v2 ${Number(item.codex_score).toFixed(1)}</span>`
    : "";
  const regimePill = item.regime_label
    ? `<span class="pill" style="background:#e0f2fe;color:#0369a1;border-color:#bae6fd;">${item.regime_label}</span>`
    : "";
  const reasonsHtml = asArray(item.reasons).slice(0, 4).map(r => `<li>${tidyNumbers(r)}</li>`).join("");
  const dateClose = item.last_date
    ? `<p style="margin:4px 0;font-size:12px;color:var(--muted)">截至 ${item.last_date}，收盤 ${item.last_close || "-"}</p>`
    : "";
  const nativeLabel = Number.isInteger(nativeScore) ? nativeScore : nativeScore.toFixed(1);
  const scoreLabel = std !== null ? std.toFixed(1) : nativeLabel;
  const scoreTitle = std !== null ? `標準化分(校準機率基準,三家同尺度可比較)。此家原始分：${nativeLabel}` : "原始分";
  // Check if this symbol is currently selected to show active state
  const currentSyms = $("symbolInput").value.split(",").map(s => s.trim()).filter(Boolean);
  const isSelected = currentSyms.includes(symbol);
  return `<article class="agent-card js-toggle-symbol${isSelected ? " agent-card--selected" : ""}" data-symbol="${escapeHtml(symbol)}"
    title="點擊即可加入/移除 ${escapeHtml(symbol)}。可多選">
    <strong>
      <span>${symbol} ${name} ${sector} ${regimePill}</span>
      <span class="${cls}" title="${scoreTitle}">${scoreLabel}分</span>
    </strong>
    <div style="margin:3px 0;font-size:12px">${gradePill}${codexPill}</div>
    ${dateClose}
    <ul style="margin:4px 0 0;padding-left:14px;font-size:12px;color:var(--muted)">${reasonsHtml}</ul>
  </article>`;
}

function toggleSymbol(symbol, cardEl) {
  const input = $("symbolInput");
  let syms = input.value.split(",").map(s => s.trim()).filter(Boolean);
  const idx = syms.indexOf(symbol);
  if (idx === -1) {
    syms.push(symbol);
    if (cardEl && cardEl.classList) cardEl.classList.add("agent-card--selected");
  } else {
    syms.splice(idx, 1);
    if (cardEl && cardEl.classList) cardEl.classList.remove("agent-card--selected");
  }
  input.value = syms.join(",");
  if ($("universeGrid")) {
    loadUniverse();
  }
  
  // Instantly trigger updates
  refreshQuotes();
  recommendToday();
  nextDayPlan();
}

// Keep backward-compat alias for candidate cards rendered by recommendToday
function setSymbolFromAgent(symbol) {
  toggleSymbol(symbol, { classList: { add() {}, remove() {} } });
}

async function nextDayPlan() {
  try {
    setBusy("nextDayPlan", true);
    $("planList").innerHTML = "<p>產生明日計畫中</p>";
    const res = await fetch("/api/next-day-plan", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        // 修正：持股欄的標的也要納入規劃，否則持股(如 ETF)會被誤標「查無報價」。
        symbols: [...new Set([...symbols(), ...positions().map(p => p.symbol)])],
        positions: positions(),
        end: $("endDate").value,
        lookback_days: 320
      })
    });
    const data = await readJson(res);
    const plans = asArray(data.plans);
    const m = data.market_index;
    const riskLevel = m ? m.risk_level : null;
    
    // Update top market risk panel if available
    if (m) {
      updateMarketRiskPanel(m);
    }

    const requestedPositions = positions();
    const returnedSymbols = new Set(plans.map(item => item.symbol));
    const missingPositions = requestedPositions.filter(item => !returnedSymbols.has(item.symbol));
    const planCards = plans.map(item => {
      const gain = item.held && item.unrealized_gain !== null ? `<span class="pill">未實現 ${pct(item.unrealized_gain)}</span>` : `<span class="pill">未持有</span>`;
      const cls = item.action.includes("買進") || item.action.includes("續抱") || item.action.includes("加碼") ? "pos" : item.action.includes("賣") || item.action.includes("減碼") ? "neg" : "watch";
      return `<article class="candidate">
        <strong>
          <span>${item.symbol} · <span class="${cls}">${item.action}</span></span>
          <span>分數 ${item.score}</span>
        </strong>
        <p>截至 ${item.as_of}，收盤 ${item.last_close} ${gain}</p>
        ${modelLine(item.model, riskLevel)}
        <ul>${asArray(item.reasons).map(reason => `<li>${tidyNumbers(reason)}</li>`).join("")}</ul>
        ${aiPredictorLine(item.ai_predictor)}
        ${calibratedModelPanel(item.model, riskLevel)}
      </article>`;
    });
    const missingCards = missingPositions.map(item => `<article class="candidate" style="border-color: var(--red);">
      <strong><span>${item.symbol} · <span class="neg">未能產生計畫</span></span></strong>
      <p>可能原因：代號格式（上市 .TW／上櫃 .TWO）、資料源查無此代號、或上市未滿 80 個交易日（計畫需 ≥80 根日 K）。持股仍會列入報價追蹤。</p>
    </article>`);
    $("planList").innerHTML = [...planCards, ...missingCards].join("") || "<p>沒有明日計畫資料，請確認股票代號或區間。</p>";
    refreshQuotes();   // 持股/決策中心更新後,報價同步涵蓋
    saveSnapshot("plan");
  } catch (err) {
    $("planList").innerHTML = `<p>明日計畫失敗：${err.message}</p>`;
  } finally {
    setBusy("nextDayPlan", false);
  }
}

async function loadDailyPerformance() {
  try {
    $("dailyPerfStatus").textContent = "計算中…";
    const end = encodeURIComponent($("endDate").value);
    const res = await fetch(`/api/daily-performance?end=${end}`);
    const data = await readJson(res);
    const agents = asArray(data.agents);
    if (!agents.length) {
      $("dailyPerfStatus").textContent = data.error || "無資料";
      $("dailyPerfPanel").innerHTML = "<p>暫無昨日績效資料。</p>";
      return;
    }
    $("dailyPerfStatus").textContent = `選股日 ${data.pick_date} → 評估 ${data.eval_date}`;
    $("dailyPerfPanel").innerHTML = agents.map(a => {
      const avg = a.avg_return;
      const cls = avg === null ? "watch" : avg >= 0 ? "pos" : "neg";
      const avgText = avg === null ? "—" : pct(avg);
      const picks = asArray(a.picks).map(p => {
        const r = p.return;
        const rc = r === null ? "watch" : r >= 0 ? "pos" : "neg";
        return `<li><span>${p.symbol}</span> <span class="${rc}">${r === null ? "—" : pct(r)}</span></li>`;
      }).join("");
      // Claude 0 檔＝風控紀律（BLACK 期選股器全數觀望、拒絕進場），不是故障；需明說以免誤判。
      const zeroNote = (a.agent.includes("Claude") && a.n === 0)
        ? `<p style="font-size:12px;color:#b45309;background:#fffbeb;border:1px solid #fde68a;border-radius:6px;padding:6px 8px;margin:6px 0 0;">0 檔＝風控紀律：大盤避險（BLACK/空頭）期間，Claude 短線選股器全數「觀望、拒絕進場」，故無實現報酬可計（非故障）。Claude 主力已轉中長線價值引擎 → 見<a href="/">首頁決策帳本</a>。</p>`
        : "";
      return `<article class="candidate">
        <strong>
          <span>${a.agent}</span>
          <span class="${cls}">平均 ${avgText}</span>
        </strong>
        <p style="font-size:12px;color:var(--muted)">前一交易日選股 ${a.n} 檔的實現報酬</p>
        ${zeroNote}
        <ul style="list-style:none;padding-left:0;margin:6px 0 0;font-size:13px">${picks}</ul>
      </article>`;
    }).join("");
  } catch (err) {
    $("dailyPerfStatus").textContent = `失敗：${err.message}`;
    $("dailyPerfPanel").innerHTML = `<p>每日績效載入失敗：${err.message}</p>`;
  }
}

function safeBind(id, handler) {
  const el = $(id);
  if (el) el.addEventListener("click", handler);
}

function bindActions() {
  safeBind("planSave", () => saveInvestmentPlan(planFromForm()));
  safeBind("planMarkExecuted", () => {
    const plan = planFromForm();
    if (plan.reserve.executed >= plan.reserve.tranches) { $("planSaveNote").textContent = "已全部執行完畢"; return; }
    plan.reserve.executed += 1;
    return saveInvestmentPlan(plan);
  });
  safeBind("homePositionSave", async () => {
    const input = $("homePositionInput");
    if (!input) return;
    const v = input.value.trim();
    let parsed;
    try { parsed = validatePositionsRaw(v); }
    catch (err) { setPositionCloudStatus(err.message, false); return; }
    const canonical = positionsToRaw(parsed);
    input.value = canonical;
    if (canonical) browserStore.setItem(POSITION_STORAGE_KEY, canonical);
    else browserStore.removeItem(POSITION_STORAGE_KEY);
    if ($("positionInput")) $("positionInput").value = canonical;
    _heldSet = null;                    // 讓卡片的 💼 標記重算
    renderMyHoldings();
    await saveCloudPositions(parsed);
    if (ledgerSignals) renderLedger(document.querySelector(".ledger-filter.active")?.dataset.filter || "all");
  });
  safeBind("homePositionCloudSync", configurePositionCloud);
  safeBind("ownerPairingCreate", createOwnerPairing);
  safeBind("ownerPairingClaim", claimOwnerPairing);
  $("ownerPairingInput")?.addEventListener("keydown", event => { if (event.key === "Enter") claimOwnerPairing(); });
  safeBind("brokerPositionRefresh", reloadBrokerViews);
  $("brokerLedgerDetails")?.addEventListener("toggle", e => { if (e.target.open) loadBrokerLedger(); });
  safeBind("portfolioNavRefresh", loadPortfolioNav);
  $("timingResearchDetails")?.addEventListener("toggle", e => { if (e.target.open) loadTimingResearch(); });
  safeBind("brokerPositionAdopt", adoptBrokerInventory);
  safeBind("brokerPositionDisable", async () => {
    const manual = validatePositionsRaw($("homePositionInput")?.value || "");
    if (await saveCloudPositions(manual, false)) applyCloudPositions(manual, false);
  });
  safeBind("dailyHistoryRefresh", loadDailyHistory);
  safeBind("klineLookupButton", lookupKlineChart);
  $("klineLookupInput")?.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); lookupKlineChart(); } });
  $("dailyHistoryDate")?.addEventListener("change", loadDailyHistoryDay);
  $("marketResearchMode")?.addEventListener("change", renderMarketResearch);
  document.addEventListener("click", event => {
    const closeModal = event.target.closest(".js-ai-modal-close");
    if (closeModal) { closeAiModal(); return; }
    const closeReplay = event.target.closest(".js-replay-close");
    if (closeReplay) {
      const replayPanel = $("replayResultsPanel");
      if (replayPanel) replayPanel.style.display = "none";
      return;
    }
    const aiButton = event.target.closest(".js-ai-analysis");
    if (aiButton && isValidSymbol(aiButton.dataset.symbol)) {
      askAiAnalysis(aiButton.dataset.symbol);
      return;
    }
    const symbolTarget = event.target.closest(".js-toggle-symbol, .universe-card[data-symbol]");
    if (symbolTarget && isValidSymbol(symbolTarget.dataset.symbol)) {
      toggleSymbol(symbolTarget.dataset.symbol, symbolTarget);
    }
  });
}

// Set endDate to today if not already set
const endDateEl = $("endDate");
if (endDateEl && !endDateEl.value) {
  endDateEl.value = taipeiDateString();
}

bindActions();
loadDataFreshness();
loadDailyValueState();
loadMarketStress();
loadDecisionLedger();
runDailyJobs();
loadEtfScreen();
loadRegulatory();
loadChips();
loadDividends();

// 處置股／注意股（永豐 punish／notice，盤後批次）：只作風險標記，不改任何判定。
let regulatoryFlags = {};
async function loadRegulatory() {
  try {
    const data = await readJson(await fetch("/api/regulatory", {cache: "no-store"}));
    regulatoryFlags = data.flags || {};
    if (dailyValueState) renderDailyValuePanel();
  } catch (err) { regulatoryFlags = {}; }
}
function regBadge(symbol) {
  const flags = asArray(regulatoryFlags[String(symbol || "").split(".")[0]]);
  return flags.map(f => ` <span class="pill" style="font-size:11px;color:#b91c1c;border-color:#fecaca;" title="公開監理資訊，僅作風險提示">⚠ ${escapeHtml(f)}</span>`).join("");
}

// 籌碼與動能研究表（盤後批次 run_chip_flow.py）：只作研究脈絡，不改任何判定。
let chipReport = null;
async function loadChips() {
  const section = $("chipSection");
  if (!section) return;
  try {
    const res = await fetch("/api/chips", {cache: "no-store"});
    if (!res.ok) { section.style.display = "none"; return; }
    chipReport = await res.json();
  } catch (err) { section.style.display = "none"; return; }
  section.style.display = "";
  const filter = $("chipFilter");
  const groups = [...new Set(asArray(chipReport.rows).flatMap(r => asArray(r.watch_groups)))];
  const keep = filter.value;
  filter.innerHTML = `<option value="all">全部</option><option value="pool">母池</option><option value="watch">節目觀察清單（全部）</option>`
    + groups.map(g => `<option value="g:${escapeHtml(g)}">節目：${escapeHtml(g)}</option>`).join("");
  if (keep) filter.value = keep;
  filter.onchange = renderChips;
  $("chipSort").onchange = renderChips;
  renderChips();
}
function renderChips() {
  const d = chipReport;
  if (!d) return;
  const panel = $("chipPanel"), status = $("chipStatus");
  const f = $("chipFilter").value || "all", key = $("chipSort").value || "trust20";
  let rows = asArray(d.rows).filter(r => f === "all" || (f === "pool" && r.in_pool)
    || (f === "watch" && asArray(r.watch_groups).length) || (f.startsWith("g:") && asArray(r.watch_groups).includes(f.slice(2))));
  const dir = key === "discount_pct" ? 1 : -1;
  rows = rows.slice().sort((a, b) => (a[key] == null) - (b[key] == null) || dir * ((a[key] ?? 0) - (b[key] ?? 0)));
  const win = d.flow_window || {};
  if (status) status.textContent = `${d.as_of || "—"} · 法人 ${win.days || 0}/20 日 · ${rows.length} 檔`;
  const sgn = (v, digits = 2) => v == null ? "—" : `<span style="color:${v > 0 ? "#c62828" : v < 0 ? "#137333" : "inherit"};">${v > 0 ? "+" : ""}${Number(v).toFixed(digits)}</span>`;
  const ma = s => s ? `${sgn(s.cagr_pct, 1)}<span style="color:var(--muted);">／${Number(s.hold_cagr_pct).toFixed(1)}</span>` : "—";
  const both = rows.filter(r => r.revenue_high_12m && (r.revenue_yoy_pct ?? 0) > 20 && (r.foreign20 ?? 0) > 0 && (r.trust20 ?? 0) > 0);
  const month = (asArray(d.rows).find(r => r.revenue_month) || {}).revenue_month || "";
  const body = rows.map(r => `<tr>
      <td style="white-space:nowrap;">${escapeHtml(r.code)} ${escapeHtml(r.name || "")}${r.in_pool ? ' <span class="pill" style="font-size:10.5px;">母池</span>' : ""}${typeof regBadge === "function" ? regBadge(r.code) : ""}</td>
      <td>${r.close ?? "—"}</td><td>${sgn(r.discount_pct, 1)}</td>
      <td style="white-space:nowrap;">${sgn(r.vs_ma20_pct, 1)} / ${sgn(r.vs_ma60_pct, 1)}</td>
      <td>${sgn(r.revenue_yoy_pct, 1)}${r.revenue_high_12m ? " ⭐" : ""}</td>
      <td style="white-space:nowrap;">${sgn(r.foreign5)} / ${sgn(r.foreign20)}</td><td style="white-space:nowrap;">${sgn(r.trust5)} / ${sgn(r.trust20)}</td>
      <td>${sgn(r.trust_streak, 0)}</td>
      <td style="white-space:nowrap;">${r.big400_pct == null ? "—" : Number(r.big400_pct).toFixed(1)}${r.big400_change_pp == null ? "" : `（${sgn(r.big400_change_pp)}）`}</td>
      <td style="white-space:nowrap;">${ma(r.ma20_strategy)}</td><td style="white-space:nowrap;">${ma(r.ma60_strategy)}</td></tr>`).join("");
  panel.innerHTML = `
    ${both.length ? `<p style="font-size:12.5px;margin:0 0 8px;"><b>營收創 12 月新高（年增 &gt;20%）＋外資、投信 20 日同步買超：</b>${escapeHtml(both.map(r => `${r.code} ${r.name || ""}`).join("、"))}<span style="color:var(--muted);">（2 年回測：新訊號 60 日平均超額 +11.9%，但中位數 −0.9%，靠少數大漲股拉高；不是買進訊號）</span></p>` : ""}
    <div style="overflow:auto;max-height:560px;"><table style="font-size:12.5px;"><thead><tr>
      <th>代號／名稱</th><th>收盤</th><th title="相對近 252 交易日盤中最高價；不是合理價折扣">距一年盤中高點%</th><th>月線/季線乖離%</th><th title="⭐ = 創 12 個月新高">${escapeHtml(month)} 營收 YoY%</th>
      <th>外本比 5日/20日%</th><th>投本比 5日/20日%</th><th>投信連買(+)/賣(−)</th><th>≥400張%（週變化）</th>
      <th title="近 5 年，含息、扣成本；斜線後為買進持有年化">MA20 進出／持有 年化%</th><th title="近 5 年，含息、扣成本；斜線後為買進持有年化">MA60 進出／持有 年化%</th></tr></thead>
      <tbody>${body}</tbody></table></div>
    <p style="font-size:11.5px;color:var(--muted);margin:10px 0 0;line-height:1.6;">${escapeHtml(d.disclaimer || "")}<br>
      ${escapeHtml(Object.values(d.definitions || {}).join("；"))}<br>
      資料來源：${escapeHtml(Object.values(d.sources || {}).join("；"))}。觀察清單來源：${escapeHtml(d.watchlist_source || "")}。紅 = 正／買超，綠 = 負／賣超。</p>`;
}

let dividendDoc = null;
async function loadDividends() {
  const section = $("dividendSection");
  if (!section) return;
  try {
    const res = await fetch("/api/dividends", {cache: "no-store"});
    if (!res.ok) { section.style.display = "none"; return; }
    dividendDoc = await res.json();
  } catch (err) { section.style.display = "none"; return; }
  section.style.display = "";
  $("dividendAll").onchange = renderDividends;
  renderDividends();
}
function heldByCode() {
  const held = new Map();
  effectiveHoldings().forEach(p => {
    const code = String(p.symbol || "").split(".")[0];
    held.set(code, (held.get(code) || 0) + Number(p.shares || 0));
  });
  return held;
}
function dividendAmount(value) {
  return value == null ? '<span style="color:var(--muted);">待公告</span>' : Number(value).toFixed(3);
}
function dateOrPending(value) {
  return value ? escapeHtml(value) : '<span style="color:var(--muted);">待公告</span>';
}
// 我持有的 ETF：有預告就列下一次，沒有就列最近一次，讓每一檔都看得到日期。
function renderHeldDividends(held, today) {
  const box = $("dividendHeldPanel");
  if (!box) return;
  const d = dividendDoc;
  const codes = [...held.keys()].filter(code => code.startsWith("00"));
  if (!codes.length) {
    box.innerHTML = `<p style="font-size:12.5px;color:var(--muted);margin:0 0 8px;">此裝置尚未讀到持股，下方表格不會標註「持有」。到「我的持股」輸入或完成配對後會自動顯示。</p>`;
    return;
  }
  const rows = codes.map(code => {
    const upcoming = asArray(d.rows).filter(r => r.code === code).sort((a, b) => a.ex_date.localeCompare(b.ex_date));
    const next = upcoming.find(r => r.ex_date >= today) || upcoming[0];
    const last = (d.etf_latest || {})[code];
    const row = next || last;
    const status = next ? (next.ex_date < today ? "已除息，待發放" : "即將除息") : last ? "最近一次（尚無新公告）" : "近兩年查無配息紀錄";
    const name = next?.name || asArray(dailyValueState?.evaluations).find(e => e.symbol?.split(".")[0] === code)?.name || "";
    const estimate = row?.cash_dividend != null ? formatNT(row.cash_dividend * held.get(code)) : "—";
    return {sort: next ? next.ex_date : "9999", html: `<tr style="background:#f0fdf4;"><td>${escapeHtml(code)} ${escapeHtml(name)}</td><td>${escapeHtml(status)}</td>
      <td>${row ? dateOrPending(row.ex_date) : "—"}</td><td>${next ? escapeHtml(next.last_buy_date || "—") : "—"}</td>
      <td>${row ? dateOrPending(row.record_date) : "—"}</td><td>${row ? dateOrPending(row.pay_date) : "—"}</td>
      <td>${row ? dividendAmount(row.cash_dividend) : "—"}</td><td>${Number(held.get(code)).toLocaleString()} 股｜${estimate}</td></tr>`};
  }).sort((a, b) => a.sort.localeCompare(b.sort));
  box.innerHTML = `<h3 style="font-size:14px;margin:0 0 6px;">我持有的 ETF</h3><div style="overflow:auto;"><table style="font-size:12.5px;"><thead><tr>
      <th>ETF</th><th>狀態</th><th>除息日</th><th>最後買進日</th><th title="收益分配基準日：這天仍登記為受益人才有配息">基準日</th><th>發放日</th><th>每單位（元）</th><th title="目前股數 × 每單位配息，未扣二代健保補充保費與匯費">持股｜估算可領</th></tr></thead>
      <tbody>${rows.map(r => r.html).join("")}</tbody></table></div>
    <p style="font-size:11.5px;color:var(--muted);margin:6px 0 10px;">估算可領＝目前股數×每單位配息，未扣二代健保補充保費與匯費；已除息的那一次，要在最後買進日前就持有才領得到。</p>`;
}
function renderDividends() {
  const d = dividendDoc;
  if (!d) return;
  const all = $("dividendAll").checked;
  const held = heldByCode();
  const today = String(d.as_of || "").slice(0, 10);
  renderHeldDividends(held, today);
  // 已除息待發放只對持有者有意義；其他 ETF 留給「顯示全部」，預設清單才不會被洗版。
  const rows = asArray(d.rows).filter(r => all || held.has(r.code) || (r.ex_date >= today && (r.is_etf || r.tracked)));
  $("dividendStatus").textContent = `${today} · ${rows.length} 筆`;
  $("dividendPanel").innerHTML = rows.length ? `<div style="overflow:auto;max-height:420px;"><table style="font-size:12.5px;"><thead><tr>
      <th>除息日</th><th>最後買進日</th><th title="收益分配基準日：這天仍登記為受益人才有配息">基準日</th><th>發放日</th><th>代號／名稱</th><th>類別</th><th>現金股利（元）</th><th>市場</th></tr></thead><tbody>`
    + rows.map(r => `<tr${held.has(r.code) ? ' style="background:#f0fdf4;font-weight:600;"' : ""}><td>${escapeHtml(r.ex_date)}${r.ex_date < today ? '<div style="font-size:11px;color:var(--muted);font-weight:400;">已除息，待發放</div>' : ""}</td><td>${escapeHtml(r.last_buy_date || "")}</td>
        <td>${r.is_etf ? dateOrPending(r.record_date) : "—"}</td><td>${r.is_etf ? dateOrPending(r.pay_date) : "—"}</td>
        <td>${escapeHtml(r.code)} ${escapeHtml(r.name || "")}${held.has(r.code) ? ' <span class="pill" style="font-size:10.5px;background:#dcfce7;color:#166534;border-color:#86efac;">持有</span>' : ""}${r.tracked ? ' <span class="pill" style="font-size:10.5px;">關注</span>' : ""}</td>
        <td>${escapeHtml(r.kind || "")}${r.is_etf ? "（ETF）" : ""}</td>
        <td>${dividendAmount(r.cash_dividend)}</td>
        <td>${escapeHtml(r.market || "")}</td></tr>`).join("")
    + `</tbody></table></div><p style="font-size:11.5px;color:var(--muted);margin:8px 0 0;">最後買進日 = 除息日前一個交易日；基準日是收益分配的權利登記日，發放日是配息入帳日。配息率不等於報酬率：除息當天股價會扣掉配息。來源：${escapeHtml(d.sources || "")}。</p>`
    : `<p style="font-size:12.5px;color:var(--muted);">近期沒有 ETF 或關注標的除息。</p>`;
}

async function loadEtfScreen() {
  const section = $("etfScreenSection"), panel = $("etfScreenPanel"), status = $("etfScreenStatus");
  if (!section || !panel) return;
  let d;
  try {
    const res = await fetch("/api/etf/screen", {cache: "no-store"});
    if (!res.ok) { section.style.display = "none"; return; }
    d = await res.json();
  } catch (err) { section.style.display = "none"; return; }
  section.style.display = "";
  const cov = d.coverage || {};
  if (status) status.textContent = `${d.trade_date || "—"} · 候選 ${asArray(d.candidates).length} 檔 · 成交值歷史 ${cov.amount_history_days || 0} 日`;
  const num = (v, digits = 1) => v == null ? "—" : Number(v).toFixed(digits);
  const byCode = Object.fromEntries(asArray(d.candidates).map(c => [c.code, c]));
  const nameOf = code => byCode[code] ? `${code} ${byCode[code].name || ""}` : code;
  const changes = (asArray(d.new_entries).length || asArray(d.exits).length)
    ? `<p style="font-size:12.5px;margin:0 0 8px;">相較 ${escapeHtml(d.compared_with || "前次")}：`
      + (asArray(d.new_entries).length ? `<b style="color:#137333;">新進研究候選</b> ${escapeHtml(asArray(d.new_entries).map(nameOf).join("、"))}　` : "")
      + (asArray(d.exits).length ? `<b style="color:#b45309;">不再符合</b> ${escapeHtml(asArray(d.exits).join("、"))}` : "")
      + `</p>`
    : `<p style="font-size:12.5px;color:var(--muted);margin:0 0 8px;">${d.compared_with ? `相較 ${escapeHtml(d.compared_with)} 名單沒有變化。` : "首次篩選，之後每日盤後比較新進與退出。"}</p>`;
  const checks = asArray(d.stop_checks).map(c => `<div style="padding:5px 0;border-top:1px dashed #ddd6fe;font-size:12.5px;">
      <b>${escapeHtml(c.code)} ${escapeHtml(c.name || "")}</b>
      <span style="color:var(--muted);">｜規模 ${num(c.aum_billion_twd, 0)} 億｜折溢價 ${num(c.premium_pct, 2)}%</span>
      ${asArray(c.flags).length ? `<div style="color:#b91c1c;">⚠ 建議檢查是否停扣：${escapeHtml(asArray(c.flags).join("；"))}</div>`
        : `<span style="color:#137333;">｜未觸發停扣檢查</span>`}
      ${c.meets_candidate_criteria ? "" : `<div style="color:#b45309;">目前不符合研究候選條件</div>`}
    </div>`).join("");
  const groups = {};
  asArray(d.candidates).forEach(c => (groups[c.category || "其他"] ||= []).push(c));
  const table = Object.entries(groups).map(([cat, rows]) => `<details style="margin-top:6px;"><summary style="cursor:pointer;font-size:13px;font-weight:600;">${escapeHtml(cat)}（${rows.length}）</summary>
      <div style="overflow:auto;"><table><thead><tr><th>代號／名稱</th><th>規模（億）</th><th>20 日均成交值（億）</th><th>受益人數</th><th>上市年資</th><th>折溢價</th><th>費用</th></tr></thead><tbody>`
      + rows.map(c => `<tr><td>${escapeHtml(c.code)} ${escapeHtml(c.name || "")}${c.in_subpool ? "（子軌）" : ""}${asArray(d.new_entries).includes(c.code) ? " 🆕" : ""}</td>
        <td>${num(c.aum_billion_twd, 0)}</td><td>${num(c.avg_amount_billion_twd, 2)}${c.amount_days ? `（${c.amount_days} 日）` : ""}</td>
        <td>${c.holders == null ? "—" : Number(c.holders).toLocaleString()}</td><td>${num(c.years_listed)}</td>
        <td>${num(c.premium_pct, 2)}%</td><td>${escapeHtml(c.fee_status || "")}</td></tr>`).join("")
      + `</tbody></table></div></details>`).join("");
  panel.innerHTML = `${changes}
    ${checks ? `<h3 style="font-size:14px;margin:8px 0 2px;">ETF 子軌停扣檢查</h3>${checks}` : ""}
    <h3 style="font-size:14px;margin:12px 0 2px;">研究候選（依類別，類別內依受益人數）</h3>${table}
    <p style="font-size:11.5px;color:var(--muted);margin:10px 0 0;line-height:1.6;">${escapeHtml(d.method || "")}<br>${escapeHtml(d.disclaimer || "")}
      資料來源：${escapeHtml(Object.values(d.sources || {}).join("；"))}。</p>`;
}

async function loadUniverse() {
  try {
    const res = await fetch("/api/universe");
    const data = await readJson(res);
    const universe = asArray(data);
    $("universeCount").textContent = `${universe.length} 檔週選標的`;
    
    $("universeGrid").innerHTML = universe.map(stock => {
      const isSelected = $("symbolInput").value.split(",").map(s => s.trim()).filter(Boolean).includes(stock.symbol);
      return `
        <div class="universe-card ${isSelected ? 'selected' : ''}" 
             style="
               background: ${isSelected ? 'rgba(0, 240, 255, 0.05)' : 'rgba(255, 255, 255, 0.02)'};
               border: 1px solid ${isSelected ? 'var(--green)' : 'var(--line)'};
               border-left: 4px solid ${isSelected ? 'var(--green)' : 'var(--line)'};
               border-radius: 6px;
               padding: 8px 12px;
               cursor: pointer;
               font-size: 13px;
               transition: all 0.2s ease;
             "
             data-symbol="${escapeHtml(stock.symbol)}"
             title="點擊以選取/取消選取 ${escapeHtml(stock.symbol)}"
        >
          <div style="display: flex; justify-content: space-between; font-weight: bold;">
            <span>${stock.name}</span>
            <span style="font-family: monospace; color: var(--muted);">${stock.symbol}</span>
          </div>
          <div style="font-size: 11px; color: var(--muted); margin-top: 4px;">
            ${stock.sector || "一般類股"}
          </div>
        </div>
      `;
    }).join("");
  } catch (err) {
    $("universeCount").textContent = `載入失敗: ${err.message}`;
  }
}

async function loadMarketNews() {
  try {
    const end = encodeURIComponent($("endDate").value);
    const res = await fetch(`/api/news?date=${end}`);
    const data = await readJson(res);
    const news = asArray(data.news);
    
    if (news.length > 0) {
      $("focusNewsPanel").style.display = "block";
      $("focusNewsGrid").innerHTML = news.map(item => {
        let badgeColor = '#666';
        if (item.category === '大盤市場') badgeColor = '#00f0ff';
        if (item.category === '個股焦點') badgeColor = '#00ff66';
        if (item.category === '環境特徵') badgeColor = '#ffb700';
        if (item.category === '社群情緒') badgeColor = '#ff0055';
        
        return `
          <div style="background: rgba(0,0,0,0.2); border: 1px solid var(--line); border-radius: 6px; padding: 10px; font-size: 13px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
              <span class="pill" style="border-color: ${badgeColor}; color: ${badgeColor}; font-size: 10px; padding: 1px 5px; border-radius: 3px; font-weight: bold;">
                ${item.category}
              </span>
              <span style="font-size: 11px; color: var(--muted); font-family: monospace;">
                ${item.time}
              </span>
            </div>
            <div style="color: var(--text); line-height: 1.4;">
              ${item.title}
            </div>
          </div>
        `;
      }).join("");
    } else {
      $("focusNewsPanel").style.display = "none";
    }
  } catch (err) {
    console.error("Error loading market news:", err);
    $("focusNewsPanel").style.display = "none";
  }
}

// --- 1. Smart Portfolio Allocator ---
function updatePortfolioAllocation(marketIndex, candidates) {
  const panel = $("portfolioAllocationPanel");
  if (!panel) return;
  if (!marketIndex || !candidates || candidates.length === 0) {
    panel.style.display = "none";
    return;
  }
  panel.style.display = "block";
  
  const regime = marketIndex.regime || "區間整理";
  const riskLevel = marketIndex.risk_level;
  let stockExposure = 50;
  if (regime.includes("強勢多頭")) stockExposure = 90;
  else if (regime.includes("弱勢空頭")) stockExposure = 20;
  else if (regime.includes("高波動震盪")) stockExposure = 40;
  else if (regime.includes("區間整理")) stockExposure = 60;
  
  if (riskLevel === "BLACK" || riskLevel === "RED") {
    stockExposure = 0;
  } else if (riskLevel === "YELLOW") {
    stockExposure = Math.min(25, Math.round(stockExposure / 2));
  }
  
  $("portfolioRegimeLabel").textContent = `當前狀態：${regime} (${marketIndex.risk_label || "正常"})`;
  $("stockExposureVal").textContent = `${stockExposure}%`;
  $("stockExposureBar").style.width = `${stockExposure}%`;
  $("cashExposureVal").textContent = `${100 - stockExposure}%`;
  $("cashExposureBar").style.width = `${100 - stockExposure}%`;
  $("regimeStanceText").textContent = `分析官觀點：${marketIndex.risk_stance || marketIndex.regime_note || "大盤整理中，建議均衡配置。"}`;
  
  // Top 5 allocation
  const topCands = candidates.slice(0, 5);
  const scores = topCands.map(c => {
    const std = standardizedScore(c);
    return Math.max(0.1, std !== null ? std : (c.score || 1));
  });
  const totalScore = scores.reduce((a, b) => a + b, 0) || 1;
  
  const grid = $("stockAllocationsGrid");
  grid.innerHTML = topCands.map((c, i) => {
    const score = scores[i];
    const weightOfStockPortion = score / totalScore;
    const finalWeight = weightOfStockPortion * stockExposure;
    
    return `
      <div style="font-size: 13px;">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 2px;">
          <span><strong>${c.symbol} ${c.name || ""}</strong> <span style="font-size: 11px; color: var(--muted);">(${c.sector || "一般類股"})</span></span>
          <span style="font-family: monospace;">權重：<strong style="color: var(--blue); font-size: 13px;">${finalWeight.toFixed(1)}%</strong> (相對佔比 ${(weightOfStockPortion*100).toFixed(0)}%)</span>
        </div>
        <div style="height: 6px; background: #e2e8f0; border-radius: 3px; overflow: hidden;">
          <div style="height: 100%; background: var(--blue); width: ${(weightOfStockPortion * 100).toFixed(0)}%;"></div>
        </div>
      </div>
    `;
  }).join("");
}

// --- 2. Historical Simulation Snapshots ---
// [DEPRECATED 2026-07-01] saveSnapshot — snapshot panel removed.
//   Kept as trimmed stub because still called from runTraining() / nextDayPlan().
//   Writes to localStorage for potential future restore, but does not render or sync.
function saveSnapshot(actionType) {
  try {
    const dateVal = $("endDate")?.value || "unknown";
    const snapshot = {
      timestamp: new Date().toLocaleString(),
      targetDate: dateVal,
      actionType: actionType,
      _deprecated: true
    };
    let list = [];
    const saved = browserStore.getItem("quant_snapshots");
    if (saved) list = JSON.parse(saved);
    list.unshift(snapshot);
    browserStore.setItem("quant_snapshots", JSON.stringify(list));
    // renderSnapshots() and fetch(/api/save-snapshots) removed — see DEPRECATED note above.
  } catch (err) {
    console.error("Failed to save snapshot:", err);
  }
}

// [DEPRECATED 2026-07-01] renderSnapshots — snapshot panel removed from DOM.
//   No-op: the #snapshotRows element no longer exists in lab.html.
//   If the panel is ever restored, uncomment the original body (see git prior to 5f6f97e).
//   Reason for removal: Render ephemeral FS + in-sample overfit (AUC 0.466).
function renderSnapshots() {
  // intentionally no-op
}

window.deleteSnapshot = function(idx) {
  const saved = browserStore.getItem("quant_snapshots");
  if (saved) {
    const list = JSON.parse(saved);
    list.splice(idx, 1);
    browserStore.setItem("quant_snapshots", JSON.stringify(list));
    renderSnapshots();
    fetch("/api/save-snapshots", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ snapshots: list })
    }).catch(err => console.error("Failed to sync delete event to server:", err));
  }
};

// --- 3. Bind Sliders and History Buttons ---
if ($("feeRate")) {
  $("feeRate").addEventListener("input", (e) => {
    const valEl = $("feeRateVal");
    if (valEl) valEl.textContent = (e.target.value * 100).toFixed(4) + "%";
  });
}
if ($("taxRate")) {
  $("taxRate").addEventListener("input", (e) => {
    const valEl = $("taxRateVal");
    if (valEl) valEl.textContent = (e.target.value * 100).toFixed(2) + "%";
  });
}
if ($("slippageRate")) {
  $("slippageRate").addEventListener("input", (e) => {
    const valEl = $("slippageRateVal");
    if (valEl) valEl.textContent = (e.target.value * 100).toFixed(2) + "%";
  });
}

// [DEPRECATED 2026-07-01] All snapshot/replay/optimize click handlers removed.
//   Snapshot panel removed from lab.html. DOM bindings below became dead code.
//   Panel reason: Render ephemeral FS + in-sample overfit (AUC 0.466).
//   Model evaluation replaced by walk-forward + ledger scoreboard.
//   If you restore the panel, re-add from git history (commit prior to 5f6f97e).

// [DEPRECATED 2026-07-01] renderReplayResults — see renderSnapshots deprecation note.
//   No-op: the #replayResultsPanel element no longer exists in lab.html.
function renderReplayResults(data) {
  // intentionally no-op
  if (true) return;
  const panel = $("replayResultsPanel");
  if (!panel) return;
  
  const sum = data.summary;
  const opt = data.optimization;
  const regimes = data.regime_breakdown;
  const details = data.details;
  
  const fmtPctSign = (val) => (val >= 0 ? "+" : "") + (val * 100).toFixed(2) + "%";
  
  let html = `
    <h3 style="margin-top: 0; color: #1e293b; display: flex; align-items: center; justify-content: space-between; border-bottom: 2px solid #f1f5f9; padding-bottom: 10px; font-size: 15px;">
      <span style="display: flex; align-items: center; gap: 6px;">🎯 歷史快照一鍵覆盤與優化報告</span>
      <div style="display: flex; gap: 8px;">
        ${data.report_markdown ? `<button id="downloadReportBtn" style="height: 24px; padding: 0 8px; font-size: 11px; background: var(--blue); border: none; color: white; border-radius: 4px; cursor: pointer;">📥 下載 Markdown 報告</button>` : ''}
        <button class="js-replay-close" type="button" style="height: 24px; padding: 0 8px; font-size: 11px; background: #e2e8f0; border: none; color: #475569; border-radius: 4px; cursor: pointer;">關閉報告</button>
      </div>
    </h3>
    
    <!-- 1. Scorecard Grid -->
    <div style="display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 20px;">
      <div style="background: #f8fafc; padding: 12px; border: 1px solid #e2e8f0; border-radius: 6px; text-align: center;">
        <div style="font-size: 11px; color: #64748b; font-weight: 500;">評估推薦總股次</div>
        <div style="font-size: 20px; font-weight: bold; color: #1e293b; margin-top: 4px;">${sum.total_picks} 次</div>
      </div>
      <div style="background: #f8fafc; padding: 12px; border: 1px solid #e2e8f0; border-radius: 6px; text-align: center;">
        <div style="font-size: 11px; color: #64748b; font-weight: 500;">樣本外 5D 勝率</div>
        <div style="font-size: 20px; font-weight: bold; margin-top: 4px;" class="${sum.win_rate >= 50 ? 'pos' : 'neg'}">${sum.win_rate.toFixed(1)}%</div>
      </div>
      <div style="background: #f8fafc; padding: 12px; border: 1px solid #e2e8f0; border-radius: 6px; text-align: center;">
        <div style="font-size: 11px; color: #64748b; font-weight: 500;">平均 5D 報酬率</div>
        <div style="font-size: 20px; font-weight: bold; margin-top: 4px;" class="${sum.avg_return >= 0 ? 'pos' : 'neg'}">${fmtPctSign(sum.avg_return)}</div>
      </div>
      <div style="background: #f8fafc; padding: 12px; border: 1px solid #e2e8f0; border-radius: 6px; text-align: center;">
        <div style="font-size: 11px; color: #64748b; font-weight: 500;">平均潛在最大漲幅</div>
        <div style="font-size: 20px; font-weight: bold; margin-top: 4px;" class="pos">+${(sum.avg_max_profit * 100).toFixed(2)}%</div>
      </div>
      <div style="background: #f8fafc; padding: 12px; border: 1px solid #e2e8f0; border-radius: 6px; text-align: center;">
        <div style="font-size: 11px; color: #64748b; font-weight: 500;">平均最大潛在回撤</div>
        <div style="font-size: 20px; font-weight: bold; margin-top: 4px;" class="neg">${(sum.avg_mdd * 100).toFixed(2)}%</div>
      </div>
    </div>
    
    ${data.saved_report_path ? `
    <div style="margin-bottom: 20px; padding: 10px 12px; background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 6px; font-size: 12px; color: #166534; display: flex; align-items: center; justify-content: space-between; gap: 10px;">
      <span>💾 覆盤與參數優化報告已自動同步保存至雲端與本地專屬目錄！</span>
      <span style="font-family: monospace; font-size: 11px; color: #475569; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 420px;" title="${data.saved_report_path}">報告檔案: ${data.saved_report_path.split(/[\\/]/).pop()}</span>
    </div>
    ` : ''}
    
    <!-- 2. Regime Breakdown & Diagnostics -->
    <h4 style="margin: 0 0 10px 0; color: #334155; font-size: 13px;">🚦 大盤狀態 (Regime) 表現分析與門檻診斷</h4>
    <div style="display: grid; grid-template-columns: 1fr; gap: 8px; margin-bottom: 20px;">
  `;
  
  if (regimes.length === 0) {
    html += `<div style="padding: 10px; background: #f8fafc; border-radius: 6px; color: #64748b; font-size: 12px; text-align: center;">無大盤狀態分類數據。</div>`;
  } else {
    regimes.forEach(r => {
      let bg = "#f8fafc", border = "#e2e8f0", color = "#475569";
      if (r.level === "warning") {
        bg = "#fffbeb"; border = "#fef3c7"; color = "var(--amber)";
      } else if (r.level === "success") {
        bg = "#f0fdf4"; border = "#bbf7d0"; color = "var(--red)";
      } else if (r.level === "info") {
        bg = "#eff6ff"; border = "#bfdbfe"; color = "var(--blue)";
      }
      
      html += `
        <div style="background: ${bg}; border: 1px solid ${border}; border-radius: 6px; padding: 10px 12px; display: flex; align-items: flex-start; gap: 12px; font-size: 12px;">
          <div style="font-weight: bold; min-width: 90px; color: ${color}; font-size: 13px;">${r.regime}</div>
          <div style="flex: 1; line-height: 1.5;">
            <div style="margin-bottom: 4px; color: #1e293b;">
              樣本數：<strong>${r.count}</strong> | 
              勝率：<strong class="${r.win_rate >= 50 ? 'pos' : 'neg'}">${r.win_rate.toFixed(1)}%</strong> | 
              平均報酬：<strong class="${r.avg_return >= 0 ? 'pos' : 'neg'}">${fmtPctSign(r.avg_return)}</strong> | 
              平均回撤：<strong class="neg">${(r.avg_mdd * 100).toFixed(2)}%</strong>
            </div>
            <div style="color: #475569; font-weight: 500;">💡 診斷：${r.diagnostic}</div>
          </div>
        </div>
      `;
    });
  }
  
  html += `
    </div>
    
    <!-- 3. Weights Tuning Optimizer -->
    <div style="display: grid; grid-template-columns: 1.2fr 1fr; gap: 20px; margin-bottom: 20px; border-top: 1px solid #e2e8f0; padding-top: 20px;">
      <div>
        <h4 style="margin: 0 0 10px 0; color: #334155; font-size: 13px;">🎛️ AI 預測模型因子權重校準提案</h4>
        <p style="margin: 0 0 12px 0; font-size: 12px; color: #64748b; line-height: 1.4;">
          分析推薦股在基準日的指標因子與後續 5 日漲跌。優化器將進行在線梯度下降優化，藉此降低選股偽陽性機率（優化特定股池的勝率，而非全局隨機樣本）。
        </p>
  `;
  
  if (!opt.available) {
    html += `
        <div style="padding: 15px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; text-align: center; color: #64748b; font-size: 12px;">
          樣本數不足（需有歷史推薦個股），無法進行因子權重擬合優化。
        </div>
      </div>
    `;
  } else {
    const cw = opt.current_weights;
    const ow = opt.optimized_weights;
    
    html += `
        <table style="width: 100%; font-size: 12px; border-collapse: collapse; text-align: left;">
          <thead>
            <tr style="border-bottom: 1px solid #e2e8f0; color: #64748b;">
              <th style="padding: 6px 0;">因子名稱</th>
              <th>當前配置</th>
              <th>覆盤校準值</th>
              <th>變化趨勢</th>
            </tr>
          </thead>
          <tbody>
            <tr style="border-bottom: 1px dotted #e2e8f0;">
              <td style="padding: 6px 0; font-weight: 500;">偏誤 (Bias)</td>
              <td>${cw.bias.toFixed(3)}</td>
              <td style="font-weight: bold; color: #1e293b;">${ow.bias.toFixed(3)}</td>
              <td style="color: ${ow.bias > cw.bias ? 'var(--red)' : ow.bias < cw.bias ? 'var(--green)' : '#64748b'};">${ow.bias > cw.bias ? '📈 上調' : ow.bias < cw.bias ? '📉 下調' : '➖ 不變'}</td>
            </tr>
            <tr style="border-bottom: 1px dotted #e2e8f0;">
              <td style="padding: 6px 0; font-weight: 500;">超賣程度 (RSI 因子)</td>
              <td>${cw.rsi.toFixed(3)}</td>
              <td style="font-weight: bold; color: #1e293b;">${ow.rsi.toFixed(3)}</td>
              <td style="color: ${ow.rsi > cw.rsi ? 'var(--red)' : ow.rsi < cw.rsi ? 'var(--green)' : '#64748b'};">${ow.rsi > cw.rsi ? '📈 加重' : ow.rsi < cw.rsi ? '📉 減輕' : '➖ 不變'}</td>
            </tr>
            <tr style="border-bottom: 1px dotted #e2e8f0;">
              <td style="padding: 6px 0; font-weight: 500;">近5日趨勢 (Slope 因子)</td>
              <td>${cw.slope.toFixed(3)}</td>
              <td style="font-weight: bold; color: #1e293b;">${ow.slope.toFixed(3)}</td>
              <td style="color: ${ow.slope > cw.slope ? 'var(--red)' : ow.slope < cw.slope ? 'var(--green)' : '#64748b'};">${ow.slope > cw.slope ? '📈 加重' : ow.slope < cw.slope ? '📉 減輕' : '➖ 不變'}</td>
            </tr>
            <tr style="border-bottom: 1px solid #e2e8f0;">
              <td style="padding: 6px 0; font-weight: 500;">柱狀動能 (MACD 因子)</td>
              <td>${cw.macd_hist.toFixed(3)}</td>
              <td style="font-weight: bold; color: #1e293b;">${ow.macd_hist.toFixed(3)}</td>
              <td style="color: ${ow.macd_hist > cw.macd_hist ? 'var(--red)' : ow.macd_hist < cw.macd_hist ? 'var(--green)' : '#64748b'};">${ow.macd_hist > cw.macd_hist ? '📈 加重' : ow.macd_hist < cw.macd_hist ? '📉 減輕' : '➖ 不變'}</td>
            </tr>
          </tbody>
        </table>
        
        <div style="margin-top: 15px; display: flex; align-items: center; justify-content: space-between;">
          <span style="font-size: 11px; color: #64748b;">基於 <strong>${opt.sample_count}</strong> 組推薦個股樣本進行在線優化</span>
          <button id="applyOptimizedWeightsBtn" class="primary" style="height: 28px; line-height: 26px; padding: 0 12px; font-size: 12px; background-color: #10b981; border-color: #10b981; color: white;">套用優化權重</button>
        </div>
      </div>
    `;
  }
  
  html += `
      <!-- 4. Epoch Convergence logs -->
      <div>
        <h4 style="margin: 0 0 10px 0; color: #334155; font-size: 13px;">📈 收斂進度與優化成效</h4>
        <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 12px; height: 140px; overflow-y: auto; font-family: monospace; font-size: 11px; line-height: 1.5; color: #475569;">
  `;
  
  if (!opt.available || !opt.epoch_logs || opt.epoch_logs.length === 0) {
    html += `<div>無優化日誌。請增加歷史快照日誌。</div>`;
  } else {
    html += `
      <div style="font-weight: bold; color: #1e293b; margin-bottom: 4px;">梯度下降收斂紀錄 (Gradient Descent Run):</div>
    `;
    opt.epoch_logs.forEach(log => {
      html += `<div>[Epoch ${log.epoch.toString().padStart(3)}] Loss: ${log.loss.toFixed(4)} | Acc: ${log.accuracy.toFixed(1)}%</div>`;
    });
    html += `
      <div style="border-top: 1px dashed #cbd5e1; margin-top: 6px; padding-top: 6px; font-weight: bold; color: #166534;">
        校準後預測勝率提升至: ${opt.optimized_accuracy.toFixed(1)}%
      </div>
    `;
  }
  
  html += `
        </div>
      </div>
    </div>
    
    <!-- 5. Detailed Pick Replay Table -->
    <h4 style="margin: 20px 0 10px 0; color: #334155; font-size: 13px; border-top: 1px solid #e2e8f0; padding-top: 20px;">📋 歷次推薦個股樣本外持有 5 日明細表</h4>
    <div style="max-height: 250px; overflow-y: auto; border: 1px solid #e2e8f0; border-radius: 6px;">
      <table style="width: 100%; font-size: 12px; border-collapse: collapse; text-align: left;">
        <thead>
          <tr style="background: #f8fafc; border-bottom: 1px solid #e2e8f0; color: #64748b;">
            <th style="padding: 8px 10px;">決策基準日</th>
            <th>大盤狀態</th>
            <th>股票名稱</th>
            <th>進場價 (T+1 O)</th>
            <th>出場價 (T+5 C)</th>
            <th>5D 漲跌幅</th>
            <th>5D 最大回撤</th>
            <th>5D 最大潛在漲幅</th>
            <th>方向</th>
          </tr>
        </thead>
        <tbody>
  `;
  
  if (details.length === 0) {
    html += `<tr><td colspan="9" style="text-align: center; padding: 20px; color: #64748b;">尚無個股明細，請增加歷史日誌。</td></tr>`;
  } else {
    details.forEach(d => {
      const isWin = d.win > 0.5;
      html += `
        <tr style="border-bottom: 1px solid #f1f5f9;">
          <td style="padding: 8px 10px; font-weight: 500;">${d.target_date}</td>
          <td>${d.regime}</td>
          <td><strong>${d.name}</strong> <span style="color: #64748b; font-size: 10px;">(${d.symbol})</span></td>
          <td>$${d.entry_price.toFixed(1)}</td>
          <td>$${d.exit_price.toFixed(1)}</td>
          <td style="font-weight: bold;" class="${d.return_5d >= 0 ? 'pos' : 'neg'}">${fmtPctSign(d.return_5d)}</td>
          <td class="neg">${(d.max_drawdown * 100).toFixed(2)}%</td>
          <td class="pos">+${(d.max_profit * 100).toFixed(2)}%</td>
          <td><span style="padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: bold; background: ${isWin ? '#fef2f2' : '#f0fdf4'}; color: ${isWin ? 'var(--red)' : 'var(--green)'};">${isWin ? '獲利' : '虧損'}</span></td>
        </tr>
      `;
    });
  }
  
  html += `
        </tbody>
      </table>
    </div>
  `;
  
  panel.innerHTML = html;
  
  const applyBtn = $("applyOptimizedWeightsBtn");
  if (applyBtn) {
    applyBtn.addEventListener("click", async () => {
      if (!confirm("確定要將今日校準優化後的因子權重套用到實體預測模型中嗎？這將會即時影響「明日計畫」及新推薦個股的評估機率。")) {
        return;
      }
      
      try {
        const res = await fetch("/api/save-weights", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ weights: opt.optimized_weights })
        });
        
        if (!res.ok) {
          throw new Error("發送保存權重請求失敗");
        }
        
        const resData = await res.json();
        alert(resData.message);
        
        panel.style.display = "none";
        
        const optimizedWeightsBlock = $("optimizedWeights");
        const weightsDetailText = $("weightsDetail");
        if (optimizedWeightsBlock && weightsDetailText) {
          optimizedWeightsBlock.style.display = "block";
          const w = opt.optimized_weights;
          weightsDetailText.textContent = `偏誤(Bias): ${w.bias.toFixed(3)}, RSI: ${w.rsi.toFixed(3)}, 斜率(Slope): ${w.slope.toFixed(3)}, MACD柱體: ${w.macd_hist.toFixed(3)} (準確率: ${opt.optimized_accuracy.toFixed(1)}%)`;
        }
      } catch (err) {
        alert("套用優化權重失敗：" + err.message);
      }
    });
  }

  const downloadBtn = $("downloadReportBtn");
  if (downloadBtn && data.report_markdown) {
    downloadBtn.addEventListener("click", () => {
      const blob = new Blob([data.report_markdown], {type: "text/markdown;charset=utf-8"});
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `replay_report_${new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14)}.md`;
      a.click();
      URL.revokeObjectURL(url);
    });
  }
}


// [DEPRECATED 2026-07-01] syncSnapshotsFromServer — snapshot/replay panel removed.
//   No-op: kept as stub in case localStorage restore is ever needed.
async function syncSnapshotsFromServer() {
  // intentionally no-op
  return;
  try {
    const response = await fetch("/api/load-snapshots");
    if (response.ok) {
      const data = await response.json();
      if (data.snapshots && data.snapshots.length > 0) {
        const local = browserStore.getItem("quant_snapshots");
        let localList = [];
        if (local) {
          try {
            localList = JSON.parse(local);
          } catch(e) {}
        }
        
        const uniqueKeys = new Set(localList.map(item => item.targetDate + "_" + item.timestamp));
        let mergedCount = 0;
        data.snapshots.forEach(item => {
          const key = item.targetDate + "_" + item.timestamp;
          if (!uniqueKeys.has(key)) {
            localList.push(item);
            uniqueKeys.add(key);
            mergedCount++;
          }
        });
        
        if (mergedCount > 0) {
          localList.sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp));
          browserStore.setItem("quant_snapshots", JSON.stringify(localList));
          renderSnapshots();
          console.log(`Successfully synced ${mergedCount} snapshots from cloud archive.`);
        }
      }
    }
  } catch (err) {
    console.error("Failed to sync snapshots from server:", err);
  }
}


// --- 4. Initialization Runs ---
restorePositionInput();
if ($("positionInput")) {
  $("positionInput").addEventListener("input", persistPositionInput);
  $("positionInput").addEventListener("change", () => saveCloudPositions(positions()));
}
// [DEPRECATED 2026-07-01] renderSnapshots() removed — snapshot/replay panel deleted.
//     Reason: Render ephemeral FS + in-sample overfit (AUC 0.466).
//     Model evaluation replaced by walk-forward + ledger scoreboard.
// syncSnapshotsFromServer() removed for the same reason.


// --- 5. AI Analysis Modal Interactions ---
async function askAiAnalysis(symbol) {
  const modal = $("aiAnalysisModal");
  const title = $("aiModalTitle");
  const body = $("aiModalBody");
  
  if (!modal || !title || !body) return;
  
  title.textContent = `AI 智能分析助理 - 載入中 (${symbol})`;
  body.innerHTML = `
    <div style="display:flex; flex-direction:column; align-items:center; justify-content:center; padding: 40px 0;">
      <div style="border: 4px solid #f3f3f3; border-top: 4px solid var(--blue); border-radius: 50%; width: 30px; height: 30px; animation: spin 1s linear infinite; margin-bottom: 12px;"></div>
      <div style="color: var(--muted); font-size:13px;">正在收集數據與即時新聞，並呼叫 AI 進行中期投資診斷...</div>
    </div>
    <style>
      @keyframes spin {
        0% { transform: rotate(0deg); }
        100% { transform: rotate(360deg); }
      }
    </style>
  `;
  modal.style.display = "flex";
  
  try {
    const end = $("endDate").value || taipeiDateString();
    const res = await fetch("/api/ai-analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: symbol, end: end })
    });
    const data = await readJson(res);
    
    if (data.error) {
      body.innerHTML = `<div style="color:#dc2626; font-weight:bold; padding:10px 0;">分析載入失敗：${data.error}</div>`;
      title.textContent = `AI 智能分析助理 - 錯誤 (${symbol})`;
    } else {
      title.textContent = `AI 智能分析助理 - ${data.symbol} ${data.name || ''}`;
      body.innerHTML = parseMarkdown(data.analysis);
    }
  } catch (err) {
    console.error("AI Analysis failed:", err);
    body.innerHTML = `<div style="color:#dc2626; font-weight:bold; padding:10px 0;">請求發生錯誤：${err.message}</div>`;
    title.textContent = `AI 智能分析助理 - 失敗 (${symbol})`;
  }
}

function closeAiModal() {
  const modal = $("aiAnalysisModal");
  if (modal) {
    modal.style.display = "none";
  }
}

function parseMarkdown(text) {
  let html = text;
  // Titles
  html = html.replace(/^### (.*$)/gim, '<h4 style="margin: 12px 0 6px 0; color: #0f172a; border-bottom: 1px solid #e2e8f0; padding-bottom: 4px; font-weight: bold; font-size: 14px;">$1</h4>');
  html = html.replace(/^## (.*$)/gim, '<h3 style="margin: 16px 0 8px 0; color: #0f172a; font-weight: bold; font-size: 15px;">$1</h3>');
  html = html.replace(/^# (.*$)/gim, '<h2 style="margin: 20px 0 10px 0; color: #0f172a; font-weight: bold; font-size: 16px;">$1</h2>');
  // Bold
  html = html.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
  // Checkboxes
  html = html.replace(/- \[\s\]\s(.*)/g, '<div style="display:flex; align-items:start; margin: 6px 0;"><input type="checkbox" disabled style="margin-top:3px; margin-right:8px; width:14px; height:14px;"><span>$1</span></div>');
  html = html.replace(/- \[x\]\s(.*)/g, '<div style="display:flex; align-items:start; margin: 6px 0;"><input type="checkbox" checked disabled style="margin-top:3px; margin-right:8px; width:14px; height:14px;"><span>$1</span></div>');
  // List items (normal bullets)
  html = html.replace(/^- (?!\[\s\]|\[x\])(.*)/gim, '<li style="margin-left: 15px; margin-bottom: 4px;">$1</li>');
  // Paragraphs / Newlines
  html = html.split('\n').map(line => {
    let t = line.trim();
    if (t.startsWith('<h') || t.startsWith('<div') || t.startsWith('<li') || t.startsWith('</') || t === '') {
      return line;
    }
    return `<p style="margin: 6px 0; color: #334155;">${line}</p>`;
  }).join('\n');
  return html;
}

let ledgerSignals = [];
let dailyValueState = null;
let dailyLiveQuotes = {};
let dailyLiveMarketSession = false;
let dailyLiveTimer = null;

// ---- 資料新鮮度（footerDataTimestamp / dataFreshness）----
// 這兩個欄位原本是死的：HTML 有 id 與初始值「—」「載入中…」，但 app.js 從未寫入，
// 所以永遠顯示佔位符。使用者（與外部檢視者）因此無從判斷看到的是哪一天的價格，
// 曾被誤判成「網站資料從未更新」。改為實際回填，並標示落後幾個交易日。
function tradingDaysBetween(fromISO, toDate) {
  if (!fromISO) return null;
  const from = new Date(fromISO + "T00:00:00+08:00");
  if (isNaN(from)) return null;
  let days = 0;
  const cur = new Date(from);
  while (cur < toDate) {
    cur.setDate(cur.getDate() + 1);
    if (cur > toDate) break;               // 不把尚未到來的日子算成落後
    const wd = cur.getDay();               // 只計工作日；未扣國定假日，故為保守上限
    if (wd !== 0 && wd !== 6) days++;
  }
  return days;
}

async function loadDataFreshness() {
  const footer = $("footerDataTimestamp");
  const badge = $("dataFreshness");
  if (!footer && !badge) return;
  try {
    const data = await fetchValueCurrent();
    const asOf = data.as_of || "";
    const generated = data.generated_at ? new Date(data.generated_at) : null;
    const gen = generated && !isNaN(generated)
      ? new Intl.DateTimeFormat("zh-TW", {timeZone: "Asia/Taipei", year: "numeric", month: "2-digit",
          day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false}).format(generated)
      : "";
    const official = data.market_expected_as_of || "";
    const lag = official && asOf ? (official === asOf ? 0 : tradingDaysBetween(asOf, new Date(official + "T23:59:59+08:00")))
      : tradingDaysBetween(asOf, new Date());
    let label, color, bg, border;
    if (lag === null)      { label = "資料日期不明"; color = "#92400e"; bg = "#fffbeb"; border = "#fde68a"; }
    else if (lag <= 1)     { label = `🟢 最新（${asOf} 收盤）`; color = "#137333"; bg = "#e6f4ea"; border = "#ceead6"; }
    else if (lag === 2)    { label = `🟡 落後 1 個交易日（${asOf} 收盤）`; color = "#92400e"; bg = "#fffbeb"; border = "#fde68a"; }
    else                   { label = `🔴 落後 ${lag - 1} 個交易日（${asOf} 收盤）`; color = "#c5221f"; bg = "#fce8e6"; border = "#fad2cf"; }
    if (badge) {
      badge.textContent = label;
      badge.style.color = color; badge.style.background = bg; badge.style.border = `1px solid ${border}`;
      badge.title = `估值與決策以 ${asOf} 正式收盤計算；交易時段另於標的卡顯示盤中參考價。`;
    }
    if (footer) {
      footer.textContent = `${asOf} 收盤${gen ? `（${gen} 台北產生）` : ""}`;
    }
  } catch (err) {
    if (badge) badge.textContent = "資料狀態讀取失敗";
    if (footer) footer.textContent = "讀取失敗";
    console.warn("data freshness unavailable:", err);
  }
}


// 逐項資料來源時間戳。單一「最後更新」看不出價格與財報的新舊差距——
// 價格可能是昨天收盤，但財報仍是上一季、月營收落後兩個月。這裡逐項揭露，
// 使用者才知道一個判定是建立在多新的資訊上。
function provenanceLine(item) {
  const p = item && item.data_provenance;
  if (!p || (!p.price_date && !p.financials_period && !p.revenue_month)) return "";
  const parts = [];
  if (p.price_date) parts.push(`價格 ${p.price_date} 收盤`);
  if (p.financials_period) parts.push(`財報 ${p.financials_period}`);
  if (p.revenue_month) parts.push(`月營收 ${p.revenue_month}`);
  if (p.price_source) parts[0] += `（${p.price_source}）`;
  // 估值位階＝基準日的本益比／淨值比依收盤價等比換算；基準日較舊時要讓人看得到。
  if (item.valuation_as_of && item.valuation_as_of !== p.price_date) {
    parts.push(`估值基準 ${item.valuation_as_of}（依收盤價換算）`);
  }
  return `<p style="font-size:11px;color:#64748b;margin:4px 0 0;border-top:1px dashed var(--line);padding-top:4px;">
    📅 ${parts.map(escapeHtml).join("｜")}</p>`;
}

// ---- 每日任務（造訪觸發，每個交易日各限一次）----
// 盤中快訊在本行程產生（很輕）；盤後母池重評交由 GitHub Actions，因此觸發後
// 不會立刻看到新資料——工作流要跑數分鐘，畫面以狀態列說明，不假裝已完成。
// 盤前簡報：隔夜海外市場與新聞旗標。定位是執行脈絡，不是新的買賣訊號，
// 因此區塊標題與註腳都明示「不改變選股名單與買賣判定」。
const REGIME_STYLE = {
  risk_off: ["#b91c1c", "隔夜偏弱"],
  risk_on: ["#c2410c", "隔夜偏強"],
  neutral: ["#3730a3", "隔夜平穩"],
};

function etfMaText(ma, deviation, band) {
  if (ma == null || deviation == null) return escapeHtml(band || "年線資料不足");
  return `年線 ${Number(ma).toFixed(2)}，乖離 ${Number(deviation) > 0 ? "+" : ""}${Number(deviation).toFixed(1)}%（${escapeHtml(band || "")}）`;
}

function renderActiveEtfDigest(digest) {
  const items = asArray(digest?.items).filter(item => item.comparison_status === "comparable");
  if (!items.length) return "";
  const fmt = row => `${escapeHtml(row.name || row.code)} ${Number(row.weight_change_pp) > 0 ? "+" : ""}${Number(row.weight_change_pp).toFixed(2)}`;
  const lines = items.map(item => `<div style="padding:4px 0;border-top:1px dashed #c7d2fe;">
      <b>${escapeHtml(item.code)} ${escapeHtml(item.name || "")}</b>
      <span style="color:var(--muted);">｜${escapeHtml(item.previous_as_of || "—")} → ${escapeHtml(item.as_of || "—")}${item.status === "baseline_official" ? "｜官方快照備援" : item.status === "stored_official" ? "｜每日批次存檔" : ""}${item.freshness === "stale" ? "｜資料偏舊" : ""}</span>
      ${!asArray(item.increases).length && !asArray(item.decreases).length && !asArray(item.new).length && !asArray(item.dropped).length ? `<div style="color:var(--muted);">無明顯配置變化</div>` : ""}
      ${asArray(item.increases).length ? `<div style="color:#137333;">權重增：${asArray(item.increases).map(fmt).join("、")}</div>` : ""}
      ${asArray(item.decreases).length ? `<div style="color:#c5221f;">權重減：${asArray(item.decreases).map(fmt).join("、")}</div>` : ""}
      ${asArray(item.new).length ? `<div>新進揭露：${escapeHtml(asArray(item.new).join("、"))}</div>` : ""}
      ${asArray(item.dropped).length ? `<div>不再揭露：${escapeHtml(asArray(item.dropped).join("、"))}</div>` : ""}
    </div>`).join("");
  return `<details style="margin-top:8px;"><summary style="cursor:pointer;font-size:12.5px;font-weight:600;">主動 ETF 最新持股權重異動（${items.length} 檔，單位：百分點）</summary>
    <div style="font-size:12px;margin-top:4px;">${lines}
      <p style="color:var(--muted);margin:6px 0 0;">${escapeHtml(digest.note || "")} 完整持股見 <a href="/etf.html">ETF 研究室</a>。</p></div></details>`;
}

async function loadPremarketBrief() {
  const section = $("premarketSection"), panel = $("premarketPanel");
  if (!section || !panel) return;
  let d;
  try {
    const res = await fetch("/api/premarket-brief");
    if (!res.ok) { section.style.display = "none"; return; }
    d = await res.json();
  } catch (err) { section.style.display = "none"; return; }
  if (!d || !d.regime) { section.style.display = "none"; return; }

  section.style.display = "";
  const [color, label] = REGIME_STYLE[d.regime.level] || REGIME_STYLE.neutral;
  const title = $("premarketTitle");
  if (title) title.textContent = d.kind === "preview"
    ? `${d.target_session || ""} 盤前預覽（${d.date || ""} 非交易日產生，開盤前會再更新）`
    : `${d.date || ""} 盤前簡報`;

  const markets = Object.values(d.markets || {}).map(m => {
    const pct = Number(m.change_pct || 0);
    const c = pct >= 0 ? "#137333" : "#c5221f";
    return `<span style="display:inline-block;margin:0 10px 4px 0;">${escapeHtml(m.name)}
      <b style="color:${c};">${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%</b></span>`;
  }).join("");

  // 簡報名單凍結在產生當時的盤後狀態；之後盤後重評若已改判，逐檔標出今日判定，
  // 避免同一頁同時出現「可分批研究」與「排除」兩種說法。
  let current = null;
  try { current = await fetchValueCurrent(); } catch (err) { current = null; }
  const superseded = Boolean(current && current.as_of && d.state_as_of && current.as_of > d.state_as_of);
  const todayDecision = new Map(asArray(current && current.evaluations).map(item => [item.symbol, item.decision]));
  const rows = asArray(d.watchlist).map(w => {
    const b = (w.entry_evidence || {}).day_balance || {};
    const [bl] = BALANCE_LABEL[b.state] || ["—"];
    const flags = asArray(w.material_news);
    const now = superseded ? todayDecision.get(w.symbol) : null;
    const changed = Boolean(now && now !== w.decision);
    return `<div style="padding:4px 0;border-top:1px dashed #c7d2fe;">
      <b>${escapeHtml(String(w.symbol).split(".")[0])} ${escapeHtml(w.name || "")}</b>
      <span style="color:var(--muted);${changed ? "text-decoration:line-through;" : ""}">${premarketLabels(w.bucket_label, w.decision).map(text => `｜${escapeHtml(text)}`).join("")}</span>
      ${changed ? `<span style="color:#b45309;font-weight:600;">｜${escapeHtml(current.as_of)} 盤後已改判：${escapeHtml(now)}</span>` : ""}
      ${b.state ? `<span style="color:#475569;">｜${escapeHtml(bl)}</span>` : ""}
      ${flags.length ? `<div style="color:#b91c1c;margin-top:2px;">⚑ ${flags.map(f => escapeHtml(f.title || "")).join("；")}</div>` : ""}
    </div>`;
  }).join("");

  const etfRows = asArray(d.etf_watch).map(e => `<div style="padding:4px 0;border-top:1px dashed #c7d2fe;">
      <b>${escapeHtml(String(e.symbol).split(".")[0])} ${escapeHtml(e.name || "")}</b>
      <span style="color:var(--muted);">｜${escapeHtml(e.decision || "")}</span>
      <span style="color:#475569;">｜${escapeHtml(d.state_as_of || "")} 收盤 ${e.price != null ? Number(e.price).toFixed(2) : "—"}｜${etfMaText(e.ma240, e.ma240_deviation_pct, e.ma240_band)}</span>
    </div>`).join("");
  const etfBlock = etfRows ? `<div style="font-size:12.5px;margin-top:10px;">
      <div style="font-weight:700;color:#3730a3;">ETF 子軌（定期定額，年線僅供參考）</div>${etfRows}</div>` : "";
  const activeBlock = renderActiveEtfDigest(d.active_etf);

  const news = asArray(d.market_news).map(n =>
    `<li style="margin:2px 0;">${escapeHtml(n.title || "")}</li>`).join("");

  panel.innerHTML = `
    <div style="font-size:13px;color:${color};font-weight:700;margin-bottom:4px;">
      ${escapeHtml(label)}：${escapeHtml(asArray(d.regime.reasons).join("；"))}
    </div>
    <div style="font-size:12.5px;color:#1e293b;margin-bottom:6px;">${escapeHtml(d.execution_note || "")}</div>
    <div style="font-size:12px;color:#334155;margin-bottom:6px;">${markets}</div>
    ${superseded ? `<div style="font-size:12.5px;color:#b45309;background:#fffbeb;border:1px solid #fde68a;border-radius:6px;padding:4px 8px;margin-bottom:6px;">
      名單依據 ${escapeHtml(d.state_as_of)} 盤後狀態；${escapeHtml(current.as_of)} 盤後已重評，以下方「今日優質股」為準。</div>` : ""}
    ${rows ? `<div style="font-size:12.5px;">${rows}</div>` : ""}
    ${etfBlock}
    ${activeBlock}
    ${news ? `<details style="margin-top:8px;"><summary style="cursor:pointer;font-size:12.5px;font-weight:600;">大盤新聞（${asArray(d.market_news).length}）</summary>
      <ul style="font-size:12px;color:#475569;margin:6px 0 0 18px;">${news}</ul></details>` : ""}`;

  const note = $("premarketNote");
  if (note) note.textContent = `${d.discipline || ""} ${d.disclaimer || ""}`;
}

// ---- 我的投資計畫（P2 計畫、P4 再平衡、P6 集中度）----
// 數字全部是業主自訂；這裡只把「業主自己的規則」對照目前持股與 0050 回檔，不產生新的建議數字。

function assetClass(symbol) {
  const code = String(symbol || "").split(".")[0];
  if (/^00\d+[A-Z]*B$/.test(code)) return "bond";
  return code.startsWith("00") ? "etf" : "stock";
}
function formatNT(value) {
  return value == null || !Number.isFinite(value) ? "—" : `NT$${Math.round(value).toLocaleString()}`;
}

function planFromForm() {
  const num = id => { const v = $(id)?.value; return v === "" || v == null ? null : Number(v); };
  const steps = String($("planReserveSteps")?.value || "").split(/[,，\s]+/).filter(Boolean).map(Number);
  return {
    horizon_years: num("planHorizon"), target_equity_pct: num("planTargetEquity"), cash_amount: num("planCash"),
    rebalance_band_pct: num("planBand"), max_single_stock_pct: num("planMaxStock"),
    reserve: {total: num("planReserveTotal"), tranches: num("planReserveTranches") || 1,
      mode: $("planReserveMode")?.value || "monthly", drawdown_steps_pct: steps,
      start_month: $("planReserveStart")?.value || null, executed: num("planReserveExecuted") || 0},
    notes: $("planNotes")?.value || "",
  };
}
function fillPlanForm(plan) {
  const set = (id, value) => { if ($(id)) $(id).value = value == null ? "" : value; };
  const r = (plan && plan.reserve) || {};
  set("planHorizon", plan?.horizon_years); set("planTargetEquity", plan?.target_equity_pct);
  set("planCash", plan?.cash_amount); set("planBand", plan?.rebalance_band_pct);
  set("planMaxStock", plan?.max_single_stock_pct); set("planReserveTotal", r.total);
  set("planReserveTranches", r.tranches || 1); set("planReserveMode", r.mode || "monthly");
  set("planReserveStart", r.start_month); set("planReserveSteps", asArray(r.drawdown_steps_pct).join(","));
  set("planReserveExecuted", r.executed || 0); set("planNotes", plan?.notes || "");
}
// 前端先擋明顯錯誤，伺服器 normalize_plan 仍是最終驗證。
function validatePlan(plan) {
  const r = plan.reserve;
  if (plan.target_equity_pct != null && !(plan.target_equity_pct >= 0 && plan.target_equity_pct <= 100)) return "股票類目標比例須介於 0–100";
  if (r.mode === "drawdown" && r.drawdown_steps_pct.length !== r.tranches) return "依跌幅分批時，門檻數量要等於份數";
  if (r.executed > r.tranches) return "已執行份數不可大於總份數";
  if (r.drawdown_steps_pct.some(x => !(x >= 1 && x <= 90))) return "跌幅門檻須介於 1–90";
  return "";
}

async function loadInvestmentPlan() {
  const token = positionSyncToken();
  let plan = null;
  if (token) {
    try {
      const doc = await readJson(await fetch("/api/plan", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"}));
      plan = doc.plan; investmentPlanVersion = doc.version || 0;
    } catch (err) { console.warn("plan load failed:", err); }
  }
  if (!plan) {
    try { plan = JSON.parse(browserStore.getItem(PLAN_STORAGE_KEY) || "null"); } catch (err) { plan = null; }
  }
  investmentPlan = plan;
  fillPlanForm(plan);
  renderPlanAnalysis();
  renderLookthrough();
}

async function saveInvestmentPlan(plan) {
  const note = $("planSaveNote");
  const problem = validatePlan(plan);
  if (problem) { if (note) note.textContent = problem; return false; }
  const token = positionSyncToken();
  if (token) {
    try {
      const doc = await readJson(await fetch("/api/plan", {method: "POST",
        headers: {"Content-Type": "application/json", Authorization: `Bearer ${token}`},
        body: JSON.stringify({plan, version: investmentPlanVersion})}));
      investmentPlan = doc.plan; investmentPlanVersion = doc.version;
      if (note) note.textContent = `已存入私有資料庫（第 ${doc.version} 版）`;
    } catch (err) {
      if (note) note.textContent = `雲端儲存失敗：${err.message}（若顯示版本衝突，請重新整理後再改）`;
      return false;
    }
  } else {
    investmentPlan = plan;
    if (note) note.textContent = "已存在此瀏覽器（未配對，不會同步到其他裝置）";
  }
  browserStore.setItem(PLAN_STORAGE_KEY, JSON.stringify(investmentPlan));
  fillPlanForm(investmentPlan);
  renderPlanAnalysis();
  renderLookthrough();
  return true;
}

function reserveStatus(plan) {
  const r = plan && plan.reserve;
  if (!r || !(r.total > 0) || !(r.tranches > 0)) return null;
  const each = r.total / r.tranches;
  const executed = Number(r.executed || 0);
  if (executed >= r.tranches) return {text: `預備加碼 ${r.tranches} 份已全部執行完畢。`, due: false};
  if (r.mode === "drawdown") {
    if (!lastMarketStress?.available) return {text: "預備加碼依 0050 跌幅分批：目前取不到 0050 回檔資料，暫不判斷。", due: false};
    const dd = Math.abs(Math.min(0, Number(lastMarketStress.current_drawdown))) * 100;
    const steps = asArray(r.drawdown_steps_pct).map(Number);
    const hit = steps.filter(step => dd >= step).length;
    const next = steps[executed];
    if (hit > executed) {
      return {due: true, text: `0050 離高點 ${dd.toFixed(1)}%，已達你設定的第 ${executed + 1} 個門檻（−${next}%）：依你的計畫，可執行第 ${executed + 1} 份 ${formatNT(each)}。`};
    }
    return {due: false, text: `0050 離高點 ${dd.toFixed(1)}%；你的下一個門檻是 −${next}%（第 ${executed + 1} 份 ${formatNT(each)}）。`};
  }
  if (!r.start_month) return {text: `預備加碼每月一份（每份 ${formatNT(each)}）：尚未設定起始月份。`, due: false};
  const now = new Date();
  const [y, m] = r.start_month.split("-").map(Number);
  const elapsed = (now.getFullYear() - y) * 12 + (now.getMonth() + 1 - m) + 1;
  const due = Math.max(0, Math.min(r.tranches, elapsed));
  if (due > executed) return {due: true, text: `依你的計畫，到本月應已執行 ${due} 份、目前記錄 ${executed} 份：可執行第 ${executed + 1} 份 ${formatNT(each)}。`};
  return {due: false, text: elapsed < 1 ? `預備加碼從 ${r.start_month} 開始，每份 ${formatNT(each)}。` : `本月份已執行；共 ${r.tranches} 份，已執行 ${executed} 份。`};
}

function planAllocation(plan) {
  const priced = lastHoldingValues.filter(h => h.price != null && h.shares > 0);
  const missing = lastHoldingValues.filter(h => h.price == null).map(h => h.symbol);
  const sum = cls => priced.filter(h => assetClass(h.symbol) === cls).reduce((a, h) => a + h.price * h.shares, 0);
  const etf = sum("etf"), stock = sum("stock"), bond = sum("bond");
  const cash = Number(plan?.cash_amount || 0);
  const total = etf + stock + bond + cash;
  return {etf, stock, bond, cash, total, equity: etf + stock, priced, missing};
}

// 預備加碼與再平衡同時觸發但方向相反時，明講衝突，由業主自己決定先遵守哪一條。
function planConflictNote(plan, a, reserve) {
  if (!reserve?.due || !a.priced.length || !(a.total > 0) || plan.target_equity_pct == null || plan.rebalance_band_pct == null) return "";
  const actual = a.equity / a.total * 100;
  return actual > plan.target_equity_pct + plan.rebalance_band_pct
    ? `注意：股票類 ${actual.toFixed(1)}% 已高於你的目標 ${plan.target_equity_pct}% ±${plan.rebalance_band_pct}，再加碼會讓偏離更大；兩條規則方向相反，請自行決定先遵守哪一條。` : "";
}

function renderPlanAnalysis() {
  const box = $("planAnalysis"), status = $("planStatus");
  if (!box) return;
  const plan = investmentPlan;
  if (status) status.textContent = plan ? "已設定" : "尚未設定";
  if (!plan) {
    box.innerHTML = `<p style="color:var(--muted);margin:0;">設定股票類目標比例、再平衡容忍帶與預備加碼規則後，這裡會依<b>你自己的規則</b>檢查目前持股。</p>`;
    renderStressPlanRules();
    return;
  }
  const a = planAllocation(plan);
  const lines = [];
  if (!lastHoldingValues.length) {
    lines.push(`<p style="color:var(--muted);margin:0 0 4px;">尚未輸入持股，配置與集中度暫不計算。</p>`);
  } else if (!a.priced.length) {
    lines.push(`<p style="color:var(--muted);margin:0 0 4px;">持股尚未取得收盤價，配置與集中度暫不計算。</p>`);
  } else if (a.total > 0) {
    const pct = v => `${(v / a.total * 100).toFixed(1)}%`;
    lines.push(`<p style="margin:0 0 4px;">目前配置（以最新收盤估算）：股票類 <b>${pct(a.equity)}</b>（ETF ${pct(a.etf)}、個股 ${pct(a.stock)}）｜債券類 ${pct(a.bond)}｜現金 ${pct(a.cash)}｜總計 ${formatNT(a.total)}</p>`);
    if (plan.target_equity_pct != null && plan.rebalance_band_pct != null) {
      const actual = a.equity / a.total * 100;
      const diff = actual - plan.target_equity_pct;
      const gap = Math.abs(a.equity - plan.target_equity_pct / 100 * a.total);
      lines.push(Math.abs(diff) > plan.rebalance_band_pct
        ? `<p style="margin:0 0 4px;color:#b45309;font-weight:600;">⚖️ 依你的再平衡規則：股票類 ${actual.toFixed(1)}%，${diff > 0 ? "高於" : "低於"}目標 ${plan.target_equity_pct}% 達 ${Math.abs(diff).toFixed(1)} 個百分點（容忍 ±${plan.rebalance_band_pct}）。回到目標約需${diff > 0 ? "減少" : "增加"}股票類 ${formatNT(gap)}。</p>`
        : `<p style="margin:0 0 4px;color:#137333;">⚖️ 股票類 ${actual.toFixed(1)}%，在你的目標 ${plan.target_equity_pct}% ±${plan.rebalance_band_pct} 內，不需再平衡。</p>`);
    }
    if (plan.max_single_stock_pct != null) {
      const heavy = a.priced.filter(h => assetClass(h.symbol) === "stock" && h.price * h.shares / a.total * 100 > plan.max_single_stock_pct);
      lines.push(heavy.length
        ? `<p style="margin:0 0 4px;color:#b45309;">🎯 超過你設定的單一個股上限 ${plan.max_single_stock_pct}%：${heavy.map(h => `${escapeHtml(h.symbol)} ${(h.price * h.shares / a.total * 100).toFixed(1)}%`).join("、")}</p>`
        : `<p style="margin:0 0 4px;color:#137333;">🎯 沒有個股超過你設定的上限 ${plan.max_single_stock_pct}%。</p>`);
    }
    if (a.missing.length) lines.push(`<p style="margin:0 0 4px;color:var(--muted);">未取得收盤價、未納入計算：${a.missing.map(escapeHtml).join("、")}</p>`);
  }
  const reserve = reserveStatus(plan);
  if (reserve) lines.push(`<p style="margin:0 0 4px;${reserve.due ? "color:#b45309;font-weight:600;" : ""}">💰 ${escapeHtml(reserve.text)}</p>`);
  const conflict = planConflictNote(plan, a, reserve);
  if (conflict) lines.push(`<p style="margin:0 0 4px;color:#b91c1c;">${escapeHtml(conflict)}</p>`);
  box.innerHTML = lines.join("");
  renderStressPlanRules();
}

// 大跌情境卡裡只列「你的規則今天說什麼」，不另外給建議。
function renderStressPlanRules() {
  const box = $("stressPlanRules");
  if (!box) return;
  if (!investmentPlan) {
    box.innerHTML = `<p style="margin:6px 0 0;"><b>你的計畫</b>：尚未設定。可在「我的持股」下方的「我的投資計畫」寫下目標配置與預備加碼規則，下次大跌時這裡會直接列出你的規則今天觸發了什麼。</p>`;
    return;
  }
  const reserve = reserveStatus(investmentPlan);
  const a = planAllocation(investmentPlan);
  const equity = a.priced.length && a.total > 0 && investmentPlan.target_equity_pct != null
    ? `股票類目前 ${(a.equity / a.total * 100).toFixed(1)}%（你的目標 ${investmentPlan.target_equity_pct}%${investmentPlan.rebalance_band_pct != null ? ` ±${investmentPlan.rebalance_band_pct}` : ""}）` : "";
  const conflict = planConflictNote(investmentPlan, a, reserve);
  box.innerHTML = `<p style="margin:6px 0 0;"><b>你的計畫</b>：${[equity, reserve ? escapeHtml(reserve.text) : "未設定預備加碼"].filter(Boolean).join("；")}</p>`
    + (conflict ? `<p style="margin:2px 0 0;color:#b91c1c;">${escapeHtml(conflict)}</p>` : "");
}

// ---- 持股透視（P3）：把 ETF 依投信官方成分權重拆回個股，再加上直接持有的個股 ----
// 例如同時持有 0050、006208、009816 時，三檔其實大部分是同一批股票；這裡算出加總後的實際曝險。
let lookthroughRequestVersion = 0;
function pairOverlap(a, b) {
  const wa = new Map(asArray(a.holdings).map(h => [h.code, Number(h.weight_pct) || 0]));
  return asArray(b.holdings).reduce((sum, h) => sum + Math.min(wa.get(h.code) || 0, Number(h.weight_pct) || 0), 0);
}
async function renderLookthrough() {
  const box = $("lookthroughPanel");
  if (!box) return;
  const version = ++lookthroughRequestVersion;
  const priced = lastHoldingValues.filter(h => h.price != null && h.shares > 0);
  const etfCodes = priced.filter(h => assetClass(h.symbol) === "etf").map(h => h.symbol.split(".")[0]);
  if (!etfCodes.length) { box.innerHTML = ""; return; }
  let data;
  try { data = await readJson(await fetch(`/api/etf-lookthrough?codes=${encodeURIComponent(etfCodes.join(","))}`)); }
  catch (err) { if (version === lookthroughRequestVersion) box.innerHTML = ""; return; }
  if (version !== lookthroughRequestVersion) return;
  const official = new Map(asArray(data.items).filter(i => ["official_snapshot", "stored_official"].includes(i.status)).map(i => [i.code, i]));
  const exposure = new Map();
  const add = (code, name, value, via) => {
    const row = exposure.get(code) || {code, name, direct: 0, viaEtf: 0, etfs: new Set()};
    if (via) { row.viaEtf += value; row.etfs.add(via); } else row.direct += value;
    exposure.set(code, row);
  };
  let equity = 0, opaque = [];
  for (const h of priced) {
    const value = h.price * h.shares, code = h.symbol.split(".")[0], cls = assetClass(h.symbol);
    if (cls === "bond") continue;
    equity += value;
    if (cls === "stock") { add(code, "", value, null); continue; }
    const doc = official.get(code);
    if (!doc) { opaque.push(code); continue; }
    asArray(doc.holdings).forEach(row => add(row.code, row.name, value * (Number(row.weight_pct) || 0) / 100, code));
  }
  if (!official.size || !(equity > 0)) { box.innerHTML = ""; return; }
  const total = planAllocation(investmentPlan).total;
  const cap = investmentPlan?.max_single_stock_pct;
  const top = [...exposure.values()].map(r => ({...r, value: r.direct + r.viaEtf}))
    .sort((a, b) => b.value - a.value).slice(0, 8);
  const rows = top.map(r => {
    const ofTotal = total > 0 ? r.value / total * 100 : null;
    const over = cap != null && ofTotal != null && ofTotal > cap;
    return `<tr${over ? ' style="color:#b45309;font-weight:600;"' : ""}><td>${escapeHtml(r.code)} ${escapeHtml(r.name)}</td>
      <td>${(r.value / equity * 100).toFixed(1)}%</td><td>${formatNT(r.value)}</td>
      <td>${r.direct ? `直接 ${formatNT(r.direct)}` : ""}${r.direct && r.viaEtf ? "＋" : ""}${r.viaEtf ? `經 ${[...r.etfs].join("、")}` : ""}</td></tr>`;
  }).join("");
  const held = [...official.values()];
  const pairs = [];
  for (let i = 0; i < held.length; i++) for (let j = i + 1; j < held.length; j++) {
    pairs.push(`${held[i].code} 與 ${held[j].code} 成分重疊 ${pairOverlap(held[i], held[j]).toFixed(1)}%`);
  }
  const overCap = cap != null && total > 0 ? top.filter(r => r.value / total * 100 > cap) : [];
  box.innerHTML = `<details open style="margin:10px 0;"><summary style="cursor:pointer;font-size:14px;font-weight:700;">🔍 持股透視（ETF 拆回成分股後的實際曝險）</summary>
    ${pairs.length ? `<p style="font-size:12.5px;margin:6px 0;color:#b45309;">${escapeHtml(pairs.join("；"))}。重疊越高，同時持有越不算分散。</p>` : ""}
    ${overCap.length ? `<p style="font-size:12.5px;margin:6px 0;color:#b45309;">透視後超過你設定的單一個股上限 ${cap}%：${overCap.map(r => `${escapeHtml(r.code)} ${escapeHtml(r.name)} ${(r.value / total * 100).toFixed(1)}%`).join("、")}</p>` : ""}
    <div style="overflow:auto;"><table><thead><tr><th>個股</th><th>占股票類</th><th>金額（估）</th><th>來源</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p style="font-size:11.5px;color:var(--muted);margin:4px 0 0;">以投信官方申購買回清單權重估算（${held.map(d => `${escapeHtml(d.code)} ${escapeHtml(d.as_of)}${d.status === "stored_official" ? "・每日批次存檔" : ""}`).join("、")}）；ETF 現金部位未拆。${opaque.length ? `未串接成分股、未拆分：${opaque.map(escapeHtml).join("、")}。` : ""}${cap != null ? "標色列為超過你自訂的單一個股上限（占總資產）。" : ""}</p>
  </details>`;
}

// 大跌情境卡：把「現在跌了多少」放進歷史基準率裡看，並重申系統既有規則。
// 數字全部來自 /api/market-stress（0050 含息還原收盤），前端不自行推估。
function daysToMonths(days) {
  return days == null ? "—" : `約 ${(days / 30.44).toFixed(days < 304 ? 1 : 0)} 個月`;
}
async function loadMarketStress() {
  const section = $("stressSection"), panel = $("stressPanel");
  if (!section || !panel) return;
  let d;
  try { d = await readJson(await fetch("/api/market-stress")); } catch (err) { section.style.display = "none"; return; }
  if (!d.available) { section.style.display = "none"; return; }
  lastMarketStress = d;
  renderPlanAnalysis();
  const riskOff = d.regime && d.regime.level === "risk_off";
  const deep = Number(d.current_drawdown) <= -0.10;  // 離高點 10%：回檔的常用門檻
  const triggered = riskOff || deep;
  section.style.display = "";
  section.style.border = triggered ? "2px solid #b45309" : "1px solid var(--line)";
  section.style.background = triggered ? "#fffbeb" : "";
  const title = $("stressTitle");
  if (title) title.innerHTML = `<span>🧭</span> <span>${triggered ? "大跌時先看這裡" : "市場位置參考"}</span>`;
  const dd = (Number(d.current_drawdown) * 100).toFixed(1);
  const why = [riskOff ? `隔夜偏弱（${escapeHtml(asArray(d.regime.reasons).join("；"))}）` : "",
    deep ? `0050 離高點已達 ${Math.abs(dd)}%` : ""].filter(Boolean).join("，");
  const rows = asArray(d.bands).map(b => `<tr>
      <td>跌幅達 ${(b.threshold * 100).toFixed(0)}%</td><td>${b.episodes} 次</td><td>${b.recovered} 次</td>
      <td>${daysToMonths(b.median_days_to_new_high)}</td><td>${daysToMonths(b.longest_days_to_new_high)}</td></tr>`).join("");
  const repairs = d.data_repairs || {};
  const repairNote = [asArray(repairs.splits_adjusted).length ? `${asArray(repairs.splits_adjusted).join("、")} 拆股已還原` : "",
    repairs.anomalies_dropped_before ? `${repairs.anomalies_dropped_before} 之前資料有不可能的單日跳動，未納入` : ""]
    .filter(Boolean).join("；");
  const body = `
    ${why ? `<p style="font-size:13px;color:#b45309;font-weight:700;margin:0 0 6px;">${why}</p>` : ""}
    <p style="font-size:13px;margin:0 0 6px;">0050（含息還原）目前離 ${escapeHtml(d.peak_date)} 高點 <b>${dd}%</b>
      ${d.days_since_peak ? `，已 ${d.days_since_peak} 天` : "，位於歷史高點"}（資料至 ${escapeHtml(d.as_of)} 收盤）。</p>
    <div style="overflow:auto;"><table><thead><tr><th>回檔深度</th><th>歷史發生</th><th>已收復</th>
      <th title="從前一個高點起算，到再創新高的日曆天">回到前高（中位數）</th><th>回到前高（最長）</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p style="font-size:11.5px;color:var(--muted);margin:4px 0 8px;">期間 ${escapeHtml(d.history_start)}–${escapeHtml(d.as_of)}，
      ${d.observations} 個交易日；${escapeHtml(d.method || "")}${repairNote ? `；${escapeHtml(repairNote)}` : ""}。
      過去的回檔與收復時間不代表未來一定相同。</p>
    <div style="font-size:12.5px;line-height:1.7;">
      <b>系統既有規則（不因單日下跌改變）</b>
      <ul style="margin:2px 0 0 18px;">
        <li>判定一律以收盤價重算；開盤跳空不算訊號，賣出以收盤確認。</li>
        <li>ETF 子軌是定期定額；2008–2026 回測中，依價位擇時與年線加權投入都沒有勝過每月固定投入。</li>
        <li>個股只有「可分批研究」才列為候選；下跌趨勢中標「等待止跌」，不在下跌途中加碼。</li>
      </ul>
      <div id="stressPlanRules"></div>
    </div>`;
  panel.innerHTML = triggered ? body
    : `<details><summary style="cursor:pointer;font-size:13px;">0050 離高點 ${dd}%｜展開看歷史回檔與收復時間</summary>${body}</details>`;
  if (typeof renderStressPlanRules === "function") renderStressPlanRules();
}

// 每日任務：開頁時檢查一次（伺服器端判斷盤前／盤中／盤後是否今日尚未成功），
// 不再於背景反覆輪詢；需要較新資料時由業主按「立即更新」。
let lastDailyRefresh = null;

async function runDailyJobs() {
  try {
    const data = await readJson(await fetch("/api/daily-refresh", {cache: "no-store"}));
    lastDailyRefresh = data;
    const flashJob = (data.jobs || {}).intraday_flash || {};
    const postJob = (data.jobs || {}).postclose_rescreen || {};
    const triggered = data.triggered || {};

    if (triggered.postclose_rescreen) {
      setDailyJobNote(`已觸發今日盤後母池重評（${(triggered.postclose_rescreen.workflows || []).length} 個工作流），`
        + "需數分鐘完成，完成後重新整理即可看到新名單。");
    } else if (postJob.last_error) {
      setDailyJobNote(`盤後重評觸發失敗：${postJob.last_error}`, true);
    }
    renderRefreshPanel(data);

    // 剛觸發的任務要等背景產生完成，因此隔一段時間再抓一次（僅此一次，不輪詢）。
    await loadPremarketBrief();
    await loadIntradayFlash(data.market_open === true);
    if (triggered.intraday_flash || triggered.premarket_brief || flashJob.running) {
      setTimeout(async () => {
        await loadPremarketBrief();
        await loadIntradayFlash(data.market_open === true);
        refreshRefreshPanel();
      }, 15000);
    }
  } catch (err) {
    console.warn("daily jobs check failed:", err);
    if ($("refreshClock")) $("refreshClock").textContent = "更新狀態暫時無法取得";
  }
}

async function refreshRefreshPanel() {
  try {
    const data = await readJson(await fetch("/api/daily-refresh?trigger=0", {cache: "no-store"}));
    lastDailyRefresh = data;
    renderRefreshPanel(data);
    return data;
  } catch (err) { return null; }
}

const REFRESH_ITEMS = [
  {job: "premarket", auto: "premarket_brief", title: "🌅 盤前簡報", button: "立即更新盤前"},
  {job: "intraday", auto: "intraday_flash", title: "⚡ 盤中資訊", button: "立即更新盤中"},
  {job: "postclose", auto: "postclose_rescreen", title: "🌱 盤後重評", button: "觸發盤後重評"},
  {job: "broker", auto: null, title: "💼 永豐庫存", button: "讀取最新庫存"},
];

// 手動觸發 GitHub Actions 的項目（盤後、庫存）：記住觸發時間，輪詢到跑完再重新載入。
const MANUAL_PENDING_KEY = "investment_strategy_pending_workflows";
const manualPending = restoreManualPending();
const workflowFollowers = new Map();
const manualDispatching = new Set();
let cooldownTimer = null;

function restoreManualPending() {
  try {
    const saved = JSON.parse(browserStore.getItem("investment_strategy_pending_workflows") || "{}");
    const restored = {};
    for (const job of ["broker", "postclose"]) {
      const item = saved?.[job];
      if (!item || !Number.isFinite(Date.parse(item.since)) || !Number.isFinite(Date.parse(item.requestedAt))) continue;
      restored[job] = {since: item.since, requestedAt: item.requestedAt, startedAt: Number.isFinite(item.startedAt) ? item.startedAt : Date.parse(item.requestedAt), completed: item.completed === true, text: "正在恢復本輪進度，不會重新派送…"};
    }
    return restored;
  } catch (_) { return {}; }
}

function persistManualPending() {
  const saved = {};
  for (const [job, item] of Object.entries(manualPending)) saved[job] = {since: item.since, requestedAt: item.requestedAt, startedAt: item.startedAt, completed: item.completed === true};
  if (Object.keys(saved).length) browserStore.setItem(MANUAL_PENDING_KEY, JSON.stringify(saved));
  else browserStore.removeItem(MANUAL_PENDING_KEY);
}

function resumePendingWorkflows() {
  if (document.hidden) return;
  for (const [job, item] of Object.entries(manualPending)) {
    if (positionSyncToken()) {
      if (workflowFollowers.has(job)) item.resumeAfterAuth = true;
      followWorkflow(job, item.since, item.requestedAt);
    }
    else item.text = "請重新連接後續查本輪；不會重派任務。";
  }
  if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
}

function renderRefreshPanel(data) {
  const panel = $("refreshPanel");
  if (!panel || !data) return;
  const clock = $("refreshClock");
  const t = data.taipei_time ? new Date(data.taipei_time) : null;
  if (clock) clock.textContent = `台北 ${t ? t.toLocaleString("zh-TW", {timeZone: "Asia/Taipei", hour12: false}) : "—"}`
    + `｜${data.trading_weekday ? (data.market_open ? "盤中" : data.after_close ? "盤後" : "非盤中") : "非交易日"}`;
  const owner = Boolean(positionSyncToken());
  const manual = data.manual || {};
  panel.innerHTML = REFRESH_ITEMS.map(item => {
    const auto = item.auto ? (data.jobs || {})[item.auto] || {} : null;
    const allowed = (manual.allowed || {})[item.job] || {};
    const pending = manualPending[item.job];
    const running = (manual.running || {})[item.job] || (auto && auto.running) || Boolean(pending);
    const lastManual = (manual.last || {})[item.job];
    const error = (manual.last_error || {})[item.job] || (auto && auto.last_error);
    const disabled = !owner || running || allowed.ok === false;
    const title = !owner ? "請先在「我的持股」輸入私有同步密鑰" : allowed.ok === false ? allowed.reason : "";
    return `<div style="border:1px solid var(--line);border-radius:7px;padding:8px 10px;font-size:12.5px;line-height:1.55;">
      <b>${item.title}</b>
      <div style="color:#475569;">${escapeHtml(auto ? auto.reason || "" : "盤後自動讀取一次；交易後可手動讀取")}</div>
      ${lastManual ? `<div style="color:var(--muted);">上次手動：${escapeHtml(new Date(lastManual).toLocaleTimeString("zh-TW", {timeZone: "Asia/Taipei", hour12: false}))}</div>` : ""}
      ${error ? `<div style="color:#b91c1c;">上次失敗：${escapeHtml(String(error).slice(0, 80))}</div>` : ""}
      <button type="button" data-manual-job="${item.job}" ${disabled ? "disabled" : ""} ${running ? 'aria-busy="true"' : ""} title="${escapeHtml(title)}"
        style="margin-top:5px;padding:5px 10px;font-size:12px;">${running ? "更新中…" : item.button}</button>
      ${pending ? `<div style="color:#1d4ed8;font-size:11.5px;">${escapeHtml(pending.text || "GitHub Actions 執行中…")}</div>`
        : owner && allowed.reason ? `<div data-cooldown="${allowed.ok === false ? item.job : ""}" style="color:${allowed.ok === false ? "#b45309" : "var(--muted)"};font-size:11.5px;">${allowed.ok === false ? "" : "按下："}${escapeHtml(allowed.reason)}</div>` : ""}
    </div>`;
  }).join("") + (data.digest_email?.late ? `<div role="status" style="grid-column:1/-1;font-size:12.5px;color:#991b1b;background:#fef2f2;border:1px solid #fecaca;border-radius:6px;padding:7px 9px;">
      每日摘要信最近一次寄出是 ${escapeHtml(data.digest_email.last_sent_date || "—")}，${escapeHtml(data.digest_email.expected_session || "")} 的信還沒寄出。網站資料不受影響；多半是 Gmail 應用程式密碼失效，需要更新 GitHub Secret。</div>`
    : data.digest_email?.last_sent_date ? `<div style="grid-column:1/-1;font-size:12px;color:var(--muted);">每日摘要信最近寄出：${escapeHtml(data.digest_email.last_sent_date)}</div>` : "") + (owner ? "" : `<div style="grid-column:1/-1;font-size:12px;color:#b45309;background:#fffbeb;border:1px solid #fde68a;border-radius:6px;padding:6px 9px;">
      此裝置尚未輸入私有同步密鑰，手動鍵暫時不能按。到下方「我的持股」輸入一次後，這台裝置（含手機）就會記住。</div>`);
  // 防連點的倒數：伺服器只回「N 秒後再試」，這裡在本機倒數，時間到自動重抓狀態並解除停用。
  clearInterval(cooldownTimer);
  const waits = Object.values(manual.allowed || {}).map(a => Number((String(a.reason || "").match(/請 (\d+) 秒後再試/) || [])[1] || 0));
  const longest = Math.max(0, ...waits);
  if (longest > 0) {
    const started = Date.now();
    cooldownTimer = setInterval(() => {
      const left = Math.ceil(longest - (Date.now() - started) / 1000);
      panel.querySelectorAll("[data-cooldown]").forEach(el => {
        if (el.dataset.cooldown) el.textContent = left > 0 ? `剛按過，請 ${left} 秒後再試` : "可以再按了";
      });
      if (left <= 0) { clearInterval(cooldownTimer); refreshRefreshPanel(); }
    }, 1000);
  }
  panel.querySelectorAll("[data-manual-job]").forEach(btn => btn.addEventListener("click", () => manualRefresh(btn.dataset.manualJob, btn)));
}

async function manualRefresh(job, button) {
  const token = positionSyncToken();
  if (!token) return;
  if (manualPending[job]) { followWorkflow(job, manualPending[job].since, manualPending[job].requestedAt); return; }
  if (manualDispatching.has(job)) return;
  const note = ((lastDailyRefresh?.manual?.allowed || {})[job] || {}).reason || "";
  if (job === "postclose" && !window.confirm(`盤後重評會重算母池、凍結判定改變的決策卡；每日 Email 當天未寄過才會寄出。
${note}
確定觸發？`)) return;
  if (button) { button.disabled = true; button.setAttribute("aria-busy", "true"); button.textContent = "更新中…"; }
  manualDispatching.add(job);
  const requestedAt = new Date().toISOString();
  let result = {};
  try {
    const res = await fetch("/api/daily-refresh/manual", {
      method: "POST", cache: "no-store",
      headers: {"Content-Type": "application/json", Authorization: `Bearer ${token}`},
      body: JSON.stringify({job}),
    });
    result = await res.json().catch(() => ({}));
    if (res.status === 401) { requireOwnerReconnect(token); result.reason = "連接已到期或無效，請重新連接；未派送任務"; }
  } catch (err) { result = {reason: `連線失敗：${err.message}`}; }
  finally { manualDispatching.delete(job); }
  const noteEl = $("refreshNote");
  if (noteEl) noteEl.textContent = `${REFRESH_ITEMS.find(i => i.job === job)?.title || job}：${result.reason || (result.started ? "已開始" : "未執行")}`;
  if (!result.started) { refreshRefreshPanel(); return; }
  if (result.mode === "in_process") {
    // 盤前／盤中就地產生：等背景完成後重讀內容；盤中同時刷新即時價與持股賣出時機。
    for (let i = 0; i < 10; i++) {
      await new Promise(r => setTimeout(r, 3000));
      const data = await refreshRefreshPanel();
      if (data && !((data.manual || {}).running || {})[job]) break;
    }
    if (job === "premarket") await loadPremarketBrief();
    if (job === "intraday") {
      await loadIntradayFlash(true);
      await refreshDailyLivePrices();
      renderMyHoldings();
    }
    if (noteEl) noteEl.textContent += "｜已重新載入";
  } else {
    const dispatchedAt = Number.isFinite(Date.parse(result.started_at)) ? result.started_at : Number.isFinite(Date.parse(result.dispatched_at)) ? result.dispatched_at : requestedAt;
    const since = Number.isFinite(Date.parse(result.since)) ? result.since : new Date(Date.parse(dispatchedAt) - 5000).toISOString();
    followWorkflow(job, since, dispatchedAt);
  }
}

// 盤後重評、永豐庫存在 GitHub Actions 執行：每 15 秒查一次進度（最多 25 分鐘），
// 跑完自動重新載入受影響的區塊。之前只觸發不追蹤，手機上看起來就像「按了沒反應」。
function followWorkflow(job, since, requestedAt = since) {
  if (!["broker", "postclose"].includes(job)) return Promise.resolve();
  if (!manualPending[job]) manualPending[job] = {since, requestedAt, startedAt: Date.now(), completed: false, text: "已送出，等待 GitHub Actions 開始…"};
  persistManualPending();
  if (document.hidden || !positionSyncToken()) return Promise.resolve();
  if (workflowFollowers.has(job)) return workflowFollowers.get(job);
  const following = trackWorkflow(job).catch(() => {
    if (manualPending[job]) manualPending[job].text = "暫時無法確認進度；返回此頁時續查，不會重派。";
    if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
  }).finally(() => {
    if (workflowFollowers.get(job) === following) workflowFollowers.delete(job);
    // 追蹤在換憑證時結束，而重新連接可能已在同一個事件回合完成。
    if (manualPending[job] && !document.hidden && positionSyncToken() && manualPending[job].resumeAfterAuth) {
      delete manualPending[job].resumeAfterAuth;
      queueMicrotask(resumePendingWorkflows);
    }
  });
  workflowFollowers.set(job, following);
  return following;
}

function waitWorkflowPoll() {
  return new Promise(resolve => {
    const finish = () => { clearTimeout(timer); document.removeEventListener("visibilitychange", finish); resolve(); };
    const timer = setTimeout(finish, 15000);
    document.addEventListener("visibilitychange", finish, {once: true});
  });
}

function brokerRefreshProof(inventory, ledger, since) {
  const cutoff = Date.parse(since);
  const fresh = value => Number.isFinite(cutoff) && Number.isFinite(Date.parse(value)) && Date.parse(value) >= cutoff;
  return inventory?.status === "ok" && inventory.storage?.durable === true
    && fresh(inventory.last_attempt_at) && fresh(inventory.as_of)
    && ledger?.storage?.lots?.durable === true && ledger.storage.realized?.durable === true
    && fresh(ledger.lots_as_of) && fresh(ledger.realized_as_of);
}

async function probeBrokerRefresh(since, token) {
  try {
    const replies = await Promise.all(["/api/broker-positions", "/api/broker-ledger"].map(path =>
      fetch(path, {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"})));
    if (token !== positionSyncToken()) return false;
    if (replies.some(reply => reply.status === 401)) { requireOwnerReconnect(token); return false; }
    if (replies.some(reply => !reply.ok)) return false;
    const [inventory, ledger] = await Promise.all(replies.map(reply => reply.json()));
    return token === positionSyncToken() && brokerRefreshProof(inventory, ledger, since);
  } catch (_) { return false; }
}

async function trackWorkflow(job) {
  const token = positionSyncToken();
  const title = REFRESH_ITEMS.find(i => i.job === job)?.title || job;
  const noteEl = $("refreshNote");
  const pending = manualPending[job];
  const since = pending.since;
  if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
  while (Date.now() - pending.startedAt < 25 * 60 * 1000) {
    if (document.hidden || token !== positionSyncToken()) return;
    // GitHub's status API can lag its actual job by many minutes. Verified new
    // durable account documents are the completion criterion, not that status.
    if (job === "broker" && await probeBrokerRefresh(pending.requestedAt, token)) {
      await reloadBrokerViews();
      if (token !== positionSyncToken() || manualPending[job] !== pending) return;
      if (noteEl) noteEl.textContent = `${title}：本輪新庫存已驗證；逐筆來源與已實現損益均已確認保存，已重新讀取各區塊（GitHub進度可能延遲）。`;
      delete manualPending[job]; persistManualPending(); refreshRefreshPanel(); return;
    }
    if (token !== positionSyncToken() || manualPending[job] !== pending) return;
    let run = pending.completed ? {status: "completed", conclusion: "success"} : null;
    if (!run) {
      try {
        const res = await fetch(`/api/daily-refresh/manual-status?job=${encodeURIComponent(job)}&since=${encodeURIComponent(since)}`,
          {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
        if (res.status === 401) { requireOwnerReconnect(token); return; }
        if (res.ok) run = (await res.json()).run;
      } catch (_) { /* 保留 pending，網路恢復後續查同一輪。 */ }
    }
    if (token !== positionSyncToken() || manualPending[job] !== pending) return;
    const minutes = Math.floor((Date.now() - pending.startedAt) / 60000);
    if (run?.status === "completed") {
      if (run.conclusion !== "success") {
        if (noteEl) noteEl.textContent = `${title}：GitHub Actions 結果為 ${run.conclusion || "未提供"}，未確認新資料。`;
        delete manualPending[job]; persistManualPending(); refreshRefreshPanel(); return;
      }
      pending.completed = true;
      persistManualPending();
      if (job === "broker") {
        pending.text = "流程已結束，尚未核對三份本輪新帳務文件的雲端保存；持續確認，不重派…";
      } else {
        await loadDailyValueState(true);
        await Promise.allSettled([loadDataFreshness(), loadPremarketBrief(), loadEtfScreen(), loadMarketResearch(), loadDecisionLedger(), loadRegulatory(), loadChips(), loadDividends()]);
        if (noteEl) noteEl.textContent = `${title}：流程完成，已重讀相關區塊。`;
        delete manualPending[job]; persistManualPending(); refreshRefreshPanel(); return;
      }
    } else pending.text = run ? `GitHub Actions ${run.status === "queued" ? "排隊中" : "執行中"}（已 ${minutes} 分鐘）…` : `等待 GitHub Actions 開始（已 ${minutes} 分鐘）…`;
    if (lastDailyRefresh) renderRefreshPanel(lastDailyRefresh);
    await waitWorkflowPoll();
  }
  delete manualPending[job];
  persistManualPending();
  if (noteEl) noteEl.textContent = `${title}：超過 25 分鐘仍未確認本輪新資料；未重新派送，請稍後核對庫存日期。`;
  refreshRefreshPanel();
}

function setDailyJobNote(message, isError = false) {
  const status = $("dailyValueStatus");
  if (!status) return;
  status.textContent = `${status.textContent}｜${message}`;
  if (isError) status.style.color = "#c5221f";
}

async function loadIntradayFlash(marketOpenNow = false) {
  const section = $("intradayFlashSection"), panel = $("intradayFlashPanel");
  if (!section || !panel) return;
  let data;
  try {
    const response = await fetch("/api/intraday-flash");
    if (!response.ok) { section.style.display = "none"; return; }
    data = await response.json();
  } catch (err) {
    section.style.display = "none";
    return;
  }
  const items = asArray(data.items);
  const etfItems = asArray(data.etf_items);
  // 盤中快訊是 provisional，不可讓舊產物在隔日或盤後繼續冒充「盤中即時」。
  // 當前市場狀態由 /api/daily-refresh 以台北時區與交易日曆判定；artifact 自帶的
  // market_open 只代表產生當下，不能拿來判斷現在仍在盤中。
  if ((!items.length && !etfItems.length) || !marketOpenNow || data.date !== taipeiDateString()) {
    section.style.display = "none";
    return;
  }

  section.style.display = "";
  const title = $("intradayFlashTitle");
  if (title) title.textContent = `${data.date || ""} 盤中研究快訊`;
  const badge = $("intradayFlashBadge");
  if (badge) badge.textContent = data.market_open ? "PROVISIONAL · 盤中即時" : "非盤中產生 · 最後成交價參考";
  const note = $("intradayFlashNote");
  if (note) {
    const basis = data.basis || {};
    const generated = data.generated_at_taipei ? new Date(data.generated_at_taipei) : null;
    const generatedText = generated && !Number.isNaN(generated.getTime())
      ? generated.toLocaleTimeString("zh-TW", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hour12: false })
      : "—";
    note.textContent = `以 ${basis.state_as_of || "—"} 盤後定稿的品質與估值為底，疊上盤中報價比對既有買進區`
      + `（個股 ${basis.quoted || 0}/${basis.candidates || 0}、ETF ${basis.etf_quoted || 0}/${basis.etf_candidates || 0} 檔取得報價；`
      + `本版產生於台北 ${generatedText}；盤中自動產生一次，需要較新資料請按上方「立即更新盤中」）。`
      + "盤中價未定案，不寫入 Decision Ledger，也不取代盤後正式名單。";
  }
  const method = $("intradayFlashMethod");
  if (method) method.textContent = data.method || "";

  const tone = position => position === "落在買進區內" ? "#166534"
    : position === "低於買進區（更便宜）" ? "#0f766e"
    : position === "高於買進區，不追價" ? "#b45309" : "#64748b";

  panel.innerHTML = `<div style="display:grid; grid-template-columns:repeat(auto-fill,minmax(240px,1fr)); gap:10px;">`
    + items.map(item => `
      <div style="background:#fff; border:1px solid #fcd34d; border-radius:8px; padding:12px;">
        <div style="font-size:11px; color:${tone(item.position)}; font-weight:700;">${escapeHtml(item.position || "")}</div>
        <h3 style="margin:4px 0 6px; font-size:17px;">${escapeHtml(item.symbol.split(".")[0])} ${escapeHtml(item.name || "")}${regBadge(item.symbol)}</h3>
        <div style="font-size:13px; line-height:1.65; color:#334155;">
          盤中參考 <strong>${item.live_price != null ? Number(item.live_price).toFixed(2) : "—"}</strong>
          ${item.live_price != null && item.quote_time != null ? `<span style="color:var(--muted);font-size:11.5px;">@${escapeHtml(quoteTimeLabel(item.quote_time).text)}</span>` : ""}
          ${item.close_price != null ? `（前收 ${Number(item.close_price).toFixed(2)}）` : ""}<br>
          研究買進區：<strong>${Number(item.entry_low).toFixed(2)}–${Number(item.entry_high).toFixed(2)}</strong><br>
          不追價上限：${Number(item.chase_limit).toFixed(2)}
          ${item.gap_to_chase_pct != null ? `（距 ${item.gap_to_chase_pct > 0 ? "+" : ""}${Number(item.gap_to_chase_pct).toFixed(1)}%）` : ""}<br>
          估值位階 P${item.valuation_pct != null ? Number(item.valuation_pct).toFixed(1) : "—"}
          ${item.roe_ttm != null ? `｜ROE ${Number(item.roe_ttm).toFixed(1)}%` : ""}<br>
          ${item.monthly_revenue_yoy != null ? `月營收 YoY <strong>${Number(item.monthly_revenue_yoy) >= 0 ? "+" : ""}${Number(item.monthly_revenue_yoy).toFixed(1)}%</strong><br>` : ""}
          <span style="color:var(--muted);">${escapeHtml(item.decision || "")}</span>
        </div>
        ${renderBrokerMarketContext(item.market_context, true)}
      </div>`).join("")
    + `</div>`
    + (etfItems.length ? `<h3 style="font-size:14px;color:#92400e;margin:14px 0 6px;">ETF 子軌（定期定額）</h3>
      <div style="display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); gap:10px;">`
      + etfItems.map(item => `
        <div style="background:#fff; border:1px solid #fcd34d; border-radius:8px; padding:10px 12px;">
          <div style="font-size:11px; color:#475569; font-weight:700;">${escapeHtml(item.ma240_band || "")}</div>
          <h3 style="margin:4px 0 6px; font-size:16px;">${escapeHtml(String(item.symbol).split(".")[0])} ${escapeHtml(item.name || "")}</h3>
          <div style="font-size:13px; line-height:1.65; color:#334155;">
            盤中參考 <strong>${item.live_price != null ? Number(item.live_price).toFixed(2) : "—"}</strong>
            ${item.close_price != null ? `（前收 ${Number(item.close_price).toFixed(2)}）` : ""}<br>
            ${etfMaText(item.ma240, item.ma240_deviation_pct, item.ma240_band)}<br>
            ${item.premium_pct != null ? `預估淨值 ${item.inav != null ? Number(item.inav).toFixed(2) : "—"}｜折溢價 ${Number(item.premium_pct) > 0 ? "+" : ""}${Number(item.premium_pct).toFixed(2)}%<br>` : ""}
            ${item.premium_note ? `<span style="color:#b91c1c;font-weight:600;">⚠ ${escapeHtml(item.premium_note)}</span><br>` : ""}
            <span style="color:var(--muted);">${escapeHtml(item.decision || "")}</span>
          </div>
        </div>`).join("")
      + `</div><p style="font-size:11.5px;color:#92400e;margin:6px 0 0;">${escapeHtml(data.etf_method || "")}</p>` : "");
}

async function loadDailyValueState(fresh = false) {
  const panel = $("dailyValuePanel"), status = $("dailyValueStatus");
  if (!panel) return;
  try {
    const data = await fetchValueCurrent(fresh);
    dailyValueState = data;
    renderDailyValuePanel();
    loadDailyHistory();
    loadMarketResearch();
    // value-current 與 ledger 會並行載入。若 ledger 先完成，第一次 render 時
    // dailyValueState 仍是 null，所有卡片都會誤顯示「今日沒有最新判定」。
    // 今日狀態抵達後主動重畫既有卡片，消除這個非同步競態。
    if (ledgerSignals.length) {
      renderLedger(document.querySelector(".ledger-filter.active")?.dataset.filter || "all");
    }
    await refreshDailyLivePrices();
  } catch (err) {
    if (status) status.textContent = "尚未產生";
    panel.innerHTML = `<p style="font-size:13px;color:#92400e;">每日價值狀態尚未可用：${escapeHtml(err.message)}</p>`;
  }
}

// 買進側當日量價佐證。分兩層呈現：流動性是客觀可成交性（可直接採用），
// 量價態勢僅為佐證且尚未通過 outcome 驗證，因此明白標示、不影響排序。
const BALANCE_LABEL = {
  stabilizing: ["買方守住均價", "#137333"],
  capitulation: ["爆量下殺", "#b91c1c"],
  drifting: ["無量整理", "#64748b"],
  firm: ["收在均價之上", "#0f766e"],
  soft: ["收在均價之下", "#b45309"],
};

function renderBrokerMarketContext(c, compact = false) {
  if (!c || typeof c !== "object" || !Object.keys(c).length) return "";
  const stamp = c.timestamp
    ? new Intl.DateTimeFormat("zh-TW", {timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false})
      .format(new Date(Number(c.timestamp) * 1000))
    : "—";
  const bidAsk = c.bidPrice != null || c.askPrice != null
    ? `買 ${c.bidPrice == null ? "—" : Number(c.bidPrice).toFixed(2)}×${c.bidVolume == null ? "—" : Number(c.bidVolume).toLocaleString()}`
      + `／賣 ${c.askPrice == null ? "—" : Number(c.askPrice).toFixed(2)}×${c.askVolume == null ? "—" : Number(c.askVolume).toLocaleString()}`
    : null;
  const metrics = [
    c.vwap != null ? `均價 ${Number(c.vwap).toFixed(2)}` : null,
    c.volumeRatio != null ? `量比 ${Number(c.volumeRatio).toFixed(2)}` : null,
    c.totalVolume != null ? `成交 ${Number(c.totalVolume).toLocaleString()} 張` : null,
    c.yesterdayVolume != null ? `昨量 ${Number(c.yesterdayVolume).toLocaleString()} 張` : null,
    bidAsk,
    c.spreadPct != null ? `價差 ${Number(c.spreadPct).toFixed(3)}%` : null,
    !compact && c.totalAmount != null ? `成交值 ${(Number(c.totalAmount) / 1e8).toFixed(2)} 億` : null,
  ].filter(Boolean);
  if (!metrics.length) return "";
  return `<div style="font-size:11.5px;color:#475569;margin-top:4px;line-height:1.55;">`
    + `📡 永豐單次快照 ${escapeHtml(c.tradeDate || "")} ${escapeHtml(stamp)}｜${escapeHtml(metrics.join("｜"))}`
    + `<br><span style="color:var(--muted);">已快取、非輪詢；量價脈絡尚未進入選股排序。</span></div>`;
}

function renderEntryEvidence(e) {
  if (!e) return "";
  const b = e.day_balance;
  const liq = e.liquidity || {};
  const [label, color] = b ? (BALANCE_LABEL[b.state] || ["—", "#64748b"]) : ["—", "#64748b"];
  const metrics = b ? [
    b.close_vs_vwap_pct != null ? `收盤 ${Number(b.close_vs_vwap_pct) >= 0 ? "+" : ""}${Number(b.close_vs_vwap_pct).toFixed(2)}% vs 均價` : null,
    b.volume_ratio != null ? `量比 ${Number(b.volume_ratio).toFixed(2)}` : null,
  ].filter(Boolean).join("｜") : "";
  const warn = asArray(liq.warnings);
  const missingLiquidity = asArray(liq.missing_fields).map(field => ({spread_pct: "價差", total_volume: "成交量"})[field] || "必要欄位");
  const liquidityIncomplete = liq.status === "insufficient" || liq.tradable === null;
  return `<div style="font-size:12px;margin-top:6px;padding:5px 7px;background:#f8fafc;border:1px solid var(--line);border-radius:5px;">
    ${b ? `<b style="color:${color};">${escapeHtml(label)}</b>${metrics ? `<span style="color:#475569;">｜${metrics}</span>` : ""}` : ""}
    ${liquidityIncomplete ? `<div style="color:#64748b;margin-top:2px;">流動性資料不足：缺${escapeHtml(missingLiquidity.length ? missingLiquidity.join("／") : "價差／成交量")}</div>` : ""}
    ${warn.length ? `<div style="color:#b91c1c;margin-top:2px;">⚠ ${escapeHtml(warn.join("；"))}</div>` : ""}
    ${e.hint ? `<div style="color:#1e3a8a;margin-top:2px;">→ ${escapeHtml(e.hint)}</div>` : ""}
    <div style="color:var(--muted);font-size:11px;margin-top:2px;">${escapeHtml(e.trade_date || "")} 量價佐證，未進排序、未改判定（尚未驗證預測力）</div>
  </div>`;
}

const KLINE_DIRECTION_COLOR = {"轉強": "#137333", "偏弱": "#b91c1c", "中性": "#64748b"};

// K 線技術面佐證（日線＋週線）。只描述，不進排序、不改判定；回測與每日紀錄驗證前僅供參考。
function renderKline(k, isEtf) {
  if (!k || isEtf || !k.daily) return "";
  const tf = (label, t) => t
    ? `<span style="color:${KLINE_DIRECTION_COLOR[t.direction] || "#64748b"};font-weight:600;">${label}${escapeHtml(t.direction)}</span>`
    : `<span style="color:#64748b;">${label}資料不足</span>`;
  const detail = (label, t) => {
    if (!t) return "";
    const parts = [
      asArray(t.signals).join("、"),
      t.k != null && t.d != null ? `K ${Number(t.k).toFixed(0)}／D ${Number(t.d).toFixed(0)}` : null,
      t.dif != null && t.macd_signal != null ? `DIF ${Number(t.dif).toFixed(2)}／訊號線 ${Number(t.macd_signal).toFixed(2)}` : null,
      t.volume_ratio != null ? `量比 ${Number(t.volume_ratio).toFixed(2)}` : null,
      t.support != null ? `近 20 根低點 ${Number(t.support).toFixed(2)}${t.support_gap_pct != null ? `（距 ${Number(t.support_gap_pct).toFixed(1)}%）` : ""}` : null,
    ].filter(Boolean);
    return `<div style="margin-top:2px;"><b>${label}</b>：${escapeHtml(parts.join("｜"))}</div>`;
  };
  return `<details style="font-size:12px;margin-top:6px;padding:5px 7px;background:#f8fafc;border:1px solid var(--line);border-radius:5px;">
    <summary style="cursor:pointer;">K 線：${tf("日線", k.daily)}｜${tf("週線", k.weekly)}｜${escapeHtml(k.agreement || "—")}</summary>
    ${k.hint ? `<div style="color:#1e3a8a;margin-top:2px;">→ ${escapeHtml(k.hint)}</div>` : ""}
    ${detail("日線", k.daily)}${detail("週線", k.weekly)}
    <div style="color:var(--muted);font-size:11px;margin-top:2px;">${escapeHtml(k.as_of || "")} 已收盤日 K 計算；週線含本週至今。只作描述，未進排序、未改判定。回測（2022–2026 母池 2,452 次跌破均線）：等 KD、MACD 或日週轉強再買，平均沒有勝過當天就買</div>
  </details>`;
}

function renderDailyValuePanel() {
    const panel = $("dailyValuePanel"), status = $("dailyValueStatus");
    const data = dailyValueState;
    if (!panel || !data) return;
    const c = data.coverage || {};
    if (status) status.textContent = `${data.as_of || "—"} · 品質 ${c.quality_covered || 0}/${c.mother_pool || 0}`
      + (c.price_total ? ` · 同日價格 ${c.price_current || 0}/${c.price_total}` : "")
      + (dailyLiveMarketSession ? " · 盤中價同步中" : "");
    if (status && data.freshness?.status === "stale") {
      status.textContent += " · 資料落後，暫不作買賣依據";
      status.style.color = "#b91c1c";
    }
    const card = item => {
      const highDistance = item.distance_from_high_252 == null
        ? ""
        : `｜距近一年高點 ${Math.abs(Number(item.distance_from_high_252) * 100).toFixed(1)}%`;
      const live = dailyLiveQuotes[item.symbol];
      const liveTime = quoteTimeLabel(live && live.regularMarketTime);
      const liveIsToday = live && !live.staleSession && liveTime.today;
      const liveLine = dailyLiveMarketSession && live
        ? (liveIsToday
          ? `<p style="font-size:12px;color:#1d4ed8;margin:4px 0 0;">🔄 盤中參考 ${fmtPrice(live.regularMarketPrice)}${liveTime.text ? `（${liveTime.text}）` : ""} · ${escapeHtml(live.source || "盤中報價")}；決策仍採正式收盤</p>${renderBrokerMarketContext(live.marketContext, true)}`
          : `<p style="font-size:12px;color:#64748b;margin:4px 0 0;">⏳ 今日尚未取得盤中成交${liveTime.text ? `；最後報價 ${fmtPrice(live.regularMarketPrice)}（${liveTime.text}）` : ""} · ${escapeHtml(live.source || "報價")}</p>`)
        : "";
      return `<article class="candidate" style="margin-bottom:8px;">
      <strong style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <span>${escapeHtml(item.symbol)} ${escapeHtml(item.name || "")}${regBadge(item.symbol)}</span><span style="color:${item.fundamental_assessment?.status === "pause_new" ? "#b45309" : "#0f766e"};">${escapeHtml(item.decision)}</span>
      </strong>
      ${item.plain_summary ? `<p class="plain-summary">${escapeHtml(item.plain_summary)}</p>` : ""}
      <p style="font-size:12.5px;margin:6px 0;">正式收盤 ${Number(item.price).toFixed(2)}｜${escapeHtml(item.valuation_zone)}｜${escapeHtml(item.trend)}${item.is_etf
        ? (item.dca ? `｜${etfMaText(item.ma240, item.ma240_deviation_pct, item.ma240_band)}` : "")
        : `｜ROE ${item.roe_ttm == null ? "—" : Number(item.roe_ttm).toFixed(1) + "%"}`}${highDistance}</p>
      <p style="font-size:12px;color:var(--muted);margin:0;">${escapeHtml(tidyNumbers(asArray(item.reasons).slice(0, 2).join("；")) || "—")}</p>
      ${liveLine}
      ${renderEntryEvidence(item.entry_evidence)}
      ${renderKline(item.kline, item.is_etf)}
      ${klineChartBlock(item.symbol, "daily")}
      ${renderFundamentalWarnings(item)}
      ${provenanceLine(item)}
    </article>`;
    };
    // 母池擴為 200 檔後，候選可能超過後端預先切好的前幾名；這裡直接從當日完整評估取全部，
    // 依排序分數由高到低，避免像 2026-11-13 那樣 7 檔候選只顯示 5 檔。
    const formalPicks = asArray(data.evaluations).filter(item =>
      item.decision === "可分批研究" && item.eligible_pool && !item.is_etf && item.as_of === data.as_of
      && item.decision_context?.executable !== false)
      .sort((a, b) => Number(b.rank_score || 0) - Number(a.rank_score || 0));
    const picks = formalPicks.length ? formalPicks : asArray(data.top_picks);
    const waiting = asArray(data.waiting_list);
    const etfs = asArray(data.etf_candidates);
    const paused = asArray(data.evaluations).filter(item =>
      item.fundamental_assessment?.status === "pause_new" && item.decision_context?.executable !== false);
    // B 級並行觀察：從當日完整評估即時篩，不用後端預先切好的名單，避免與盤中重算後的狀態不一致。
    const tierB = asArray(data.evaluations).filter(item =>
      item.quality_tier === "B" && item.eligible_pool && !item.is_etf && item.as_of === data.as_of
      && item.decision_context?.executable !== false);
    const tierBPicks = tierB.filter(item => item.relaxed_decision === "可分批研究")
      .sort((a, b) => Number(b.rank_score || 0) - Number(a.rank_score || 0)).slice(0, 10);
    const tierBCard = item => `<article class="candidate" style="margin-bottom:8px;border-left:3px solid #7c3aed;">
      <strong style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <span>${escapeHtml(item.symbol)} ${escapeHtml(item.name || "")}${regBadge(item.symbol)}</span><span style="color:#6d28d9;">B 級・${escapeHtml(item.relaxed_decision || "—")}</span>
      </strong>
      <p class="plain-summary">放寬理由：${escapeHtml(item.tier_b_basis || "—")}。</p>
      <p style="font-size:12.5px;margin:6px 0;">正式收盤 ${Number(item.price).toFixed(2)}｜${escapeHtml(item.valuation_zone)}｜${escapeHtml(item.trend)}｜ROE ${item.roe_ttm == null ? "—" : Number(item.roe_ttm).toFixed(1) + "%"}</p>
      <p style="font-size:12px;color:var(--muted);margin:0;">正式判定仍為「${escapeHtml(item.decision)}」。${item.turn_price ? `脫離下跌趨勢參考價 ${Number(item.turn_price).toFixed(2)}。` : ""}</p>
      ${renderFundamentalWarnings(item)}
      ${provenanceLine(item)}
    </article>`;
    const tierBRules = asArray(data.tier_b?.rules);
    const tierBOther = {};
    tierB.filter(item => item.relaxed_decision !== "可分批研究").forEach(item => {
      const key = item.relaxed_decision || "—";
      (tierBOther[key] = tierBOther[key] || []).push(`${item.symbol.replace(/\.TWO?$/, "")} ${item.name || ""}`.trim());
    });
    const tierBBlock = !data.tier_b ? "" : `<details style="margin-top:10px;" ${tierBPicks.length ? "open" : ""}>
        <summary style="cursor:pointer;font-size:13px;font-weight:600;color:#6d28d9;">B 級並行觀察：放寬門檻後可分批研究（${tierBPicks.length}）・B 級共 ${tierB.length} 檔</summary>
        <p style="font-size:12px;color:var(--muted);margin:6px 0;">正式門檻沒有改。B 級是「品質篩只差一項、而且合乎事先定好的原則」的股票，另外列出、每天記錄，之後用來檢驗放寬門檻到底有沒有用。<strong>放寬不代表報酬會提高</strong>，也不進正式候選與決策帳本。</p>
        ${tierBRules.length ? `<ul style="font-size:12px;color:var(--muted);margin:0 0 8px 18px;padding:0;">${tierBRules.map(rule => `<li>${escapeHtml(rule)}</li>`).join("")}</ul>` : ""}
        ${tierBPicks.length ? tierBPicks.map(tierBCard).join("") : `<p style="font-size:13px;color:var(--muted);">今天沒有 B 級股票同時符合估值與止跌條件。</p>`}
        ${Object.keys(tierBOther).length ? `<p style="font-size:12px;color:var(--muted);margin:6px 0 0;">其餘 B 級：${Object.entries(tierBOther).map(([key, names]) => `${escapeHtml(key)}（${names.length}）${escapeHtml(names.slice(0, 8).join("、"))}${names.length > 8 ? "…" : ""}`).join("；")}</p>` : ""}
      </details>`;
    panel.innerHTML = `
      <div style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:7px;padding:8px 10px;margin-bottom:10px;font-size:12px;color:#065f46;">
        母池 ${c.mother_pool || 0} 檔中，目前 ${c.quality_covered || 0} 檔具完整品質資料；其餘 ${c.not_yet_covered || 0} 檔不會假裝已完成基本面判定。
      </div>
      <h3 style="font-size:14px;margin:8px 0;">可分批研究（${picks.length}）</h3>
      ${picks.length ? picks.map(card).join("") : `<p style="font-size:13px;color:var(--muted);">${data.freshness?.status !== "current" ? "分析資料尚未追平完整交易日，暫停買賣判定，所以今天這裡沒有候選卡片。個股技術面可在下方「📈 每日評估池」點開，或用「📈 個股 K 線圖」輸入代號。" : asArray(data.evaluations).some(i => i.decision_context?.executable === false) ? "部分資料需重算或補齊；未驗證的標的不列買進候選。" : "目前沒有同時通過品質、估值與止跌條件的標的。"}</p>`}
      ${paused.length ? `<details open style="margin-top:8px;"><summary style="font-size:13px;font-weight:600;color:#b45309;">基本面待確認，暫緩新增（${paused.length}）</summary>${paused.map(card).join("")}</details>` : ""}
      ${waiting.length ? `<details style="margin-top:8px;"><summary style="cursor:pointer;font-size:13px;font-weight:600;">暫不追價／等待止跌／高風險（${waiting.length}）</summary><div style="margin-top:8px;">${waiting.map(card).join("")}</div></details>` : ""}
      ${tierBBlock}
      ${klinePoolBlock(data)}
      ${etfs.length ? `<h3 style="font-size:14px;margin:14px 0 4px;">ETF 子軌（${etfs.length}）</h3>
        <p style="font-size:12px;color:var(--muted);margin:0 0 8px;">ETF 子軌採定期定額：每月固定投入，不依價位擇時；年線乖離只當市場位置參考。回測（2008–2026）顯示舊的百分位擇時規則落後定期定額，年線加權投入也未勝出。更多 ETF 見 <a href="/etf.html">ETF 研究室</a>。</p>
        ${etfs.map(card).join("")}` : ""}`;
    applyKlinePoolFilter(panel);
    renderMyHoldings();
}

// 每日評估池：今天評估過的每一檔都能展開 K 線與技術分析，不受候選數量或資料是否落後影響。
let klinePoolFilter = "";
let klinePoolOpen = false;
const KLINE_POOL_ORDER = ["可分批研究", "等待止跌"];
function klinePoolBlock(data) {
  const seen = new Set();
  const items = asArray(data.evaluations).filter(item => {
    const key = String(item.symbol || "").toUpperCase();
    if (!isValidSymbol(item.symbol) || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  if (!items.length) return "";
  const rank = d => { const i = KLINE_POOL_ORDER.indexOf(d); return i < 0 ? KLINE_POOL_ORDER.length : i; };
  items.sort((a, b) => Number(!!a.is_etf) - Number(!!b.is_etf) || rank(a.decision) - rank(b.decision)
    || Number(b.rank_score || 0) - Number(a.rank_score || 0));
  const row = item => {
    const code = String(item.symbol).replace(/\.TWO?$/, "");
    const label = `<span class="kline-pool-name">📈 ${escapeHtml(code)} ${escapeHtml(item.name || "")}</span>`
      + `<span class="kline-pool-decision">${escapeHtml(item.decision || "—")}</span>`;
    const hay = `${code} ${item.symbol} ${item.name || ""} ${item.decision || ""}`.toLowerCase();
    return `<div class="kline-pool-row" data-search="${escapeHtml(hay)}">${klineChartBlock(item.symbol, "pool", null, label)}</div>`;
  };
  return `<details class="kline-pool" data-kline-pool ${klinePoolOpen ? "open" : ""}>
      <summary>📈 每日評估池：全部 ${items.length} 檔都能點開看 K 線與技術分析</summary>
      <p style="font-size:12px;color:var(--muted);margin:6px 0;">點任一檔展開日線／週線圖，上方同時列出技術分析結論。只作技術面參考，不改判定、不進排序。</p>
      <input type="search" class="kline-pool-filter" data-kline-pool-filter placeholder="輸入代號、名稱或判定篩選" value="${escapeHtml(klinePoolFilter)}">
      <div class="kline-pool-list">${items.map(row).join("")}</div>
    </details>`;
}

function applyKlinePoolFilter(root = document) {
  const q = klinePoolFilter.trim().toLowerCase();
  root.querySelectorAll(".kline-pool-row").forEach(el => {
    el.hidden = !!q && !String(el.dataset.search || "").includes(q);
  });
}

document.addEventListener("input", ev => {
  const el = ev.target;
  if (!(el instanceof HTMLInputElement) || !el.hasAttribute("data-kline-pool-filter")) return;
  klinePoolFilter = el.value;
  applyKlinePoolFilter(el.closest(".kline-pool") || document);
});
document.addEventListener("toggle", ev => {
  const el = ev.target;
  if (el instanceof HTMLDetailsElement && el.hasAttribute("data-kline-pool")) klinePoolOpen = el.open;
}, true);

function renderFundamentalWarnings(item) {
  const f = item.fundamental_trend || {};
  const warnings = [];
  if (Number(f.monthly_revenue_negative_streak) >= 3) warnings.push(`月營收年減連續 ${f.monthly_revenue_negative_streak} 個月`);
  if (f.gross_margin_decline_2q) warnings.push("毛利率連兩季下降");
  if (f.operating_margin_decline_2q) warnings.push("營益率連兩季下降");
  if (f.earnings_quality_ttm != null && Number(f.earnings_quality_ttm) < 0.8) warnings.push("現金流／盈餘品質偏弱");
  const assessment = item.fundamental_assessment || {};
  const policy = assessment.status === "pause_new" ? "暫緩新買與追加；持股另依風險條件評估"
    : assessment.status === "insufficient" ? "資料不足，暫停新增判定"
    : assessment.status === "thesis_review" ? "品質未通過，核對投資論點"
    : warnings.length ? "持續觀察" : "";
  const reasons = asArray(assessment.reasons);
  return warnings.length || policy ? `<p style="font-size:12px;color:#b91c1c;margin:6px 0;">${policy ? `<b>${escapeHtml(policy)}</b>。` : ""}基本面警訊：${escapeHtml((reasons.length ? reasons : warnings).join("；"))}。低估值不代表獲利必然復甦。</p>` : "";
}

let marketResearchData = null;
async function loadMarketResearch() {
  if (!$("marketResearchPanel")) return;
  try {
    marketResearchData = await readJson(await fetch("/api/market-research", {cache: "no-store"}));
    renderMarketResearch();
  } catch (err) { $("marketResearchPanel").textContent = `行情排行暫不可用：${err.message}`; }
}

function renderMarketResearch() {
  const data = marketResearchData;
  if (!data) return;
  const [scope, key] = String($("marketResearchMode")?.value || "pool:rvol20").split(":");
  const market = data.market_scanners;
  const useMarket = scope === "market" && market;
  const rows = asArray(useMarket ? market?.rankings?.[key] : data.rankings?.[key]);
  const days = Number(data.rvol_days || 0);
  $("marketResearchStatus").textContent = `${data.as_of || "—"} · ${useMarket ? "永豐全市場掃描" : `母池＋ETF ${data.coverage || 0} 檔`}`
    + `${!useMarket && key === "rvol20" ? ` · 均量基準 ${days} 日` : ""} · ${data.freshness?.status === "current" ? "完整交易日" : "資料落後"}`;
  const fmt = (v, d = 2, suffix = "") => v == null ? "—" : `${Number(v).toFixed(d)}${suffix}`;
  const change = row => row.change_rate != null ? fmt(row.change_rate, 2, "%")
    : (key === "gainers" || key === "losers") && row.rank_value != null ? fmt(row.rank_value, 2, "%")
    : row.change_price != null && row.close && row.close !== row.change_price
      ? fmt(Number(row.change_price) / (Number(row.close) - Number(row.change_price)) * 100, 2, "%") : "—";
  const quality = row => {
    const text = row.decision || "未納入品質評估";
    const muted = /未在母池|未納入/.test(text);
    return `<span style="color:${muted ? "var(--muted)" : "inherit"};">${escapeHtml(text)}</span>`
      + asArray(row.regulatory).map(f => ` <span class="pill" style="font-size:11px;color:#b91c1c;border-color:#fecaca;">⚠ ${escapeHtml(f)}</span>`).join("");
  };
  const note = useMarket
    ? "全市場排行多數不在母池，沒有品質判定；只當作市場熱度參考。"
    : key === "rvol20"
      ? `相對量＝當日成交量 ÷ 前 ${days || "N"} 日平均（逐日累積至 20 日）。量能放大代表關注度改變，方向要看漲跌與收盤相對均價；預測力尚未驗證，不改買賣判定。`
      : key === "volume_ratio" ? "永豐量比只和昨日比，昨日量縮時容易誇大；建議以「相對近 20 日均量」為主。" : "";
  $("marketResearchPanel").innerHTML = (rows.length ? `<div style="overflow:auto;"><table><thead><tr><th>代號／名稱</th><th>收盤</th><th>漲跌</th><th>成交值</th>`
    + `<th>相對量(20日)</th><th>量比(昨日)</th><th>收盤 vs 均價</th><th>品質判定</th></tr></thead><tbody>`
    + rows.map(row => `<tr><td>${escapeHtml(row.symbol || row.code)} ${escapeHtml(row.name || "")}</td><td>${fmt(row.close)}</td><td>${change(row)}</td>`
      + `<td>${row.total_amount == null ? "—" : (Number(row.total_amount) / 1e8).toFixed(2) + " 億"}</td>`
      + `<td>${row.rvol20 == null ? "—" : `<b>${fmt(row.rvol20)}</b>`}</td><td>${fmt(row.volume_ratio)}</td>`
      + `<td>${fmt(row.close_vs_vwap_pct ?? (row.average_price && row.close ? (row.close / row.average_price - 1) * 100 : null), 2, "%")}</td>`
      + `<td>${quality(row)}</td></tr>`).join("") + "</tbody></table></div>"
    : key === "rvol20" ? "相對量需至少 5 個交易日的盤後快照才計算；資料累積中。" : "此排行尚無同日有效資料，不以舊排行替代。")
    + (note ? `<p style="font-size:11.5px;color:var(--muted);margin:6px 0 0;">${escapeHtml(note)}</p>` : "");
}

async function loadDailyHistory() {
  const select = $("dailyHistoryDate");
  if (!select) return;
  try {
    const data = await readJson(await fetch("/api/daily-history", {cache: "no-store"}));
    const dates = asArray(data.entries || data.days || data.dates).map(entry => typeof entry === "string" ? entry : entry.as_of || entry.date).filter(Boolean);
    select.innerHTML = dates.map(day => `<option value="${escapeHtml(day)}">${escapeHtml(day)}</option>`).join("");
    $("dailyHistoryStatus").textContent = `${dates.length} 個完整交易日 · ${data.storage?.durable ? "私有雲端保存" : "尚未持久化"}`;
    if (dates.length) await loadDailyHistoryDay();
    else $("dailyHistoryPanel").textContent = "每日分析歷史尚未建立；新排程將按交易日保存，不改寫原始決策卡。";
  } catch (err) { $("dailyHistoryPanel").textContent = `每日紀錄暫不可用：${err.message}`; }
}

async function loadDailyHistoryDay() {
  const day = $("dailyHistoryDate")?.value;
  if (!day) return;
  try {
  const data = await readJson(await fetch(`/api/daily-history?date=${encodeURIComponent(day)}`, {cache: "no-store"}));
  if ($("dailyHistoryDate").value !== day) return;
  const state = data.state || data;
  const rows = asArray(state.evaluations);
  $("dailyHistoryPanel").innerHTML = `<p style="font-size:12px;">資料日 ${escapeHtml(state.as_of || day)}｜${rows.length} 檔｜重算 ${escapeHtml(taipeiStamp(state.generated_at))}</p>`
    + `<div style="overflow:auto;max-height:360px;"><table><thead><tr><th>股票</th><th>收盤</th><th>該日判定</th><th title="本益比或股價淨值比相對自身歷史的百分位；不是股價高低或合理價折扣">估值歷史位階</th><th title="收盤在近 252 個交易日收盤價中的百分位">一年價格位階</th><th title="距近 252 交易日最高收盤；與盤中最高價不同">距一年最高收盤</th><th>趨勢</th></tr></thead><tbody>`
    + rows.map(row => `<tr><td>${escapeHtml(row.symbol)} ${escapeHtml(row.name || "")}</td><td>${row.price == null ? "—" : Number(row.price).toFixed(2)}</td><td>${decisionCell(row)}</td><td>${valuationPositionText(row)}</td><td>${row.price_pct_252 == null ? "—" : "P" + Number(row.price_pct_252).toFixed(1)}</td><td>${row.distance_from_high_252 == null ? "—" : (Number(row.distance_from_high_252) * 100).toFixed(1) + "%"}</td><td>${escapeHtml(row.trend || "—")}</td></tr>`).join("") + "</tbody></table></div>"
    + `<p style="font-size:12px;color:var(--muted);">估值低位與股價高位可以同時存在，例如獲利成長快於股價。百分位是歷史比較，不能直接推定值得買進。</p>`;
  } catch (err) {
    if ($("dailyHistoryDate")?.value === day) $("dailyHistoryPanel").textContent = `每日紀錄讀取失敗：${err.message}`;
  }
}

function taipeiStamp(value) {
  const moment = value ? new Date(value) : null;
  return moment && !isNaN(moment)
    ? new Intl.DateTimeFormat("zh-TW", {timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hour12: false}).format(moment) + " 台北"
    : "—";
}

// 「資料不足」要說出是哪一項不足；內部代碼轉成白話，其他原因原樣顯示。
const QUALITY_GAP_TEXT = {
  nonpositive_ttm_net_income: "近四季淨利合計 ≤ 0，現金轉換率不適用",
};
function qualityGapText(reason) {
  return String(reason || "").replace(/[a-z_]+/g, code => QUALITY_GAP_TEXT[code] || code);
}
function decisionCell(row) {
  const decision = escapeHtml(row.decision || "—");
  const gaps = String(row.decision || "").includes("資料不足") ? asArray(row.quality_missing) : [];
  return gaps.length
    ? `${decision}<div style="font-size:11px;color:#92400e;">${escapeHtml(gaps.map(qualityGapText).join("；"))}</div>`
    : decision;
}

function valuationPositionText(row) {
  if (row.valuation_pct == null) return "—";
  const basis = String(row.valuation_basis || "估值");
  const multiple = basis.startsWith("PBR") ? row.pb : row.pe;
  return `${escapeHtml(basis)} 約 P${Number(row.valuation_pct).toFixed(1)}${multiple == null ? "" : `（${Number(multiple).toFixed(2)} 倍）`}`;
}

async function refreshDailyLivePrices() {
  if (!dailyValueState) return;
  const items = [...asArray(dailyValueState.top_picks), ...asArray(dailyValueState.waiting_list),
    ...asArray(dailyValueState.etf_candidates)];
  const symbols = [...new Set(items.map(item => item.symbol).filter(isValidSymbol))];
  if (!symbols.length) return;
  try {
    const res = await fetch(`/api/quote?symbols=${encodeURIComponent(symbols.join(","))}`, {cache: "no-store"});
    const data = await readJson(res);
    dailyLiveMarketSession = data.marketSession === true;
    dailyLiveQuotes = {};
    asArray(data.quoteResponse?.result).forEach(row => { if (isValidSymbol(row.symbol)) dailyLiveQuotes[row.symbol] = row; });
    renderDailyValuePanel();
  } catch (err) {
    console.warn("daily live prices unavailable:", err);
  } finally {
    if (dailyLiveTimer) clearTimeout(dailyLiveTimer);
    if (dailyLiveMarketSession) dailyLiveTimer = setTimeout(refreshDailyLivePrices, 60000);
  }
}

async function loadDecisionLedger() {
  const grid = $("ledgerGrid");
  const statusEl = $("ledgerStatus");
  if (!grid) return;
  try {
    statusEl.textContent = "Durable: 讀取中...";
    // 單一決策鏈：首頁只讀價值個股與 ETF 子軌，不再載入挑戰者或三方競賽訊號。
    const res = await fetch("/api/decision-ledger?limit=120&agents=claude-value,claude-etf-subtrack");
    const data = await readJson(res);
    
    // Update status
    const storage = data.storage || {};
    const count = data.storage?.event_count ?? data.signal_count ?? 0;
    statusEl.textContent = `Durable: ${storage.durable ? "✅ 已同步" : "❌ 未同步"}`;
    if (storage.durable) {
      statusEl.style.background = "#e6f4ea";
      statusEl.style.color = "#137333";
      statusEl.style.borderColor = "#ceead6";
    } else {
      statusEl.style.background = "#fce8e6";
      statusEl.style.color = "#c5221f";
      statusEl.style.borderColor = "#fad2cf";
    }
    
    $("ledgerTotalEvents").textContent = count;
    
    let signals = asArray(data.signals || data.events).filter(s => s.event_type === "signal");
    // 同一 agent+標的可能有多版凍結（如 ETF 卡因原參考價錯誤而重凍）：只保留最新 cutoff，
    // 否則舊的錯誤卡與其失真報酬會同時顯示。
    // 排序鍵需含 recorded_at：同一天重凍多版時，只比 data_cutoff 會取到舊版
    const rank = s => `${s.data_cutoff || ""}|${s.recorded_at || ""}`;
    const newest = new Map();
    signals.forEach(s => {
      const key = `${s.agent_id}|${s.symbol}`;
      const prev = newest.get(key);
      if (!prev || rank(s) > rank(prev)) newest.set(key, s);
    });
    signals = [...newest.values()];
    ledgerSignals = signals;
    
    const valueSignals = signals.filter(s => s.agent_id === "claude-value");
    const etfSignals = signals.filter(s => s.agent_id === "claude-etf-subtrack");
    
    $("ledgerValueSignals").textContent = valueSignals.length;
    $("ledgerEtfSignals").textContent = etfSignals.length;
    $("ledgerSource").textContent = storage.source || "local";
    
    // Setup filter click handlers
    setupLedgerFilters();

    // 先取現價，卡片才能標示「凍結建議現在是否仍成立」
    const valueSyms = signals.filter(s => s.agent_id === "claude-value" || s.agent_id === "claude-etf-subtrack")
                             .map(s => s.symbol);
    livePrices = await fetchLivePrices(valueSyms);

    // 預設顯示所有歷史卡；各動作分頁則以今日 current-state 篩選。
    const defBtn = document.querySelector('.ledger-filter[data-filter="all"]');
    if (defBtn) defBtn.click(); else renderLedger("all");

    // 帳本就緒後才能對照持股建議與復盤成績
    renderReview();
    renderMyHoldings();
    
  } catch (err) {
    console.error("Error loading decision ledger:", err);
    statusEl.textContent = `Durable: 載入失敗`;
    grid.innerHTML = `<p style="grid-column: span 3; text-align: center; color: var(--red); padding: 20px;">載入帳本失敗: ${err.message}</p>`;
  }
}

function setupLedgerFilters() {
  const container = $("ledgerFilters");
  if (!container || container.dataset.initialized) return;
  container.dataset.initialized = "true";
  
  container.addEventListener("click", (e) => {
    const btn = e.target.closest(".ledger-filter");
    if (!btn) return;
    
    // Toggle active classes
    container.querySelectorAll(".ledger-filter").forEach(b => {
      b.classList.remove("active");
      b.style.background = "#fff";
      b.style.color = "var(--muted)";
      b.style.borderColor = "var(--line)";
      b.style.fontWeight = "normal";
    });
    
    btn.classList.add("active");
    btn.style.background = "#e6f4ea";
    btn.style.color = "#137333";
    btn.style.borderColor = "#10b981";
    btn.style.fontWeight = "600";
    
    const filter = btn.dataset.filter;
    renderLedger(filter);
  });
}

// 使用者持股（策略實驗室輸入、localStorage 同源共享）→ 首頁卡片標記 💼
function heldSymbolSet() {
  try {
    return new Set(effectiveHoldings().map(item => item.symbol));
  } catch (err) { return new Set(); }
}
let _heldSet = null;
function heldBadge(symbol) {
  if (!_heldSet) _heldSet = heldSymbolSet();
  return _heldSet.has((symbol || "").toUpperCase())
    ? `<span style="font-size:10px; color:#1d4ed8; background:#eff6ff; border:1px solid #bfdbfe; padding:1px 5px; border-radius:3px;">💼 您持有</span>`
    : "";
}

// 分頁顯示的是「今天應該怎麼做」，不是歷史卡凍結時的 action。
// quality fail / 排除 / 賣出檢查一律歸入今日排除，避免 action=watch 掩蓋硬篩失敗。
function currentDecisionKind(signal) {
  return evaluationDecisionKind(currentEvaluation(signal.symbol));
}

function updateLedgerFilterCounts(valueSignals) {
  const currentItems = asArray(dailyValueState?.evaluations);
  const counts = {
    all: valueSignals.length,
    accumulate: currentItems.filter(s => currentDecisionKind(s) === "accumulate").length,
    watch: currentItems.filter(s => currentDecisionKind(s) === "watch").length,
    holdings: _heldSet.size,
    avoid: currentItems.filter(s => currentDecisionKind(s) === "avoid").length
  };
  document.querySelectorAll(".ledger-filter").forEach(btn => {
    const label = btn.dataset.label;
    if (label && Object.prototype.hasOwnProperty.call(counts, btn.dataset.filter)) {
      btn.textContent = `${label} (${counts[btn.dataset.filter]})`;
    }
  });
}

function renderLedger(filterType) {
  const grid = $("ledgerGrid");
  if (!grid || !ledgerSignals) return;
  _heldSet = heldSymbolSet(); // refresh per render

  const isValueAgent = (s) => s.agent_id === "claude-value" || s.agent_id === "claude-etf-subtrack";
  const valueSignals = ledgerSignals.filter(isValueAgent);
  updateLedgerFilterCounts(valueSignals);

  if (filterType !== "all" && dailyValueState) {
    const rows = asArray(dailyValueState.evaluations).filter(item => filterType === "holdings"
      ? _heldSet.has(item.symbol) : currentDecisionKind(item) === filterType);
    const missing = filterType === "holdings" ? [..._heldSet].filter(symbol => !rows.some(item => item.symbol === symbol)) : [];
    grid.innerHTML = rows.map(item => `<article class="candidate"><strong>${escapeHtml(item.symbol)} ${escapeHtml(item.name || "")}${heldBadge(item.symbol)}</strong><p>${escapeHtml(item.decision || "—")}｜正式收盤 ${item.price == null ? "—" : Number(item.price).toFixed(2)}</p><p style="font-size:12px;color:var(--muted);">資料日 ${escapeHtml(item.as_of || "—")}｜${escapeHtml(item.trend || "—")}｜${escapeHtml(item.valuation_zone || "—")}</p>${renderFundamentalWarnings(item)}${provenanceLine(item)}</article>`).join("")
      + missing.map(symbol => `<article class="candidate"><strong>${escapeHtml(symbol)}</strong><p>持股尚無同日母池評估，完整持股分析見上方。</p></article>`).join("")
      || "<p>目前沒有符合條件的當日評估。</p>";
    return;
  }

  let filtered = [];
  if (filterType === "all") {
    filtered = valueSignals;
  } else if (filterType === "holdings") {
    filtered = valueSignals.filter(s => _heldSet.has((s.symbol || "").toUpperCase()));
  } else if (filterType === "accumulate") {
    filtered = valueSignals.filter(s => currentDecisionKind(s) === "accumulate");
  } else if (filterType === "watch") {
    filtered = valueSignals.filter(s => currentDecisionKind(s) === "watch");
  } else if (filterType === "avoid") {
    filtered = valueSignals.filter(s => currentDecisionKind(s) === "avoid");
  }
  
  if (filtered.length === 0) {
    const emptyMessages = {
      holdings: "目前已儲存的持股中，沒有可對應的歷史決策卡；持股分析仍顯示在頁面上方。",
      avoid: "帳本追蹤標的目前沒有今日排除；母池的其他排除標的請看上方今日狀態。",
      accumulate: "帳本追蹤標的目前沒有今日買進訊號。",
      watch: "帳本追蹤標的目前沒有今日觀察訊號。"
    };
    grid.innerHTML = `<p style="grid-column: span 3; text-align: center; color: var(--muted); padding: 20px;">${emptyMessages[filterType] || "無符合篩選條件的決策信號。"}</p>`;
    return;
  }
  
  grid.innerHTML = filtered.map(s => {
    const action = s.action || "watch";
    
    // Map various strings to the 4 standard classes in styles.css
    let badgeCls = "badge-hold";
    const actLower = action.toLowerCase();
    if (actLower.includes("accumulate") || actLower.includes("buy_zone") || actLower.includes("buy")) {
      badgeCls = "badge-accumulate";
    } else if (actLower.includes("watch")) {
      badgeCls = "badge-watch";
    } else if (actLower.includes("avoid")) {
      badgeCls = "badge-avoid";
    } else if (actLower.includes("hold") || actLower.includes("benchmark")) {
      badgeCls = "badge-hold";
    }
    
    const symbolCode = s.symbol.split(".")[0];
    const name = escapeHtml(s.name || symbolCode);
    const refPrice = fmtPrice(s.reference_price);
    
    let entryRange = "—";
    if (s.entry_range) {
      if (Array.isArray(s.entry_range)) {
        entryRange = `${fmtPrice(s.entry_range[0])} - ${fmtPrice(s.entry_range[1])}`;
      } else {
        entryRange = escapeHtml(String(s.entry_range));
      }
    }
    
    // Parse evidence and format pillars
    let business = "—";
    let valuation = "—";
    let risk = s.market_risk || "—";
    let chips = "—";
    
    const isEtf = s.agent_id === "claude-etf-subtrack" || s.symbol.startsWith("00");
    const evidence = asArray(s.evidence);
    
    if (isEtf) {
      evidence.forEach(e => {
        const claim = e.claim || (typeof e === "string" ? e : "");
        if (claim.includes("指數") || claim.includes("追蹤") || claim.includes("成分") || claim.includes("編製") || claim.includes("選股")) {
          business = claim;
        } else if (claim.includes("百分位") || claim.includes("位階") || claim.includes("費用") || claim.includes("費率") || claim.includes("內扣") || claim.includes("成本")) {
          valuation = (valuation === "—" || claim.includes("百分位")) ? claim : valuation;
        } else if (claim.includes("規模") || claim.includes("配息") || claim.includes("殖利率") || claim.includes("平準金") || claim.includes("流動性")) {
          chips = claim;
        }
      });
    } else {
      // 帳本記帳用的證據（換卡說明、凍結當下量價存證）不屬於任何一欄；
      // 舊版用「買／賣」字樣比對，會把「本卡取代…原買進區間」誤放進法人籌碼，
      // 並蓋掉真正的「法人30d…」。籌碼欄只認法人／籌碼字樣，且保留第一筆命中。
      const bookkeeping = claim => /^本卡取代|^凍結當下/.test(claim);
      evidence.forEach(e => {
        const claim = e.claim || (typeof e === "string" ? e : "");
        if (!claim || bookkeeping(claim)) return;
        if (claim.includes("ROE") || claim.includes("GPM") || claim.includes("OPM") || claim.includes("商業")) {
          business = claim;
        } else if (claim.includes("PE") || claim.includes("PB") || claim.includes("估值") || claim.includes("百分位")) {
          valuation = claim;
        } else if ((claim.includes("法人") || claim.includes("籌碼")) && chips === "—") {
          chips = claim;
        }
      });
    }
    
    // If evidence was a list of strings and didn't match the criteria, list the first few
    if (business === "—" && evidence.length > 0) {
      business = typeof evidence[0] === "string" ? evidence[0] : (evidence[0].claim || "—");
    }
    if (chips === "—" && !isEtf) chips = "本卡未記錄法人籌碼";
    
    // Outcome：ledger materialize() 產出的是 outcomes["1D"|"5D"|"20D"…].gross_return，
    // 舊版誤讀 s.outcome.return_20d（不存在）→ 永遠 Pending。改為顯示「已成熟」期數。
    const outcomeCells = renderOutcomeCells(s);
    
    const dqBadge = dataQualityBadge(s);
    
    const agentLabel = escapeHtml(s.agent_id || "unknown");
    business = escapeHtml(tidyNumbers(business));
    valuation = escapeHtml(tidyNumbers(valuation));
    chips = escapeHtml(tidyNumbers(chips));

    const pillar1Title = isEtf ? "📈 追蹤指數與邏輯" : "💼 商業與品質";
    const pillar2Title = isEtf ? "💰 內扣費用與成本" : "📊 估值與百分位";
    const pillar3Title = isEtf ? "🏦 基金規模與配息" : "🚀 法人籌碼";

    return `
      <div class="ledger-card">
        <div style="font-weight: bold; font-size: 15px; display: flex; align-items: center; gap: 8px;">
          <span>${name}</span>
          <span style="font-family: monospace; color: var(--muted); font-size: 12px;">${escapeHtml(s.symbol)}</span>
          ${dqBadge}
          ${heldBadge(s.symbol)}
        </div>
        <span class="ledger-badge ${badgeCls}">${escapeHtml(action.toUpperCase())}</span>
        
        <div class="ledger-meta">
          <span>Agent: ${agentLabel}</span>
          <span>Cutoff: ${escapeHtml(s.data_cutoff)}</span>
        </div>
        <div class="ledger-meta" style="border-top: none; padding-top: 0; margin-top: -4px;">
          <span>凍結參考價 ${refPrice}${s.reference_price_date ? `（${escapeHtml(s.reference_price_date)}）` : ""}</span>
          <span>Entry: [${entryRange}]</span>
        </div>
        
        ${presentDecision(s, _heldSet && _heldSet.has((s.symbol || "").toUpperCase()))}
        ${freshnessBadge(s)}

        <div class="ledger-pillars">
          <div class="pillar-box" style="grid-column: span 2;">
            <span class="pillar-title">${pillar1Title}</span>
            <span class="pillar-desc">${business}</span>
          </div>
          <div class="pillar-box" style="grid-column: span 2;">
            <span class="pillar-title">${pillar2Title}</span>
            <span class="pillar-desc">${valuation}</span>
          </div>
          <div class="pillar-box" style="grid-column: span 2;">
            <span class="pillar-title">${pillar3Title}</span>
            <span class="pillar-desc">${chips}</span>
          </div>
          <div class="pillar-box" style="grid-column: span 2;">
            <span class="pillar-title">⚠️ 風險與失效條件</span>
            <span class="pillar-desc" style="color:var(--red); font-size:11px;">${escapeHtml(s.invalidation || risk)}</span>
          </div>
        </div>
        
        <div class="ledger-outcome">${outcomeCells}</div>
      </div>
    `;
  }).join("");
}

// DQ 徽章：舊版只要 valuation 不是 "medium" 就顯示綠色 High（連缺值也算 High），
// 而且看的是凍結卡當時的估值資料；同一張卡今日判定卻可能是「資料不足」。
// 今日判定資料不足時以今日為準顯示琥珀色；否則才顯示凍結時的估值資料品質，缺值不顯示。
function dataQualityBadge(signal) {
  const style = (fg, bg, border) => `font-size:10px; color:${fg}; background:${bg}; border:1px solid ${border}; padding:1px 4px; border-radius:3px;`;
  const amber = style("#d97706", "#fffbeb", "#fde68a");
  const cur = currentEvaluation(signal.symbol);
  if (cur && (String(cur.decision || "").includes("資料不足") || cur.fundamental_assessment?.status === "insufficient")) {
    return `<span style="${amber}" title="今日評估缺少完整品質資料，暫停判定">DQ: 今日不足</span>`;
  }
  const level = String(signal.data_quality?.valuation || "").toLowerCase();
  const title = "凍結當時的估值資料品質";
  if (level === "high") return `<span style="${style("#0f766e", "#e6f4ea", "#ceead6")}" title="${title}">DQ: High</span>`;
  if (level === "medium") return `<span style="${amber}" title="${title}">DQ: Med</span>`;
  if (level === "low") return `<span style="${style("#b91c1c", "#fef2f2", "#fecaca")}" title="${title}">DQ: Low</span>`;
  return "";
}

// ---- 凍結卡的「現在還算數嗎」即時檢核 ----
// 卡片是凍結快照（為了 shadow 驗證不可竄改），但價格每天在動：若不比對現價，
// 使用者會把兩週前的 accumulate 當成今天的買點。以下用現價 vs entry_range 判定時效。
let livePrices = {};

async function fetchLivePrices(symbols) {
  const uniq = [...new Set(symbols.filter(Boolean))];
  if (!uniq.length) return {};
  try {
    const res = await fetch(`/api/quote?symbols=${encodeURIComponent(uniq.join(","))}`);
    const d = await readJson(res);
    const out = {};
    asArray((d.quoteResponse || {}).result).forEach(q => {
      if (q && q.symbol && q.regularMarketPrice != null) out[q.symbol] = Number(Number(q.regularMarketPrice).toFixed(2));
    });
    return out;
  } catch (err) { console.warn("live price fetch failed:", err); return {}; }
}

function freshnessBadge(signal) {
  const cur = livePrices[signal.symbol];
  const er = signal.entry_range;
  const ref = Number(signal.reference_price);
  if (cur == null) return "";
  const drift = ref ? ((cur / ref - 1) * 100).toFixed(1) : null;
  const driftTxt = drift == null ? "" : `（凍結價 ${fmtPrice(ref)} → ${drift >= 0 ? "+" : ""}${drift}%）`;
  if (Array.isArray(er) && er.length === 2 && Number(er[1])) {
    const hi = Number(er[1]), lo = Number(er[0]);
    if (cur > hi) {
      // 凍結當下價格就已在區間之上（例：凍結價 93.10、區間 76.13–82.35），
      // 不是「後來漲過頭」，不能說區間「已過時」。
      const headline = ref > hi
        ? `本卡凍結時價格已在區間之上`
        : `凍結區間已過時`;
      return `<div style="margin:6px 0;padding:7px 9px;background:#fef2f2;border:1px solid #fecaca;border-radius:6px;font-size:12px;color:#b91c1c;">
        ⚠️ <b>${headline}</b>：最新報價 <b>${fmtPrice(cur)}</b> 高於歷史區間上緣 ${fmtPrice(hi)}${driftTxt}。
        舊區間不可作為今日進場依據；請以上方「今日判定」為準。本卡為 ${signal.data_cutoff} 的凍結紀錄，保留供成績驗證用。</div>`;
    }
    if (cur < lo) {
      return `<div style="margin:6px 0;padding:7px 9px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;font-size:12px;color:#1e3a8a;">
        📉 最新報價 <b>${fmtPrice(cur)}</b> 已跌破區間下緣 ${fmtPrice(lo)}${driftTxt}。比凍結時更便宜，但請先確認「失效條件」未被觸發。</div>`;
    }
    // 不可寫「✅ 仍在買進區間」：那個區間是凍結當時的值，而該檔今日可能已被
    // 品質硬篩排除。綠勾＋現在式會讓一張歷史 watch 卡看起來像今天的買進建議。
    return `<div style="margin:6px 0;padding:7px 9px;background:#f8fafc;border:1px solid var(--line);border-radius:6px;font-size:12px;color:#334155;">
      最新報價 <b>${fmtPrice(cur)}</b> 落在本卡凍結時的區間 ${fmtPrice(lo)}–${fmtPrice(hi)} 內${driftTxt}。
      此為與<b>歷史區間</b>的對照，非今日建議——請以上方今日判定為準。</div>`;
  }
  return `<div style="margin:6px 0;font-size:12px;color:var(--muted);">最新報價 ${fmtPrice(cur)}${driftTxt}</div>`;
}

// ---- 我的持股（首頁）----
function parsePositionsRaw(raw) {
  return (raw || "").split(/[,\n]/).map(x => x.trim()).filter(Boolean).map(item => {
    const [symPart, costPart] = item.split("@");
    const [symbol, shares] = symPart.split(":");
    return { symbol: normalizePositionSymbol(symbol), shares: Number(shares || 0), cost: Number(costPart || 0) };
  }).filter(p => isValidSymbol(p.symbol) && Number.isFinite(p.shares) && Number.isFinite(p.cost));
}

function normalizePositionSymbol(value) {
  const symbol = String(value || "").trim().toUpperCase();
  if (!/^\d{4,6}[A-Z]?$/.test(symbol)) return symbol;
  const known = asArray(dailyValueState?.evaluations).find(item => item.symbol?.split(".")[0] === symbol);
  return known?.symbol || symbol;
}

function validatePositionsRaw(raw) {
  if (!String(raw || "").trim()) return [];
  const entries = String(raw).split(/[,\n]/).map(x => x.trim()).filter(Boolean);
  const items = parsePositionsRaw(raw);
  const seen = new Set();
  if (items.length !== entries.length) throw new Error("持股格式有誤，請使用 代號:股數@成本");
  for (const item of items) {
    if (/^\d{4,6}[A-Z]?$/.test(item.symbol)) throw new Error(`${item.symbol} 尚無市場對照，請加 .TW（上市）或 .TWO（上櫃）`);
    if (!(item.shares > 0) || !(item.cost > 0)) throw new Error(`${item.symbol} 股數及成本須大於零`);
    if (seen.has(item.symbol)) throw new Error(`${item.symbol} 重複，請合併股數與加權成本`);
    seen.add(item.symbol);
  }
  return items;
}

async function loadBrokerInventory() {
  const panel = $("brokerPositionPanel"), token = positionSyncToken();
  const generation = ++brokerSyncGeneration;
  if (!panel) return;
  if (brokerInventory) brokerLastReadable = brokerInventory;
  brokerInventory = null;
  renderBrokerAdoptBanner(null);
  if ($("brokerPositionAdopt")) $("brokerPositionAdopt").disabled = true;
  if (!token) {
    panel.textContent = "請先連接私有同步，才可讀取永豐庫存。";
    _heldSet = null;
    renderMyHoldings();
    return;
  }
  panel.textContent = "讀取永豐盤後庫存…";
  try {
    const res = await fetch("/api/broker-positions", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
    if (res.status === 401) { requireOwnerReconnect(token); return; }
    const data = await res.json();
    if (generation !== brokerSyncGeneration || token !== positionSyncToken()) return;
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const hasPositions = Array.isArray(data.positions) && Number.isFinite(Date.parse(data.as_of));
    const stale = data.status !== "ok" || data.storage?.durable !== true || Boolean(data.error) || !hasPositions;
    brokerInventory = stale ? null : data;
    if (hasPositions) brokerLastReadable = data;
    const readable = hasPositions ? data : brokerLastReadable;
    const rows = asArray(readable?.positions);
    const date = readable?.as_of || readable?.fetched_at || "未取得";
    panel.innerHTML = `<p style="font-size:12px;">來源：永豐券商庫存｜${stale ? "上次可讀快照" : "更新"} ${escapeHtml(date)}｜${readable ? `${rows.length} 檔` : "檔數未驗證"}${stale ? "｜庫存讀取未完成，不代表零庫存；舊資料僅供核對，禁止採用" : "｜唯讀，不會自動改寫手動清單"}</p>`
      + (data.error ? `<p style="color:#b91c1c;">庫存讀取未完成：${escapeHtml(data.error)}。行情權限不等於帳務權限，需確認永豐 API 帳務授權。</p>` : "")
      + rows.map(row => `<div style="font-size:12px; padding:3px 0;">${escapeHtml(row.symbol)}｜${Number(row.shares)} 股｜平均成本 ${Number(row.cost).toFixed(2)}</div>`).join("");
    panel.innerHTML += `<p>${brokerPositionsEnabled ? "已啟用永豐庫存合併；手動輸入僅代表其他券商持股。" : "尚未啟用合併，現有手動持股維持原樣。"}</p>`;
    if ($("brokerPositionAdopt")) $("brokerPositionAdopt").disabled = stale;
    renderBrokerAdoptBanner(stale ? null : data);
    _heldSet = null;
    renderMyHoldings();
    if (ledgerSignals.length) renderLedger(document.querySelector(".ledger-filter.active")?.dataset.filter || "all");
    return data;
  } catch (err) {
    if (generation === brokerSyncGeneration && token === positionSyncToken()) {
      panel.textContent = `永豐庫存讀取未完成，不代表零庫存；暫停依其產生操作建議。手動持股未變。（${err.message}）`;
      if (brokerLastReadable) {
        const label = document.createElement("p");
        label.textContent = `上次可讀快照：${brokerLastReadable.as_of || brokerLastReadable.fetched_at || "未提供日期"}；僅供核對，不納入持股分析。`;
        panel.appendChild(label);
        for (const row of asArray(brokerLastReadable.positions)) {
          const item = document.createElement("div");
          item.textContent = `${row.symbol}｜${Number(row.shares)} 股｜平均成本 ${Number(row.cost).toFixed(2)}`;
          panel.appendChild(item);
        }
      }
    }
  }
  finally {
    if (generation !== brokerSyncGeneration || token !== positionSyncToken()) return;
    _heldSet = null;
    renderMyHoldings();
    if (ledgerSignals.length) renderLedger(document.querySelector(".ledger-filter.active")?.dataset.filter || "all");
  }
}

let brokerViewsLoading = null;
function reloadBrokerViews() {
  const token = positionSyncToken();
  if (brokerViewsLoading?.token === token) return brokerViewsLoading.promise;
  const promise = Promise.allSettled([loadBrokerInventory(), loadBrokerLedger(), loadTimingResearch(), loadPortfolioNav()]);
  brokerViewsLoading = {token, promise};
  promise.finally(() => { if (brokerViewsLoading?.promise === promise) brokerViewsLoading = null; });
  return promise;
}

// 永豐庫存已可讀但尚未採用時，把「一次性採用」放到持股區最上方：
// 採用後雲端記住 broker_enabled，之後每次開頁與每日 Email 都自動用最新庫存。
// 刻意不在背景自動採用——手動清單若與永豐重複，直接合併會重複計算股數，需業主確認一次。
function renderBrokerAdoptBanner(inventory) {
  const banner = $("brokerAdoptBanner");
  if (!banner) return;
  if (!inventory || brokerPositionsEnabled) { banner.style.display = "none"; return; }
  const count = asArray(inventory.positions).length;
  banner.style.display = "";
  banner.innerHTML = `<b>偵測到永豐庫存 ${count} 檔（${escapeHtml(inventory.as_of || inventory.fetched_at || "")}）</b>：
    採用一次後，之後開網頁與每日 Email 都會自動使用最新永豐庫存，手動欄只需填其他券商持股。
    <button type="button" id="brokerAdoptQuick" class="primary" style="margin-left:6px;padding:5px 12px;">一鍵採用永豐庫存</button>`;
  $("brokerAdoptQuick")?.addEventListener("click", adoptBrokerInventory);
}

function clearPortfolioNav(message) {
  portfolioNavGeneration++;
  const panel = $("portfolioNavPanel");
  if (panel) panel.textContent = message;
}

function portfolioNavMarkup(doc) {
  const rows = asArray(doc.rows), last = rows.at(-1) || {};
  const accumulating = rows.length < 20;
  const finite = value => typeof value === "number" && Number.isFinite(value);
  const pct = value => finite(value) ? `${value >= 0 ? "+" : ""}${(value * 100).toFixed(2)}%` : "資料不足";
  const money = value => finite(value) ? `${Math.round(value).toLocaleString("zh-TW")} 元` : "資料不足";
  const benchmarkAvailable = doc.benchmark?.total_return_supported === true;
  const series = [
    {key: "cumulative_return", name: "我的持股累積報酬", color: "#1d4ed8", available: true},
    {key: "benchmark_return", name: "0050 同期含息報酬", color: "#0f766e", available: benchmarkAvailable},
    {key: "cashflow_benchmark_return", name: "同金流買 0050 投入資本損益率（非時間加權）", color: "#b45309", available: benchmarkAvailable},
  ];
  const period = rows.length ? `${rows[0].date || "—"} ～ ${last.date || "—"}` : "尚無成功快照";
  const returnPeriod = last.return_start && finite(last.cumulative_return) ? `${last.return_start} ～ ${last.date || "—"}` : "資料不足";
  const resetCount = rows.filter(row => row.return_status === "reset_base").length;
  const incomplete = rows.some(row => !finite(row.cumulative_return)) || (last.return_start && last.return_start !== rows[0]?.date);
  const stats = [
    ["紀錄期間", period],
    ["本段報酬計算期間", returnPeriod],
    ...series.map(item => [item.name, accumulating ? "累積中" : item.available ? pct(last[item.key]) : "資料不足"]),
    ["同金流買 0050 模擬市值", benchmarkAvailable ? money(last.cashflow_benchmark_value) : "資料不足"],
    ["持股市值", money(last.market_value)], ["持股成本", money(last.total_cost)],
  ];
  let markup = `<dl class="portfolio-nav-stats">${stats.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>`;
  if (doc.scope) markup += `<p class="portfolio-nav-help">資料範圍：${escapeHtml(doc.scope)}</p>`;
  markup += `<p class="portfolio-nav-help">涵蓋起始日：${escapeHtml(doc.coverage_start || "尚未建立")} · 最後成功：${escapeHtml(doc.last_success_at || "尚無紀錄")}</p>`;
  if (resetCount || incomplete) markup += `<p class="portfolio-nav-notice">報酬涵蓋不完整${resetCount ? `，已重新起算 ${resetCount} 次` : ""}。摘要只列目前有效區段；曲線各段從各自基準日歸零，斷線前後不可串接成全期間報酬。</p>`;
  const lotGap = Number(last.lot_reconciliation?.unreconciled);
  if (Number.isFinite(lotGap) && lotGap > 0) markup += `<p class="portfolio-nav-help">有 ${lotGap} 檔的買進批次明細與庫存對不上：市值仍以券商庫存股數計算，不受影響；這些標的若當日有買賣，當日報酬會留空並重新起算。</p>`;
  if (doc.contains_provisional) markup += `<p class="portfolio-nav-notice">含暫定價格，尚待當日收盤價確認；請勿據此判定績效。</p>`;
  if (doc.last_attempt?.error_code || doc.last_attempt?.ok === false || doc.last_attempt?.status === "failed") markup += `<p class="portfolio-nav-notice">最近一次更新未成功，以上保留最後成功紀錄。</p>`;
  if (accumulating) {
    markup += `<p class="portfolio-nav-pending">累積中，目前 ${rows.length} 天。累積滿 20 個交易日後，才顯示報酬曲線。</p>`;
  } else {
    const values = series.flatMap(item => item.available ? rows.map(row => row[item.key]).filter(finite) : []);
    if (!values.length) {
      markup += `<p class="portfolio-nav-pending">報酬資料不足，暫不繪製曲線；市值紀錄仍持續保存。</p>`;
    } else {
      const low = Math.min(0, ...values), high = Math.max(0, ...values), span = high - low || 0.02;
      const minimum = low - span * 0.08, maximum = high + span * 0.08;
      const x = index => 8 + index / (rows.length - 1) * 584;
      const y = value => 212 - (value - minimum) / (maximum - minimum) * 204;
      const paths = series.map(item => {
        if (!item.available) return "";
        let active = false;
        const path = rows.map((row, index) => {
          if (row.return_status === "reset_base") active = false;
          if (!finite(row[item.key])) { active = false; return ""; }
          const command = active ? "L" : "M";
          active = true;
          return `${command}${x(index).toFixed(2)},${y(row[item.key]).toFixed(2)}`;
        }).join(" ");
        return `<path d="${path}" fill="none" stroke="${item.color}" stroke-width="2.5" vector-effect="non-scaling-stroke"/>`;
      }).join("");
      markup += `<div class="portfolio-nav-legend">${series.map(item => `<span><i style="background:${item.color}"></i>${escapeHtml(item.name)}${!item.available || !rows.some(row => finite(row[item.key])) ? "（資料不足）" : ""}</span>`).join("")}</div>`;
      markup += `<div class="portfolio-nav-chart"><div class="portfolio-nav-scale"><span>${pct(maximum)}</span><span>${pct(minimum)}</span></div><svg viewBox="0 0 600 220" role="img" aria-label="持股與 0050 分段報酬曲線；同金流線為投入資本損益率。缺漏與重新起算時保留斷線"><line x1="8" x2="592" y1="${y(0).toFixed(2)}" y2="${y(0).toFixed(2)}" stroke="#cbd5e1" stroke-dasharray="5 5"/>${paths}</svg></div>`;
      markup += `<div class="portfolio-nav-dates"><span>${escapeHtml(rows[0].date || "")}</span><span>${escapeHtml(last.date || "")}</span></div>`;
    }
  }
  if (doc.benchmark?.reason) markup += `<p class="portfolio-nav-help">0050 口徑：${escapeHtml(doc.benchmark.reason)}</p>`;
  markup += `<p class="portfolio-nav-help">同金流線＝（模擬市值＋本段累計賣出領回）÷（期初市值＋本段累計買進投入）− 1，為含領回金額的投入資本損益率，與前兩條時間加權報酬不同，不可直接當成超額報酬。</p>`;
  if (doc.benchmark?.cashflow_basis) markup += `<p class="portfolio-nav-help">模擬假設：${escapeHtml(doc.benchmark.cashflow_basis)}</p>`;
  markup += `<p class="portfolio-nav-help">每日報酬扣除當日買賣金流並計入已確認除息；缺資料或市值歸零時保留斷點，重新起算。未以今日持股回推歷史市值。三條線只在同期間、同含息口徑可驗證時比較。</p>`;
  return markup;
}

async function loadPortfolioNav() {
  const panel = $("portfolioNavPanel"), token = positionSyncToken();
  if (!panel) return;
  const generation = ++portfolioNavGeneration;
  if (!token) { panel.textContent = "請先使用上方的裝置配對連接，再讀取私有紀錄。"; return; }
  panel.textContent = "正在讀取已保存的私有淨值紀錄…";
  try {
    const response = await fetch("/api/portfolio-nav", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
    if (generation !== portfolioNavGeneration || token !== positionSyncToken()) return;
    if (response.status === 401) { requireOwnerReconnect(token); return; }
    const doc = await readJson(response);
    if (generation !== portfolioNavGeneration || token !== positionSyncToken()) return;
    panel.innerHTML = portfolioNavMarkup(doc);
  } catch (error) {
    if (generation !== portfolioNavGeneration || token !== positionSyncToken()) return;
    panel.textContent = "淨值紀錄讀取失敗；請稍後重讀已保存紀錄。";
  }
}

// 已實現損益（永豐 list_profit_loss，近一年）＋賣出前一個交易日系統的判定，用來對照實際操作。
async function loadBrokerLedger() {
  const panel = $("brokerLedgerPanel");
  const token = positionSyncToken();
  if (!panel) return;
  if (!token) { panel.textContent = "輸入私有同步密鑰後可查看。"; return; }
  panel.textContent = "讀取中…";
  try {
    const res = await fetch("/api/broker-ledger", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
    if (token !== positionSyncToken()) return;
    if (res.status === 401) { requireOwnerReconnect(token); panel.textContent = "連接已失效，請重新連接。"; return; }
    const d = await readJson(res);
    if (token !== positionSyncToken()) return;
    const trades = asArray(d.trades);
    const money = v => v == null ? "—" : `${Number(v) >= 0 ? "+" : ""}${Math.round(Number(v)).toLocaleString()}`;
    const pct = v => v == null ? "—" : `${Number(v) >= 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
    const color = v => v == null ? "inherit" : Number(v) >= 0 ? "#137333" : "#c5221f";
    const total = d.total || {};
    panel.innerHTML = !trades.length
      ? `<p>${d.realized_as_of ? `近一年（${escapeHtml(asArray(d.range).join("～"))}）沒有已實現交易。` : "尚未取得；下次盤後或按「讀取最新庫存」後產生。"}</p>`
      : `<p>${escapeHtml(asArray(d.range).join("～"))}｜共 ${trades.length} 筆｜已實現損益合計 <b style="color:${color(total.pnl)};">${money(total.pnl)}</b> 元`
        + `${total.return_pct != null ? `（${pct(total.return_pct)}）` : ""}｜更新 ${escapeHtml(String(d.realized_as_of || "").slice(0, 16).replace("T", " "))}</p>`
        + `<div style="overflow:auto;"><table><thead><tr><th>賣出日</th><th>代號</th><th>股數</th><th>價格</th><th>損益（元）</th><th>報酬率</th><th>賣出前一日系統判定</th></tr></thead><tbody>`
        + trades.map(t => `<tr><td>${escapeHtml(t.date || "—")}</td><td>${escapeHtml(t.symbol)}</td><td>${t.shares == null ? "—" : Number(t.shares).toLocaleString()}</td>`
          + `<td>${t.price == null ? "—" : Number(t.price).toFixed(2)}</td><td style="color:${color(t.pnl)};">${money(t.pnl)}</td><td>${pct(t.return_pct)}</td>`
          + `<td>${t.system_decision_before ? `${escapeHtml(t.system_decision_before)}<span style="color:var(--muted);">（${escapeHtml(t.system_basis_date || "")}）</span>` : `<span style="color:var(--muted);">無當日紀錄</span>`}</td></tr>`).join("")
        + `</tbody></table></div><p style="color:var(--muted);">系統判定欄是賣出前一個交易日盤後網站顯示的判定，用來對照你的實際操作；不是事後評分。每日歷史自 2026-09 起才有，較早的交易顯示「無當日紀錄」。</p>`;
  } catch (err) { panel.textContent = `讀取失敗：${err.message}`; }
}

const TIMING_LEVEL_LABEL = {ma20: "跌破 20 日均線", ma60: "跌破 60 日均線", atr_trailing: "ATR 移動停損"};

async function loadTimingResearch() {
  const panel = $("timingResearchPanel");
  const token = positionSyncToken();
  if (!panel) return;
  if (!token) { panel.textContent = "輸入私有同步密鑰後可查看。"; return; }
  panel.textContent = "讀取中…";
  try {
    const res = await fetch("/api/timing-research", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
    if (token !== positionSyncToken()) return;
    if (res.status === 401) { requireOwnerReconnect(token); panel.textContent = "連接已失效，請重新連接。"; return; }
    if (res.status === 404) { panel.textContent = "尚未產生；盤後批次或按「讀取最新庫存」後產生。"; return; }
    const d = await readJson(res);
    if (token !== positionSyncToken()) return;
    const n = v => v == null ? "—" : Number(v).toFixed(2);
    const s = x => x && x.n ? `${n(x.mean)}%（中位 ${n(x.median)}%，${x.n} 次）` : "—";
    const fb = Object.entries(d.false_breaks || {}).map(([key, v]) => `<tr><td>${escapeHtml(TIMING_LEVEL_LABEL[key] || key)}</td><td>${v.events}</td>`
      + `<td><b>${v.recovered_share_pct == null ? "—" : v.recovered_share_pct + "%"}</b></td><td>${s(v.recovered_edge_pct)}</td><td>${s(v.confirmed_edge_pct)}</td>`
      + `<td>${s(v.recovered_fwd5_pct)}</td><td>${s(v.confirmed_fwd5_pct)}</td></tr>`).join("");
    const ex = d.execution || {};
    const fills = asArray(ex.fills).slice(0, 12).map(f => `<tr><td>${escapeHtml(f.date)}</td><td>${escapeHtml(f.symbol)}</td><td>${n(f.price)}</td><td>${n(f.vwap)}</td>`
      + `<td style="color:${f.vs_vwap_pct > 0 ? "#c5221f" : "#137333"};">${f.vs_vwap_pct > 0 ? "+" : ""}${n(f.vs_vwap_pct)}%</td><td>${f.range_position == null ? "—" : Math.round(f.range_position * 100) + "%"}</td></tr>`).join("");
    panel.innerHTML = `<p>${d.symbols} 檔關注標的、${d.sessions} 個交易日｜更新 ${escapeHtml(String(d.generated_at || "").slice(0, 16).replace("T", " "))}</p>`
      + `<h4 style="margin:8px 0 4px;">1. 盤中跌破後，收盤站回的比例</h4>`
      + (fb ? `<div style="overflow:auto;"><table><thead><tr><th>觸發價</th><th>新跌破次數</th><th>收盤站回</th><th>站回時：盤中賣出少賺</th><th>確認時：等收盤多賠</th><th>站回後 5 日報酬</th><th>確認後 5 日報酬</th></tr></thead><tbody>${fb}</tbody></table></div>`
        : "<p>樣本不足。</p>")
      + `<h4 style="margin:10px 0 4px;">2. 你的成交價 vs 當日成交量加權均價</h4>`
      + `<p>平均 ${s(ex.fills_vs_vwap_pct)}｜高於均價的比例 ${ex.fills_above_vwap_share_pct == null ? "—" : ex.fills_above_vwap_share_pct + "%"}｜在當日高低區間的位置 ${ex.fills_range_position?.mean == null ? "—" : Math.round(ex.fills_range_position.mean * 100) + "%"}（0%＝最低、100%＝最高）</p>`
      + (fills ? `<div style="overflow:auto;"><table><thead><tr><th>日期</th><th>代號</th><th>成交價</th><th>當日均價</th><th>相對均價</th><th>區間位置</th></tr></thead><tbody>${fills}</tbody></table></div>` : "")
      + (asArray(ex.excluded_out_of_range).length ? `<p style="color:#b45309;">另有 ${asArray(ex.excluded_out_of_range).length} 筆不在當日高低區間內，已排除：${escapeHtml(ex.excluded_note || "")}</p>` : "")
      + `<p>時段成本（關注清單全部交易日）：開盤 15 分鐘均價相對全日 ${s(ex.session_first15_vs_day_pct)}；收盤前 30 分鐘 ${s(ex.session_last30_vs_day_pct)}。</p>`
      + `<p style="color:var(--muted);">${escapeHtml(d.method || "")}<br>${escapeHtml(d.caveat || "")}</p>`;
  } catch (err) { panel.textContent = `讀取失敗：${err.message}`; }
}

async function adoptBrokerInventory() {
  if (!brokerInventory) return;
  if (brokerPositionsEnabled) {
    $("brokerPositionPanel").textContent = "永豐合併已啟用；最新庫存已套用，其他券商手動持股不變。";
    return;
  }
  const broker = asArray(brokerInventory.positions);
  const manual = validatePositionsRaw($("homePositionInput")?.value || "");
  const codes = new Set(broker.map(p => p.symbol));
  const overlaps = manual.filter(p => codes.has(p.symbol));
  const message = overlaps.length
    ? `有 ${overlaps.length} 檔代號重複：將以永豐股數／成本取代同代號手動紀錄，其他代號保留。若同代號也在其他券商持有，請取消並先核對合計股數。確認採用？`
    : "採用永豐庫存並保留所有其他券商手動標的？";
  if (!window.confirm(message)) return;
  const others = manual.filter(p => !codes.has(p.symbol));
  const saved = await saveCloudPositions(others, true);
  if (saved) {
    applyCloudPositions(others, true);
    renderBrokerAdoptBanner(null);
  }
}

function effectiveHoldings() {
  const manual = parsePositionsRaw(browserStore.getItem(POSITION_STORAGE_KEY) || "");
  if (!brokerPositionsEnabled || !brokerInventory) return manual;
  const sums = new Map();
  for (const row of [...manual, ...asArray(brokerInventory.positions)]) {
    const previous = sums.get(row.symbol) || {shares: 0, amount: 0};
    previous.shares += Number(row.shares);
    previous.amount += Number(row.shares) * Number(row.cost);
    sums.set(row.symbol, previous);
  }
  return [...sums].map(([symbol, total]) => ({symbol, shares: total.shares, cost: total.amount / total.shares}));
}

async function renderMyHoldings() {
  const panel = $("myHoldingsPanel");
  const status = $("myHoldingsStatus");
  if (!panel) return;
  const requestVersion = ++holdingsRenderVersion;
  loadExitProgressHistory(requestVersion);
  // 庫存或行情重畫不能把使用者正在清空／修改的手動草稿填回舊值。
  // 初次還原只在 bundle 完成初始化時執行一次。
  const pos = effectiveHoldings();
  renderKlineQuickPicks(pos);
  if (brokerPositionsEnabled && !brokerInventory) {
    if (status) status.textContent = "永豐庫存未驗證";
    panel.textContent = "永豐庫存讀取未完成，不代表零庫存；暫停依其產生操作建議。其他券商手動持股仍保留。";
    if (brokerLastReadable) {
      const last = document.createElement("p");
      last.textContent = `上次可讀快照：${brokerLastReadable.as_of || brokerLastReadable.fetched_at || "未提供日期"}；舊數量可於「永豐真實庫存核對」查看，不納入本次分析。`;
      panel.appendChild(last);
    }
    return;
  }
  if (!pos.length) {
    if (status) status.textContent = brokerPositionsEnabled && !brokerInventory ? "永豐庫存未驗證" : "尚未輸入";
    panel.innerHTML = `<p style="color:var(--muted); font-size:13px;">輸入持股後，這裡會顯示每檔損益、持股建議與可稽核的 Exit Score 獲利保護提醒。</p>`;
    return;
  }
  if (status) status.textContent = `${pos.length} 檔 · ${brokerPositionsEnabled ? brokerInventory ? "永豐＋其他券商" : "永豐庫存未驗證，僅列手動持股" : "手動清單"}`;
  panel.innerHTML = `<p style="color:var(--muted); font-size:13px;">分析中…</p>`;
  let valueActions = {};
  let sellTiming = {};
  // 兩支端點併行：賣出時機要抓即時報價與日線 OHLC，不應拖慢持股損益顯示。
  // 帶同步密鑰時，伺服器才會用永豐逐筆買進日（私人資料）計算「買進後最高價」停損。
  const syncToken = positionSyncToken();
  const postPositions = (url) => fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(syncToken ? { Authorization: `Bearer ${syncToken}` } : {}) },
    body: JSON.stringify({ positions: pos })
  }).then(readJson);
  const [portfolioResult, timingResult] = await Promise.allSettled([
    postPositions("/api/value-portfolio"),
    postPositions("/api/sell-timing"),
  ]);
  if (requestVersion !== holdingsRenderVersion || syncToken !== positionSyncToken()) return;
  if (portfolioResult.status === "fulfilled") {
    asArray(portfolioResult.value.actions).forEach(a => { valueActions[a.symbol] = a; });
  } else {
    console.warn("value portfolio failed:", portfolioResult.reason);
  }
  if (timingResult.status === "fulfilled") {
    asArray(timingResult.value.items).forEach(i => { sellTiming[i.symbol] = i.timing; });
  } else {
    console.warn("sell timing failed:", timingResult.reason);
  }

  const bySym = {};
  asArray(ledgerSignals).forEach(s => {
    if (s.agent_id === "claude-value" || s.agent_id === "claude-etf-subtrack") bySym[s.symbol] = s;
  });

  panel.innerHTML = pos.map(p => {
    const va = valueActions[p.symbol];
    const sig = bySym[p.symbol];
    const price = va && va.price != null ? Number(va.price) : null;
    const gain = (price && p.cost) ? price / p.cost - 1 : null;
    const gcls = gain === null ? "var(--muted)" : gain >= 0 ? "#137333" : "#c5221f";
    const gtxt = gain === null ? "—" : `${gain >= 0 ? "+" : ""}${(gain * 100).toFixed(2)}%`;
    const value = (price && p.shares) ? Math.round(price * p.shares).toLocaleString() : "—";
    // 沒有今日判定時，**不可**退回用凍結卡產生建議：那是歷史紀錄，
    // 拿它配今日價格會說出過時的現在式指令（3045 台灣大即為實例）。
    const advice = va
      ? `👉 <b>${escapeHtml(va.action)}</b>${asArray(va.reasons).length ? `：${escapeHtml(asArray(va.reasons).join("；"))}` : ""}`
      : sig
        ? `👉 今日無最新判定；帳本有 ${escapeHtml(sig.data_cutoff || "")} 的凍結卡（${escapeHtml(sig.action || "—")}），<b>僅供績效追蹤，不可作為現在的進出依據</b>。`
        : `👉 此標的不在價值引擎追蹤清單中，資料不足，請人工檢查。`;
    const sigLine = va && va.value_state
      ? `<span class="pill" style="font-size:11px;">每日價值：${(va.value_state.action || "").toUpperCase()}</span>`
      : sig ? `<span class="pill" style="font-size:11px;">凍結卡：${(sig.action || "").toUpperCase()}</span>`
      : `<span class="pill" style="font-size:11px; color:var(--muted);">未納入價值分析</span>`;
    const ex = va && va.exit_engine;
    const exitColor = !ex || ex.executable === false ? "#64748b" : ex.status === "exit" || ex.status === "take_profit" ? "#b91c1c"
      : ex.fundamental_assessment?.status === "pause_new" ? "#b45309"
      : String(ex.status || "").startsWith("trim") ? "#c2410c" : ex.status === "watch_profit" ? "#b45309" : "#137333";
    const exitReasons = ex ? Object.values(ex.reasons || {}).flat().filter(Boolean).slice(0, 3) : [];
    const exitPanel = ex ? `<div style="font-size:12px;background:#f8fafc;border:1px solid var(--line);border-radius:6px;padding:8px 9px;margin-top:7px;line-height:1.55;">
      <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <b style="color:${exitColor};">${ex.executable === false ? "判定暫停" : "Exit Score"} ${ex.executable === false ? "" : Number(ex.score || 0).toFixed(1) + "/100 · "}${escapeHtml(ex.label || "—")}</b>
        <span style="color:var(--muted);">資料覆蓋 ${Number(ex.coverage || 0)}/100 · shadow</span>
      </div>
      <div style="color:#475569;margin-top:3px;">估值 ${Number(ex.components?.valuation || 0)}/30｜基本面 ${Number(ex.components?.fundamentals || 0)}/30｜趨勢 ${Number(ex.components?.momentum || 0)}/20｜盈餘品質 ${Number(ex.components?.accounting_quality || 0)}/10｜部位 ${Number(ex.components?.position_risk || 0)}/10</div>
      ${exitReasons.length ? `<div style="color:var(--muted);margin-top:3px;">依據：${escapeHtml(exitReasons.join("；"))}</div>` : ""}
    </div>` : "";
    const timingPanel = renderSellTiming(sellTiming[p.symbol]) + renderExitProgressControls(p.symbol, sellTiming[p.symbol]);
    return `<article class="candidate" style="margin-bottom:10px;">
      <strong style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
        <span>${escapeHtml(p.symbol)} ${sig && sig.name ? escapeHtml(sig.name) : ""} ${sigLine}${regBadge(p.symbol)}</span>
        <span style="color:${gcls}">${gtxt}</span>
      </strong>
      <p style="font-size:13px; margin:6px 0;">
        成本 ${p.cost || "—"}｜現價 ${price ?? "—"}｜${p.shares || 0} 股｜市值約 ${value} 元
        ${va ? `｜持股判斷：<b>${escapeHtml(va.action || "—")}</b>` : ""}
      </p>
      <div style="font-size:12.5px; background:#eff6ff; border:1px solid #bfdbfe; border-radius:6px; padding:7px 9px; color:#1e3a8a;">${advice}</div>
      ${exitPanel}
      ${timingPanel}
      ${klineChartBlock(p.symbol, "holdings")}
    </article>`;
  }).join("");
  panel.onclick = handleExitProgressClick;
  lastHoldingValues = pos.map(p => ({symbol: p.symbol, shares: Number(p.shares),
    price: valueActions[p.symbol]?.price != null ? Number(valueActions[p.symbol].price) : null}));
  renderPlanAnalysis();
  renderLookthrough();
  renderDividends();
  // ETF 研究室是另一頁，只帶代號與股數過去做標註。
  browserStore.setItem("investment_strategy_held_codes", JSON.stringify(Object.fromEntries(heldByCode())));
}

function renderExitProgressControls(symbol, timing) {
  if (!timing || !positionSyncToken()) return "";
  const p = timing.exit_progress || {};
  const done = asArray(p.completed_stages);
  const step = asArray(timing.plan)[0];
  const report = timing.completion_report;
  const nextStage = Number(report?.stage || step?.stage || done.length + 1);
  const button = (action, label, disabled = false) => `<button type="button" data-exit-action="${action}" data-exit-symbol="${escapeHtml(symbol)}" data-exit-version="${Number(p.version || 0)}" data-exit-plan="${escapeHtml(p.plan_id || "")}" data-exit-stage="${nextStage}" ${disabled ? "disabled" : ""}>${label}</button>`;
  if (!p.plan_id) return timing.executable && step
    ? `<div style="font-size:12px;margin-top:7px;">${button("start", "儲存此分批計畫")} 價位固定，完成批次會保留；只記錄，不下單。<span data-exit-feedback></span></div>` : "";
  const terminal = ["completed", "cancelled", "expired"].includes(p.status);
  const labels = {active: "追蹤中", completed: "已完成", cancelled: "已取消", expired: "已到期", suspended: "資料不足，暫停", position_changed: "股數變更，待核對", completion_pending: "股數符合已執行，待本人回報", needs_review: "論點失效，原計畫待重建"};
  const completion = done.map(row => `第 ${Number(row.stage)} 批已回報完成（${escapeHtml(String(row.completed_at || "").slice(0, 10))}）`).join("；");
  return `<div style="font-size:12px;line-height:1.7;padding:7px;margin-top:7px;border:1px solid var(--line);border-radius:5px;">
    <b>出場紀錄：${escapeHtml(labels[p.status] || p.status)}</b><br>
    原始 ${Number(p.original_shares).toLocaleString()} 股｜已完成 ${(Number(p.completed_fraction || 0) * 100).toFixed(0)}%｜計畫剩餘 ${(Number(p.remaining_fraction || 0) * 100).toFixed(0)}%<br>
    建立依據 ${escapeHtml(p.basis_date || "—")}｜有效至 ${escapeHtml(String(p.expires_at || "").slice(0, 10))}；比例均以建立時原始股數計算。${completion ? `<br>${completion}` : ""}<br>
    ${terminal ? (timing.fresh_plan_available ? button("start", "重新評估並建立新計畫") : "須取得完整新分析，才能明確重建計畫。")
      : button("complete", `本人已實際完成第 ${nextStage} 批`, !report && (!timing.executable || !(step?.confirmed_break || timing.urgency === "immediate" && step?.trigger === "thesis_broken"))) + " " + button("cancel", "取消此計畫")}
    ${report ? `<div style="color:#475569;">${escapeHtml(report.note || "股數符合本批執行後數量；送出後仍由伺服器核對原計畫及最新資料。")}</div>` : ""}
    <div style="color:var(--muted);">完成僅為本人回報，不代表券商成交驗證。完成後請更新持股股數。計畫保存在私人資料庫；取消保留紀錄及既有版本歷史。</div><span data-exit-feedback></span>
  </div>`;
}

async function handleExitProgressClick(event) {
  const button = event.target.closest?.("[data-exit-action]");
  if (!button) return;
  const token = positionSyncToken();
  if (!token) return;
  const {exitAction: action, exitSymbol: symbol, exitPlan: plan_id} = button.dataset;
  const stage = Number(button.dataset.exitStage);
  const messages = {start: "儲存此計畫的價位、原始股數與七日有效期限？只記錄，不會下單。", complete: `確認你已在券商實際完成第 ${stage} 批？這會記錄本人回報，不會下單。`, cancel: "取消此計畫並保留取消紀錄？"};
  if (!window.confirm(messages[action] || "確認更新出場紀錄？")) return;
  button.disabled = true;
  const feedback = button.parentElement.querySelector("[data-exit-feedback]");
  if (feedback) feedback.textContent = "儲存中…";
  try {
    const body = {action, symbol, version: Number(button.dataset.exitVersion)};
    if (action !== "start") body.plan_id = plan_id;
    if (action === "complete") Object.assign(body, {stage, confirmed: true});
    const response = await fetch("/api/exit-progress", {method: "POST", headers: {"Content-Type": "application/json", Authorization: `Bearer ${token}`}, body: JSON.stringify(body)});
    if (token !== positionSyncToken()) return;
    if (response.status === 401) { requireOwnerReconnect(token); throw new Error("連接已失效，請重新連接"); }
    if (response.status === 409) {
      await renderMyHoldings();
      if (token === positionSyncToken() && $("myHoldingsStatus")) $("myHoldingsStatus").textContent = "出場紀錄已有較新版，已重新讀取；請核對後再操作。";
      return;
    }
    const data = await readJson(response);
    if (!data.storage?.durable) throw new Error("尚未確認持久化，請重新讀取紀錄");
    await renderMyHoldings();
  } catch (err) {
    if (token !== positionSyncToken()) return;
    if (feedback) feedback.textContent = `未完成：${err.message}`;
    button.disabled = false;
  }
}

async function loadExitProgressHistory(requestVersion) {
  const panel = $("myExitHistoryPanel"), token = positionSyncToken();
  if (!panel) return;
  panel.textContent = "";
  if (!token) return;
  try {
    const response = await fetch("/api/exit-progress", {headers: {Authorization: `Bearer ${token}`}, cache: "no-store"});
    if (requestVersion !== holdingsRenderVersion || token !== positionSyncToken()) return;
    if (response.status === 401) { requireOwnerReconnect(token); return; }
    const data = await readJson(response);
    if (requestVersion !== holdingsRenderVersion || token !== positionSyncToken()) return;
    const plans = Object.values(data.plans || {});
    if (!plans.length) return;
    panel.innerHTML = `<details><summary>私人出場紀錄（${plans.length} 檔，含已退出持股）</summary><p>僅供本人追蹤；完成狀態是本人回報，並非券商成交證明。</p>`
      + plans.map(p => {
        const report = data.completion_reports?.[p.symbol];
        const count = asArray(p.completed_stages).length;
        const done = asArray(p.stages).slice(0, count).reduce((sum, row) => sum + Number(row.fraction || 0), 0);
        const total = asArray(p.stages).reduce((sum, row) => sum + Number(row.fraction || 0), 0);
        const controls = report ? renderExitProgressControls(p.symbol, {executable: false, plan: [], completion_report: report,
          exit_progress: {...p, version: data.version, status: "completion_pending", completed_fraction: done, remaining_fraction: Math.max(0, total - done)}}) : "";
        return `<div style="padding:5px 0;">${escapeHtml(p.symbol)}｜${escapeHtml(({active: "追蹤中", completed: "已完成", cancelled: "已取消"})[p.status] || p.status)}｜已完成 ${count}/${asArray(p.stages).length} 批｜原始 ${Number(p.original_shares).toLocaleString()} 股｜有效至 ${escapeHtml(String(p.expires_at || "").slice(0, 10))}${controls}</div>`;
      }).join("") + "</details>";
    panel.onclick = handleExitProgressClick;
  } catch (_) {
    if (requestVersion === holdingsRenderVersion && token === positionSyncToken()) panel.textContent = "私人出場紀錄暫時無法讀取。";
  }
}

// ---- 賣出時機 ----
// Exit Engine 回答「賣多少」，這裡回答「什麼價位、什麼時候」。
// 盤中穿價與收盤跌破必須在畫面上就分得出來，否則使用者會被日內雜訊掃出場。
const TIMING_STYLE = {
  immediate:   { color: "#b91c1c", bg: "#fef2f2", line: "#fecaca", icon: "🔴" },
  act:         { color: "#c2410c", bg: "#fff7ed", line: "#fed7aa", icon: "🟠" },
  review:      { color: "#b45309", bg: "#fffbeb", line: "#fde68a", icon: "🟡" },
  watch_close: { color: "#b45309", bg: "#fffbeb", line: "#fde68a", icon: "🟡" },
  prepare:     { color: "#a16207", bg: "#fefce8", line: "#fef08a", icon: "🟡" },
  hold:        { color: "#137333", bg: "#f0fdf4", line: "#bbf7d0", icon: "🟢" },
  advisory:    { color: "#475569", bg: "#f8fafc", line: "#e2e8f0", icon: "⚪" },
};
const LEVEL_STATE_ICON = {
  confirmed_break: "🔴", intraday_break: "🟠", approaching: "🟡", safe: "⚪",
};

// 量價證據（永豐 Shioaji 盤後快照）：回答「這次跌破可不可信」。
// 只呈現成色，不改變觸發價與比例——觸發規則仍是單一決策鏈。
const CONFIRM_STYLE = {
  strong:    { color: "#b91c1c", icon: "⚠️" },
  normal:    { color: "#b45309", icon: "◐" },
  weak:      { color: "#0f766e", icon: "◌" },
  resilient: { color: "#137333", icon: "✓" },
};

function renderConfirmation(c) {
  if (!c) return "";
  const style = CONFIRM_STYLE[c.quality] || CONFIRM_STYLE.normal;
  const bits = [
    c.vwap != null ? `當日均價 ${Number(c.vwap).toFixed(2)}` : null,
    c.close_vs_vwap_pct != null
      ? `收盤 ${Number(c.close_vs_vwap_pct) >= 0 ? "+" : ""}${Number(c.close_vs_vwap_pct).toFixed(2)}%` : null,
    c.volume_ratio != null ? `量比 ${Number(c.volume_ratio).toFixed(2)}` : null,
    c.tick_pressure ? `內外盤 ${c.tick_pressure === "sell" ? "偏賣" : "偏買"}` : null,
  ].filter(Boolean).join("｜");
  return `<div style="margin-top:5px;padding:5px 7px;background:rgba(255,255,255,0.65);border-radius:5px;">
    <b style="color:${style.color};">${style.icon} 量價證據：${escapeHtml(c.note || "")}</b>
    ${bits ? `<div style="color:#475569;margin-top:2px;">${bits}</div>` : ""}
    <div style="color:var(--muted);font-size:11.5px;margin-top:2px;">
      ${escapeHtml(c.trade_date || "")} ${escapeHtml(c.source || "")}．僅評估跌破成色，不改變觸發價與減碼比例
    </div>
  </div>`;
}

function renderSellTiming(t) {
  if (!t) return "";
  const holding = t.holding ? `<div style="font-size:12px;color:#334155;margin:6px 0 0;">📅 持有 ${Number(t.holding.holding_days)} 天｜最早買進 ${escapeHtml(t.holding.first_buy_date || "—")}`
    + `${t.holding.lot_count > 1 ? `｜共 ${Number(t.holding.lot_count)} 筆，最近 ${escapeHtml(t.holding.last_buy_date || "—")}` : ""}（永豐逐筆紀錄）</div>` : "";
  const style = TIMING_STYLE[t.urgency] || TIMING_STYLE.advisory;
  const priceLine = [
    t.live_price != null ? `參考價 ${Number(t.live_price).toFixed(2)}` : null,
    t.price_basis ? escapeHtml(t.price_basis) : null,
    t.last_close != null ? `前收 ${Number(t.last_close).toFixed(2)}（${escapeHtml(t.last_close_date || "—")}）` : null,
    t.atr14 != null ? `ATR14 ${Number(t.atr14).toFixed(2)}` : null,
  ].filter(Boolean).join("｜");

  const levels = asArray(t.levels).map(lv => {
    const icon = LEVEL_STATE_ICON[lv.state] || "⚪";
    const dist = lv.distance_pct != null
      ? `<span style="color:var(--muted);">（距 ${lv.distance_pct > 0 ? "+" : ""}${Number(lv.distance_pct).toFixed(1)}%）</span>` : "";
    return `<div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:2px 0;">
      <span>${icon} ${escapeHtml(lv.label)} <b>${Number(lv.price).toFixed(2)}</b> ${dist}</span>
      <span style="color:var(--muted);">${escapeHtml(lv.state_note || "")}</span>
    </div>`;
  }).join("");

  const plan = asArray(t.plan).map(step =>
    `<div style="padding:2px 0;">第 ${step.stage} 批：${step.trigger === "thesis_broken" ? `人工核對「${escapeHtml(step.label)}」` : `<b>${Number(step.price).toFixed(2)}</b> 元收盤跌破「${escapeHtml(step.label)}」`} → 減碼${step.fraction_basis === "original_plan_shares" ? "原始部位 " : " "}${(Number(step.fraction) * 100).toFixed(0)}%${step.target_shares != null ? `（${Number(step.target_shares).toLocaleString()} 股，實際交易單位另核對）` : ""}</div>`
  ).join("");

  return holding + `<div style="font-size:12px;background:${style.bg};border:1px solid ${style.line};border-radius:6px;padding:8px 9px;margin-top:7px;line-height:1.55;">
    <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <b style="color:${style.color};">${style.icon} 賣出時機：${escapeHtml(t.headline || "—")}</b>
      <span style="color:var(--muted);">${t.market_open ? "盤中" : "非盤中"} · shadow</span>
    </div>
    ${priceLine ? `<div style="color:#475569;margin-top:3px;">${priceLine}</div>` : ""}
    ${t.basis_mismatch ? `<div style="margin-top:4px;padding:4px 6px;background:#fffbeb;border:1px solid #fde68a;border-radius:4px;color:#92400e;">⚠️ ${escapeHtml(t.basis_note || "")}</div>` : ""}
    ${renderConfirmation(t.confirmation)}
    ${levels ? `<div style="margin-top:5px;">${levels}</div>` : ""}
    ${plan ? `<div style="margin-top:5px;border-top:1px dashed ${style.line};padding-top:5px;"><b style="color:${style.color};">分批出場計畫</b>${plan}</div>` : ""}
    <div style="color:var(--muted);margin-top:5px;font-size:11.5px;">${escapeHtml(t.confirm_rule || "")}${t.anchor_note ? ` ${escapeHtml(t.anchor_note)}` : ""}</div>
  </div>`;
}

// ---- 成績回顧（復盤）----
// 離群值防護：凍結時若寫入錯誤參考價（實際發生過：台積電 ref 誤植 100 元 vs 實際 2290，
// 算出 +2140% 假超額），單筆就能把整體平均帶偏。5D/20D 報酬不可能達 ±100%，一律視為資料異常剔除。
const OUTCOME_SANITY_LIMIT = 1.0;
function isSaneOutcome(o) {
  const g = Number(o.gross_return);
  if (!isFinite(g) || Math.abs(g) > OUTCOME_SANITY_LIMIT) return false;
  const e = o.excess_return;
  if (e !== null && e !== undefined && Math.abs(Number(e)) > OUTCOME_SANITY_LIMIT) return false;
  return true;
}

function renderReview() {
  const panel = $("reviewPanel"), status = $("reviewStatus");
  if (!panel) return;
  const vs = asArray(ledgerSignals).filter(s => s.agent_id === "claude-value" || s.agent_id === "claude-etf-subtrack");
  let dropped = 0;
  const actionKind = action => {
    const value = (action || "").toLowerCase();
    if (value.includes("accumulate") || value.includes("buy_zone") || value === "buy") return "buy";
    if (value.includes("avoid")) return "avoid";
    return null;
  };
  const groups = { buy: {}, avoid: {} };
  vs.forEach(signal => {
    const kind = actionKind(signal.action);
    if (!kind) return; // watch / hold 沒有交易方向，不冒充績效樣本。
    OUTCOME_HORIZONS.forEach(horizon => {
      const outcome = (signal.outcomes || {})[horizon];
      if (!outcome || outcome.excess_return === null || outcome.excess_return === undefined) return;
      if (!isSaneOutcome(outcome)) { dropped++; return; }
      const rawExcess = Number(outcome.excess_return);
      const adjustedExcess = kind === "avoid" ? -rawExcess : rawExcess;
      (groups[kind][horizon] = groups[kind][horizon] || []).push(adjustedExcess);
    });
  });
  const maturedCount = Object.values(groups).flatMap(byH => Object.values(byH)).reduce((sum, rows) => sum + rows.length, 0);
  if (!maturedCount) {
    if (status) status.textContent = "尚無成熟成績";
    panel.innerHTML = `<p style="font-size:13px;color:var(--muted);">買進或避開建議凍結後，成果會依期限陸續出現。</p>`;
    return;
  }
  if (status) status.textContent = `${maturedCount} 筆方向化成績`;
  const table = (kind, title, note) => {
    const rows = OUTCOME_HORIZONS.filter(h => groups[kind][h]).map(h => {
      const values = groups[kind][h];
      const mean = values.reduce((sum, value) => sum + value, 0) / values.length;
      const win = values.filter(value => value > 0).length / values.length;
      return `<tr><td>${h}</td><td>${values.length}</td><td style="color:${mean >= 0 ? "#137333" : "#c5221f"};font-weight:600;">${mean >= 0 ? "+" : ""}${(mean * 100).toFixed(2)}%</td><td>${(win * 100).toFixed(0)}%</td></tr>`;
    }).join("");
    return `<div><b>${title}</b><p style="font-size:11px;margin:3px 0 7px;">${note}</p><div class="tableWrap"><table><thead><tr><th>期限</th><th>樣本</th><th>方向化對0050超額</th><th>正確率</th></tr></thead><tbody>${rows || '<tr><td colspan="4">尚無成熟樣本</td></tr>'}</tbody></table></div></div>`;
  };
  panel.innerHTML = `
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px;">
      ${table("buy", "買進／累積訊號", "正值＝買進後勝過0050。")}
      ${table("avoid", "避開訊號", "反向計分；標的落後0050才算避開正確。")}
    </div>
    <p style="font-size:12px; color:#92400e; background:#fffbeb; border:1px solid #fde68a; border-radius:6px; padding:7px 9px; margin-top:10px;">
      ⚠️ watch／hold 不具交易方向，已排除；60／120個交易日與足夠獨立樣本完成前，所有數字仍是 shadow。
      ${dropped ? `<br>已剔除 ${dropped} 筆異常值（單期報酬超過 ±100%，判定為凍結時參考價有誤，不列入統計）。` : ""}
    </p>`;
}

// 白話一句話：把 action + 是否持有翻成「我現在該做什麼」，給非專業使用者看。
// 帳本卡是**歷史凍結紀錄**，不得用來產生現在式建議。
// 原本的 plainAdvice(凍結 action) 配上今日價格，會說出「好標的但現在不便宜」——
// 而該檔今日可能已是品質未過、排除／賣出檢查（實測 3045 台灣大即如此）。
// 現在式一律改由今日 current-state 提供；沒有今日判定就明說，不以舊卡推論。
function currentEvaluation(symbol) {
  const target = String(symbol || "").toUpperCase();
  return asArray(dailyValueState && dailyValueState.evaluations)
    .find(e => String(e.symbol || "").toUpperCase() === target) || null;
}

function presentDecision(signal, isHeld) {
  const frozen = String(signal.action || "").toLowerCase();
  const cur = currentEvaluation(signal.symbol);
  if (!cur) {
    return `<div style="margin:8px 0;padding:8px 10px;background:#f8fafc;border:1px solid var(--line);border-radius:6px;font-size:12.5px;line-height:1.6;color:#475569;">
      本卡為 <b>${escapeHtml(signal.data_cutoff || "")}</b> 的凍結紀錄，保留供成績驗證。
      今日<b>沒有</b>此標的的最新判定（不在目前覆蓋池），<b>不可據此進出</b>。</div>`;
  }
  const changed = String(cur.action || "").toLowerCase() !== frozen;
  const reasons = tidyNumbers(asArray(cur.reasons).slice(0, 2).join("；"));
  const tone = changed ? ["#fffbeb", "#fde68a", "#92400e"] : ["#f0fdf4", "#bbf7d0", "#14532d"];
  return `<div style="margin:8px 0;padding:8px 10px;background:${tone[0]};border:1px solid ${tone[1]};border-radius:6px;font-size:12.5px;line-height:1.6;color:${tone[2]};">
    👉 <b>今日判定（${escapeHtml(cur.as_of || "")}）：${escapeHtml(cur.decision || "—")}</b>
    ${cur.price != null ? `｜正式收盤 ${Number(cur.price).toFixed(2)}` : ""}
    ${isHeld ? "｜<b>你持有此檔</b>" : ""}
    ${isHeld && cur.fundamental_assessment?.status === "thesis_review" ? `<div style="margin-top:3px;">🔎 <b>持股需複核</b>：品質硬篩未通過，請核對投資論點；這不是自動賣出指令。</div>` : ""}
    ${changed ? `<div style="margin-top:3px;">⚠️ 本卡凍結時為 <b>${escapeHtml(signal.action || "—")}</b>，與今日判定不同；
      <b>請以今日判定為準</b>，本卡僅供績效追蹤。</div>` : ""}
    ${reasons ? `<div style="margin-top:3px;color:#475569;">依據：${escapeHtml(reasons)}</div>` : ""}
  </div>`;
}


// 凍結後各期成績。ledger 的 outcome 事件掛在 outcomes[horizon]，欄位為 gross_return /
// excess_return（對 0050 超額）。只顯示「已算出」的期數，避免整排 Pending 讓人以為壞掉。
const OUTCOME_HORIZONS = ["1D", "5D", "20D", "60D", "120D"];
function renderOutcomeCells(signal) {
  const oc = signal.outcomes || {};
  const done = OUTCOME_HORIZONS.filter(h => oc[h] && oc[h].gross_return !== null && oc[h].gross_return !== undefined);
  if (!done.length) {
    return `<div class="outcome-item" style="grid-column:1/-1;text-align:center;">
      <span style="font-size:11px;color:var(--muted);">📊 成績累積中（凍結後第 1 個交易日起陸續出現）</span></div>`;
  }
  return done.slice(-3).map(h => {
    const o = oc[h];
    const g = Number(o.gross_return), e = o.excess_return;
    const cls = g > 0 ? "up" : g < 0 ? "down" : "flat";
    const exTxt = (e === null || e === undefined) ? ""
      : `<span style="font-size:10px;color:${Number(e) >= 0 ? "#137333" : "#c5221f"};">對0050 ${Number(e) >= 0 ? "+" : ""}${(Number(e) * 100).toFixed(1)}%</span>`;
    return `<div class="outcome-item">
      <span style="font-size:10px; color:var(--muted);">${h} 報酬</span>
      <span class="outcome-val ${cls}">${g > 0 ? "+" : ""}${(g * 100).toFixed(1)}%</span>
      ${exTxt}
    </div>`;
  }).join("");
}

// Private positions are restored after every function/constant in this shared
// two-page bundle has initialized. Without a pairing key the browser remains local-only.
const homePositionRestore = $("homePositionInput");
if (homePositionRestore && !homePositionRestore.value) homePositionRestore.value = browserStore.getItem(POSITION_STORAGE_KEY) || "";
const initialPortfolio = loadCloudPositions().finally(() => { resumePendingWorkflows(); loadInvestmentPlan(); });
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  resumePendingWorkflows();
  if (positionSyncToken() && !manualPending.broker) reloadBrokerViews();
});

// ---------- 個股 K 線圖（日線／週線） ----------
// 只畫圖，不改判定、不進排序。資料：/api/kline-chart（Yahoo 已收盤日線；週線由日線合成）。
// 台股慣例：紅 K 上漲、綠 K 下跌。
const KLINE_UP = "#d93025", KLINE_DOWN = "#188038";
const KLINE_MA_COLOR = {ma5: "#f59e0b", ma10: "#0f766e", ma20: "#2563eb", ma60: "#7c3aed", ma120: "#db2777", ma240: "#111827"};
const klineChartCache = Object.create(null);
const klineFetchedAt = Object.create(null);
// 盤中報價會讓卡片重畫；記住哪些圖是打開的，重畫後保持打開（資料走快取，不會重抓）。
const klineOpenBoxes = new Set();

function klineChartBlock(symbol, ctx = "card", open = null, labelHtml = null) {
  if (!isValidSymbol(symbol)) return "";
  const isOpen = open ?? klineOpenBoxes.has(`${ctx}:${String(symbol).toUpperCase()}`);
  return `<details class="kline-chart-box" data-symbol="${escapeHtml(symbol)}" data-ctx="${escapeHtml(ctx)}" ${isOpen ? "open" : ""}>
    <summary>${labelHtml ?? "📈 看 K 線圖與技術分析（日線／週線、均線、成交量、KD、MACD）"}</summary>
    <div class="kline-chart-body"><p class="kline-chart-note">展開後讀取…</p></div>
  </details>`;
}

async function fetchKlineChart(symbol) {
  const key = String(symbol).toUpperCase();
  if (!klineChartCache[key] || Date.now() - klineFetchedAt[key] >= 300000) {
    klineFetchedAt[key] = Date.now();
    klineChartCache[key] = fetch(`/api/kline-chart?symbol=${encodeURIComponent(key)}`, {cache:"no-store", signal: AbortSignal.timeout(25000)})
      .then(async res => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
        for (const frame of [data.daily,data.weekly]) {
          if (frame?.close) frame.ma10 = tenPeriodMA(frame.close);
        }
        return data;
      })
      .catch(err => { delete klineChartCache[key]; throw err; });
  }
  return klineChartCache[key];
}

// 法人買賣超歷史另外讀，K 線先出來；讀不到時圖照樣能看。
const klineFlowCache = Object.create(null);
let klineFlowWho = "foreign";
function fetchKlineFlow(symbol) {
  const key = String(symbol).toUpperCase(), hit = klineFlowCache[key];
  if (hit && Date.now() - hit.at < 1200000) return hit.promise;
  const entry = {at: Date.now(), data: null};
  entry.promise = fetch(`/api/flow-history?symbol=${encodeURIComponent(key)}`, {cache:"no-store", signal: AbortSignal.timeout(25000)})
    .then(res => res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`)))
    .then(data => entry.data = data)
    .catch(() => { delete klineFlowCache[key]; return null; });
  klineFlowCache[key] = entry;
  return entry.promise;
}

// 當日資料來源還沒收錄時，用證交所／櫃買當日公布的個股買賣超補上最後一筆。
function klineFlowRows(data) {
  const flow = klineFlowCache[data.symbol]?.data;
  if (!flow?.rows?.length) return null;
  const [code, board] = String(data.symbol).split("."), m = data.context?.[board];
  const rows = [...flow.rows], net = m?.shares?.[code], fund = m?.trust?.[code];
  if (m?.date > rows.at(-1).date && Number.isFinite(net)) rows.push({date: m.date, foreign: net, trust: Number.isFinite(fund) ? fund : null});
  return {...flow, rows};
}

function klineNum(v, digits = 2) {
  return v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(digits);
}

function klineVolumeText(v) {
  if (v == null) return "—";
  const lots = Number(v) / 1000;  // 台股 1 張 = 1000 股
  return lots >= 10000 ? `${(lots / 10000).toFixed(1)} 萬張` : `${Math.round(lots).toLocaleString()} 張`;
}

// 回傳整張 SVG 字串；s 為後端 series（date/open/high/low/close/volume/ma*/k/d/dif/dea/hist）。
function klineChartSvg(s, flow = null, unit = null, W = 720) {
  const n = s.date.length;
  const narrow = W < 560, L = narrow ? 2 : 8, R = 62, plotW = W - L - R;
  const panes = {price: [8, 230], vol: [246, 56], kd: [318, 64], macd: [398, 72]};
  const fb = flow ? flowBars(s, flow.rows, klineFlowWho) : null;
  if (fb) panes.flow = [486, 92];
  const H = fb ? 594 : 478;
  const step = plotW / n, bodyW = Math.max(1, Math.min(9, step * 0.68));
  const xc = i => L + step * (i + 0.5);
  const finite = arr => arr.filter(v => v != null && Number.isFinite(Number(v))).map(Number);
  // 副圖上方留 14px 放標題，避免標題壓到線或量柱
  const scale = ([top, h], lo, hi, padTop = 0) => v => top + h - (v - lo) / ((hi - lo) || 1) * (h - padTop);

  const priceVals = finite([...s.high, ...s.low, ...s.ma5, ...s.ma10, ...s.ma20, ...s.ma60]);
  let pLo = Math.min(...priceVals), pHi = Math.max(...priceVals);
  // 半年線、年線離現價太遠時不畫，否則 K 棒會被壓扁；數值仍列在下方關卡表。
  const longLines = ["ma120","ma240"].filter(k => {
    const v = finite(s[k] || []);
    if (!v.length || Math.min(...v) < pLo * 0.8 || Math.max(...v) > pHi * 1.2) return false;
    pLo = Math.min(pLo, ...v); pHi = Math.max(pHi, ...v);
    return true;
  });
  const pad = (pHi - pLo) * 0.04 || pHi * 0.02 || 1; pLo -= pad; pHi += pad;
  const yP = scale(panes.price, pLo, pHi);
  const vMax = Math.max(1, ...finite(s.volume));
  const yV = scale(panes.vol, 0, vMax, 14);
  const yK = scale(panes.kd, 0, 100, 14);
  const mAbs = Math.max(1e-9, ...finite([...s.dif, ...s.dea, ...s.hist]).map(Math.abs));
  const yM = scale(panes.macd, -mAbs, mAbs, 14);

  const line = (arr, y, color, width = 1.3) => {
    let d = "", pen = false;
    arr.forEach((v, i) => {
      if (v == null) { pen = false; return; }
      d += `${pen ? "L" : "M"}${xc(i).toFixed(1)} ${y(Number(v)).toFixed(1)}`; pen = true;
    });
    return d ? `<path d="${d}" fill="none" stroke="${color}" stroke-width="${width}"/>` : "";
  };
  const grid = ([top, h]) => `<rect x="${L}" y="${top}" width="${plotW}" height="${h}" fill="#fff" stroke="#e2e8f0"/>`;
  const label = (y, text, color = "#64748b") => `<text x="${W - R + 4}" y="${(y + 4).toFixed(1)}" font-size="11.5" fill="${color}">${escapeHtml(text)}</text>`;

  let out = Object.values(panes).map(grid).join("");
  // 價格刻度
  for (let t = 0; t <= 4; t++) {
    const v = pLo + (pHi - pLo) * t / 4, y = yP(v);
    out += `<line x1="${L}" x2="${W - R}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="#f1f5f9"/>${label(y, klineNum(v, v >= 100 ? 0 : 2))}`;
  }
  // KD 20/80 參考線
  [20, 80].forEach(v => { out += `<line x1="${L}" x2="${W - R}" y1="${yK(v).toFixed(1)}" y2="${yK(v).toFixed(1)}" stroke="#cbd5e1" stroke-dasharray="3 3"/>${label(yK(v), String(v))}`; });
  out += `<line x1="${L}" x2="${W - R}" y1="${yM(0).toFixed(1)}" y2="${yM(0).toFixed(1)}" stroke="#cbd5e1"/>`;
  // 未補缺口：從缺口那天往右延伸到今天，紅＝多方缺口（下方支撐），綠＝空方缺口（上方壓力）
  for (const g of s.gaps || gapZones(s)) {
    const y1 = yP(g.hi), y2 = yP(g.lo), x1 = xc(g.from), color = g.up ? KLINE_UP : KLINE_DOWN;
    out += `<rect class="kline-gap" x="${x1.toFixed(1)}" y="${y1.toFixed(1)}" width="${(W - R - x1).toFixed(1)}" height="${Math.max(2, y2 - y1).toFixed(1)}" fill="${color}" opacity="${g.up ? 0.3 : 0.16}"><title>${escapeHtml(`${g.date} ${g.up ? "多方" : "空方"}缺口 ${klineNum(g.lo)}–${klineNum(g.hi)}`)}</title></rect>`;
    if (g.up) out += `<line x1="${x1.toFixed(1)}" x2="${W - R}" y1="${y2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${color}" stroke-width="1" stroke-dasharray="5 3"/>${label(y2, klineNum(g.lo, g.lo >= 100 ? 1 : 2), color)}`;
  }
  // K 棒與量
  for (let i = 0; i < n; i++) {
    const o = s.open[i], c = s.close[i], h = s.high[i], l = s.low[i];
    if (c == null) continue;
    const up = c >= (o ?? c);
    const color = up ? KLINE_UP : KLINE_DOWN, x = xc(i);
    out += `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${yP(h).toFixed(1)}" y2="${yP(l).toFixed(1)}" stroke="${color}"/>`;
    const top = yP(Math.max(o, c)), bot = yP(Math.min(o, c));
    out += `<rect x="${(x - bodyW / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${Math.max(1, bot - top).toFixed(1)}" fill="${color}"/>`;
    if (s.volume[i] != null) {
      const vy = yV(s.volume[i]);
      out += `<rect x="${(x - bodyW / 2).toFixed(1)}" y="${vy.toFixed(1)}" width="${bodyW.toFixed(1)}" height="${(panes.vol[0] + panes.vol[1] - vy).toFixed(1)}" fill="${color}" opacity="0.55"/>`;
    }
    if (s.hist[i] != null) {
      const hy = yM(s.hist[i]), zy = yM(0);
      out += `<rect x="${(x - bodyW / 2).toFixed(1)}" y="${Math.min(hy, zy).toFixed(1)}" width="${bodyW.toFixed(1)}" height="${Math.max(0.5, Math.abs(hy - zy)).toFixed(1)}" fill="${s.hist[i] >= 0 ? KLINE_UP : KLINE_DOWN}" opacity="0.6"/>`;
    }
  }
  out += line(s.ma5, yP, KLINE_MA_COLOR.ma5) + line(s.ma10, yP, KLINE_MA_COLOR.ma10) + line(s.ma20, yP, KLINE_MA_COLOR.ma20) + line(s.ma60, yP, KLINE_MA_COLOR.ma60);
  longLines.forEach(k => { out += line(s[k], yP, KLINE_MA_COLOR[k], 1.8); });
  out += line(s.k, yK, "#f59e0b") + line(s.d, yK, "#2563eb");
  out += line(s.dif, yM, "#f59e0b") + line(s.dea, yM, "#2563eb");
  // 面板標題
  const title = (pane, text) => `<text x="${L + 4}" y="${pane[0] + 11}" font-size="11.5" fill="#475569">${escapeHtml(text)}</text>`;
  out += title(panes.vol, unit === "twd" ? "成交金額" : "成交量") + title(panes.kd, "KD(9,3,3)：橘 K／藍 D") + title(panes.macd, narrow ? "MACD：橘 DIF／藍訊號線" : "MACD(12,26,9)：橘 DIF／藍訊號線，柱＝差值");
  if (fb) {
    const vals = finite(fb.bars), sums = finite(fb.total);
    if (vals.length) {
      const m = Math.max(1, ...vals.map(Math.abs)), yF = scale(panes.flow, -m, m, 14), y0 = yF(0);
      out += `<line x1="${L}" x2="${W - R}" y1="${y0.toFixed(1)}" y2="${y0.toFixed(1)}" stroke="#cbd5e1"/>`;
      fb.bars.forEach((v, i) => {
        if (v == null) return;
        const y = yF(v);
        out += `<rect x="${(xc(i) - bodyW / 2).toFixed(1)}" y="${Math.min(y, y0).toFixed(1)}" width="${bodyW.toFixed(1)}" height="${Math.max(0.6, Math.abs(y - y0)).toFixed(1)}" fill="${v >= 0 ? KLINE_UP : KLINE_DOWN}" opacity="0.75"/>`;
      });
      let lo = Math.min(...sums), hi = Math.max(...sums);
      if (lo === hi) { lo -= 1; hi += 1; }
      out += line(fb.total, scale(panes.flow, lo, hi, 18), "#0891b2", 1.8);
      const who = klineFlowWho === "trust" ? "投信" : "外資";
      out += title(panes.flow, narrow ? `${who}買賣超｜藍線累計 ${flowAmount(sums.at(-1), flow.unit)}` : `${who}買賣超：紅買／綠賣；藍線＝圖內累計 ${flowAmount(sums.at(-1), flow.unit)}`);
      out += label(panes.flow[0] + 18, flowAmount(m, flow.unit).replace("+", "").replace(" 億元", "億").replace(" 張", "張"));
    } else out += title(panes.flow, "這段期間沒有法人買賣超資料");
  }
  out += label(panes.vol[0] + 18, unit === "twd" ? `${Math.round(vMax / 1e8).toLocaleString()}億` : klineVolumeText(vMax));
  // 日期刻度（約 6 個）
  const every = Math.max(1, Math.round(n / (narrow ? 4 : 6)));
  for (let i = Math.floor(every / 2); i < n; i += every) out += `<text x="${xc(i).toFixed(1)}" y="${H - 2}" font-size="11.5" fill="#64748b" text-anchor="middle">${escapeHtml(String(s.date[i]).slice(2))}</text>`;
  out += `<line class="kline-cross" x1="-10" x2="-10" y1="8" y2="${fb ? panes.flow[0] + panes.flow[1] : panes.macd[0] + panes.macd[1]}" stroke="#94a3b8" stroke-dasharray="2 2"/>`;
  return `<svg class="kline-svg" viewBox="0 0 ${W} ${H + 6}" data-step="${step}" data-left="${L}" data-n="${n}" data-width="${W}" role="img" aria-label="K 線圖">${out}</svg>`;
}

function klineInfoLine(s, i, flow = null, unit = null) {
  const prev = i > 0 ? s.close[i - 1] : null, c = s.close[i];
  const chg = prev ? (c / prev - 1) * 100 : null;
  const color = chg == null ? "#334155" : chg >= 0 ? KLINE_UP : KLINE_DOWN;
  return `<b>${escapeHtml(s.date[i])}</b>　開 ${klineNum(s.open[i])} 高 ${klineNum(s.high[i])} 低 ${klineNum(s.low[i])} 收 <b style="color:${color}">${klineNum(c)}${chg == null ? "" : `（${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%）`}</b>　${unit === "twd" ? `金額 ${s.volume[i] == null ? "—" : `${Math.round(s.volume[i] / 1e8).toLocaleString()} 億`}` : `量 ${klineVolumeText(s.volume[i])}`}${flow ? `　外資 ${flowAmount(flow.f[i], flow.unit)}　投信 ${flowAmount(flow.t[i], flow.unit)}` : ""}<br>`
    + `<span style="color:${KLINE_MA_COLOR.ma5}">MA5 ${klineNum(s.ma5[i])}</span>　<span style="color:${KLINE_MA_COLOR.ma10}">MA10 ${klineNum(s.ma10[i])}</span>　<span style="color:${KLINE_MA_COLOR.ma20}">MA20 ${klineNum(s.ma20[i])}</span>　<span style="color:${KLINE_MA_COLOR.ma60}">MA60 ${klineNum(s.ma60[i])}</span>　K ${klineNum(s.k[i], 0)}／D ${klineNum(s.d[i], 0)}　DIF ${klineNum(s.dif[i])}／訊號 ${klineNum(s.dea[i])}`;
}

// 短中長期趨勢與長線支撐：後端 company/model/trend_view.py 算好，這裡只排版。
function klineTrendBlock(data) {
  const t = data.trend;
  if (!t) return "";
  const cls = {"偏多": "up", "偏空": "down"};
  const rows = asArray(t.horizons).map(h => `<li><b class="trend-${cls[h.state] || "flat"}">${escapeHtml(h.label)} ${escapeHtml(h.state)}</b><span>${escapeHtml(String(h.text).replace(/^[^：]*：/, ""))}</span></li>`).join("");
  const lv = asArray(t.levels), c = data.daily?.close?.at(-1);
  const line = x => `<tr class="${x.side === "支撐" ? "" : "lv-up"}"><td>${escapeHtml(x.name)}<small>${escapeHtml(x.side)}</small></td><td>${klineNum(x.value)}${x.upper ? `<br>–${klineNum(x.upper)}` : ""}</td><td>${x.distance_pct > 0 ? "+" : ""}${klineNum(x.distance_pct, 1)}%</td></tr>`;
  const above = lv.filter(x => x.side !== "支撐"), below = lv.filter(x => x.side === "支撐");
  return `<div class="kline-trend">
    <p class="trend-title"><b>趨勢：${escapeHtml(t.title)}</b>　${escapeHtml(t.text)}</p>
    <ul>${rows}</ul>
    ${data.daily?.date ? `<p>${escapeHtml(gapText(data.daily))}</p>` : ""}
    ${lv.length ? `<p><b>長線支撐</b>　${escapeHtml(t.support_note || "")}</p>
    <table class="kline-levels"><thead><tr><th>關卡</th><th>價位</th><th>距現價</th></tr></thead><tbody>${above.map(line).join("")}<tr class="lv-now"><td>現價</td><td>${klineNum(c)}</td><td></td></tr>${below.map(line).join("")}</tbody></table>
    <p class="kline-chart-note">支撐是「跌破就該重新檢查理由」的防守參考，不是買點。2018–2026 年回測：股價回到年線附近守住之後，平均反而落後其他股票；一直走在年線之上、沒有回測的才比較強。</p>` : ""}
  </div>`;
}

// 展開時一併列出的技術分析結論：日線、週線各自的方向與訊號、日週一致性、價位相對均線。
// 規則與卡片上「K 線」描述相同；只作技術面參考，不改判定、不進排序。
function klineTechAnalysis(data) {
  const d = data.daily || {}, w = data.weekly || {};
  const dirHtml = sum => sum
    ? `<b style="color:${KLINE_DIRECTION_COLOR[sum.direction] || "#64748b"};">${escapeHtml(sum.direction)}</b>${asArray(sum.signals).length ? `：${escapeHtml(asArray(sum.signals).join("、"))}` : ""}`
    : "資料不足";
  const pos = [];
  const n = asArray(d.close).length;
  if (n) {
    const c = Number(d.close[n - 1]);
    [["MA20", d.ma20], ["MA60", d.ma60]].forEach(([name, arr]) => {
      const m = arr ? arr[n - 1] : null;
      if (m == null || !Number.isFinite(Number(m)) || !Number(m)) return;
      const gap = (c / Number(m) - 1) * 100;
      pos.push(`${gap >= 0 ? "站上" : "低於"} ${name} ${Math.abs(gap).toFixed(1)}%`);
    });
    const k = d.k ? d.k[n - 1] : null;
    if (k != null) pos.push(`K 值 ${Number(k).toFixed(0)}${Number(k) < 20 ? "（低檔）" : Number(k) > 80 ? "（高檔）" : ""}`);
    const hist = d.hist ? d.hist[n - 1] : null;
    if (hist != null) pos.push(`MACD 柱${Number(hist) >= 0 ? "紅" : "綠"}`);
  }
  const agree = data.agreement || "資料不足";
  const agreeColor = agree.includes("同步轉強") ? "#137333" : agree.includes("同步偏弱") ? "#b91c1c" : "#334155";
  const alert = technicalAlert(data, data.context, taipeiDateString());
  const assessment = data.signalState || dailyValueState;
  const item = assessment?.evaluations?.find(row=>row.symbol===data.symbol);
  return `<div class="kline-tech">
      ${lightMarkup(item,assessment,data)}
      ${klineTrendBlock(data)}
      <strong>${escapeHtml(alert.title)}</strong>
      <details class="kline-tech-more"><summary>技術細節（均線數值、KD、MACD、量能、外資與匯率）</summary>
      <div>日｜${escapeHtml(alert.day)}</div><div>週（含本週）｜${escapeHtml(alert.week)}</div>
      <div>${escapeHtml(alert.flow)}</div>
      <div class="kline-tech-head">技術分析（資料到 ${escapeHtml(data.as_of || "—")}）：<b style="color:${agreeColor};">${escapeHtml(agree)}</b></div>
      <div>日線：${dirHtml(d.summary)}</div>
      <div>週線：${dirHtml(w.summary)}</div>
      ${pos.length ? `<div>價位：${escapeHtml(pos.join("；"))}</div>` : ""}
      </details>
    </div>`;
}

let klineBars = null;   // 使用者選的根數；null＝依螢幕寬度
function renderKlineChartInto(body, data, tf) {
  const width = Math.max(300, Math.min(720, Math.floor(body.clientWidth - 16) || 720));
  const bars = klineBars || (width < 560 ? 60 : 120), full = data[tf];
  const s = full?.date ? lastBars(full, bars) : full;
  if (!s || !s.bars || !s.date) { body.innerHTML = `${klineTechAnalysis(data)}<p class="kline-chart-note">${tf === "weekly" ? "週" : "日"}線資料不足。</p>`; return; }
  const sum = s.summary;
  const dir = sum ? `<span style="color:${KLINE_DIRECTION_COLOR[sum.direction] || "#64748b"};font-weight:600;">${escapeHtml(sum.direction)}</span>${asArray(sum.signals).length ? `：${escapeHtml(asArray(sum.signals).join("、"))}` : ""}` : "訊號資料不足";
  const flow = klineFlowRows(data), unit = data.volume_unit;
  const flowAt = flow && {unit: flow.unit, f: flowBars(s, flow.rows, "foreign").bars, t: flowBars(s, flow.rows, "trust").bars};
  const partial = data.last_bar_partial && tf === "daily" ? "；今天這根是盤中暫定價，收盤後才定案" : "";
  body.innerHTML = `${klineTechAnalysis(data)}<div class="kline-chart-tabs">
      <button type="button" data-tf="daily" class="${tf === "daily" ? "active" : ""}">日線</button>
      <button type="button" data-tf="weekly" class="${tf === "weekly" ? "active" : ""}">週線</button>
      <button type="button" data-bars="60" aria-pressed="${bars === 60}" class="${bars === 60 ? "active" : ""}">${tf === "weekly" ? "近 1 年" : "近 3 月"}</button>
      <button type="button" data-bars="120" aria-pressed="${bars === 120}" class="${bars === 120 ? "active" : ""}">${tf === "weekly" ? "近 2 年" : "近半年"}</button>
      <span class="kline-chart-dir">${tf === "weekly" ? "週" : "日"}線目前：${dir}</span>
    </div>
    <div class="kline-chart-legend"><span style="color:${KLINE_UP}">■ 紅 K 漲</span><span style="color:${KLINE_DOWN}">■ 綠 K 跌</span><span style="color:${KLINE_MA_COLOR.ma5}">— MA5</span><span style="color:${KLINE_MA_COLOR.ma10}">— MA10</span><span style="color:${KLINE_MA_COLOR.ma20}">— MA20</span><span style="color:${KLINE_MA_COLOR.ma60}">— MA60</span>${tf === "daily" ? `<span style="color:${KLINE_MA_COLOR.ma120}">— 半年線</span><span style="color:${KLINE_MA_COLOR.ma240}">— 年線</span>` : ""}<span><i class="gap-key up"></i>多方缺口</span><span><i class="gap-key down"></i>空方缺口</span></div>
    <div class="kline-chart-info">${klineInfoLine(s, s.date.length - 1, flowAt, unit)}</div>
    ${klineChartSvg(s, flow, unit, width)}
    ${flow ? `<div class="kline-flow-tabs" role="group" aria-label="下方籌碼圖">${[["foreign", "外資"], ["trust", "投信"]].map(([k, name]) => `<button type="button" data-flow="${k}" aria-pressed="${k === klineFlowWho}" class="${k === klineFlowWho ? "active" : ""}">${name}</button>`).join("")}<span>${escapeHtml(flowText(flow.rows, flow.unit, data.daily?.close))}</span></div>
    <p class="kline-chart-note">法人買賣超資料到 ${escapeHtml(flow.rows.at(-1).date)}，盤後約 16 點後才公布當日；累計線從圖的第一根起算。法人方向只作參考：先前回測中，單看法人買賣超沒有穩定的預測力。來源：${escapeHtml(flow.source || "")}</p>` : `<p class="kline-chart-note" data-flow-status>${klineFlowCache[data.symbol] ? "讀取外資與投信買賣超…" : ""}</p>`}
    <p class="kline-chart-note">${escapeHtml(data.name || data.symbol || "")}，資料到 ${escapeHtml(data.as_of || "—")}${escapeHtml(partial)}。週線最後一根是本週至今。手指或滑鼠移到圖上可看當天數字。只作技術面參考，不改判定、不進排序；回測顯示等 KD、MACD 轉強再買，平均沒有勝過當天就買。</p>`;
  if (body.closest("#klineLookupPanel")) {
    const analysis = body.querySelector(".kline-tech");
    if (analysis) body.append(analysis);
  }
  const svg = body.querySelector(".kline-svg");
  const info = body.querySelector(".kline-chart-info");
  const cross = body.querySelector(".kline-cross");
  const pick = ev => {
    const rect = svg.getBoundingClientRect();
    const vbX = (ev.clientX - rect.left) / rect.width * Number(svg.dataset.width);
    const i = Math.max(0, Math.min(s.date.length - 1, Math.floor((vbX - Number(svg.dataset.left)) / Number(svg.dataset.step))));
    const x = Number(svg.dataset.left) + Number(svg.dataset.step) * (i + 0.5);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x);
    info.innerHTML = klineInfoLine(s, i, flowAt, unit);
  };
  svg.addEventListener("pointermove", pick);
  svg.addEventListener("pointerdown", pick);
  body.querySelectorAll("[data-flow]").forEach(btn => btn.addEventListener("click", () => {
    klineFlowWho = btn.dataset.flow;
    renderKlineChartInto(body, data, tf);
  }));
  body.querySelectorAll("[data-bars]").forEach(btn => btn.addEventListener("click", () => {
    klineBars = Number(btn.dataset.bars);
    renderKlineChartInto(body, data, tf);
  }));
  body.querySelectorAll(".kline-chart-tabs button[data-tf]").forEach(btn =>
    btn.addEventListener("click", () => renderKlineChartInto(body, data, btn.dataset.tf)));
}

async function loadKlineChart(box) {
  const body = box.querySelector(".kline-chart-body");
  const symbol = box.dataset.symbol;
  if (!body || box.dataset.loaded === "1" || box.dataset.loading === "1") return;
  box.dataset.loading = "1";
  body.innerHTML = `<p class="kline-chart-note">讀取 ${escapeHtml(symbol)} 的 K 線…</p>`;
  try {
    const [chart,context] = await Promise.all([fetchKlineChart(symbol), marketContext()]);
    const data = {...chart,context,signalState:latestSignalState || dailyValueState};
    box.dataset.loaded = "1";
    const pendingFlow = fetchKlineFlow(data.symbol);
    renderKlineChartInto(body, data, "daily");
    pendingFlow.then(flow => {
      if (!body.isConnected) return;
      const status = body.querySelector("[data-flow-status]");
      if (flow?.rows?.length) renderKlineChartInto(body, data, body.querySelector(".kline-chart-tabs button[data-tf].active")?.dataset.tf || "daily");
      else if (status) status.textContent = "外資與投信買賣超暫時讀不到，收起再展開可重試。";
    });
  } catch (err) {
    body.innerHTML = `<p class="kline-chart-note" style="color:#b91c1c;">讀不到 K 線：${escapeHtml(err.message || err)}。收起再展開可重試。</p>`;
  } finally {
    delete box.dataset.loading;
  }
}

// <details> 的 toggle 事件不會冒泡，用 capture 統一接住所有卡片裡的 K 線圖。
document.addEventListener("toggle", ev => {
  const box = ev.target;
  if (!(box instanceof HTMLDetailsElement) || !box.classList.contains("kline-chart-box")) return;
  const key = `${box.dataset.ctx || "card"}:${String(box.dataset.symbol || "").toUpperCase()}`;
  if (box.open) { klineOpenBoxes.add(key); loadKlineChart(box); } else klineOpenBoxes.delete(key);
}, true);

// 一鍵看 K 線：持股（含上次可讀的永豐庫存）在前，再加今日候選／等待名單。
// 今日資料落後時上方沒有候選卡片、永豐庫存未驗證時沒有持股卡片，這裡仍然能直接點。
function klineQuickPickSymbols(holdings) {
  const seen = new Set(), out = [];
  const add = (symbol, name, kind) => {
    const sym = String(symbol || "").trim().toUpperCase();
    if (!/^[0-9A-Z]{2,10}(\.(TW|TWO))?$/.test(sym)) return;
    const key = sym.replace(/\.TWO?$/, "");
    if (seen.has(key)) return;
    seen.add(key);
    out.push({symbol: sym, name: name || "", kind});
  };
  asArray(holdings).forEach(p => add(p.symbol, "", "holding"));
  if (typeof brokerLastReadable !== "undefined" && brokerLastReadable) {
    asArray(brokerLastReadable.positions).forEach(p => add(p.symbol, p.name, "holding"));
  }
  const daily = typeof dailyValueState !== "undefined" ? dailyValueState : null;
  if (daily) {
    asArray(daily.top_picks).forEach(i => add(i.symbol, i.name, "daily"));
    asArray(daily.waiting_list).forEach(i => add(i.symbol, i.name, "daily"));
  }
  return out.slice(0, 16);
}

function renderKlineQuickPicks(holdings) {
  const box = $("klineQuickPicks");
  if (!box) return;
  const picks = klineQuickPickSymbols(holdings);
  const index = '<button type="button" data-kline-pick="TAIEX">加權指數</button>';
  if (!picks.length) { box.innerHTML = index; return; }
  const chip = p => `<button type="button" data-kline-pick="${escapeHtml(p.symbol)}" title="${p.kind === "holding" ? "持股" : "今日名單"}">${escapeHtml(p.symbol.replace(/\.TWO?$/, ""))}${p.name ? ` ${escapeHtml(p.name)}` : ""}</button>`;
  const held = picks.filter(p => p.kind === "holding"), daily = picks.filter(p => p.kind !== "holding");
  box.innerHTML = index + (held.length ? `<span>持股：</span>${held.map(chip).join("")}` : "")
    + (daily.length ? `<span>今日名單：</span>${daily.map(chip).join("")}` : "");
}

document.addEventListener("click", ev => {
  const btn = ev.target instanceof Element ? ev.target.closest("[data-kline-pick]") : null;
  if (!btn) return;
  const input = $("klineLookupInput");
  if (!input) return;
  input.value = btn.dataset.klinePick || "";
  lookupKlineChart();
});

function lookupKlineChart() {
  const input = $("klineLookupInput"), panel = $("klineLookupPanel");
  if (!input || !panel) return;
  let symbol = input.value.normalize("NFKC").trim().toUpperCase();
  if (/^(加權|加權指數|大盤|TSE|TWII|\^TWII)$/.test(symbol)) symbol = "TAIEX";
  if (!/^[0-9A-Z]{2,10}(\.(TW|TWO))?$/.test(symbol)) {
    input.focus();
    panel.innerHTML = `<p role="alert" class="kline-chart-note" style="color:#b91c1c;">請輸入台股代號，例如 2330 或 6488.TWO。</p>`;
    return;
  }
  input.value = symbol;
  panel.innerHTML = klineChartBlock(symbol, "lookup", true, `📈 ${symbol === "TAIEX" ? "加權指數" : escapeHtml(symbol)}｜日線與週線 K 線圖`);
  panel.focus({preventScroll:true});
  input.scrollIntoView({block:"start",behavior:"instant"});
  const box = panel.querySelector(".kline-chart-box");
  if (box) loadKlineChart(box);
}

let contextRequest, contextUntil = 0;
function marketContext() {
  if (Date.now() >= contextUntil) {
    contextUntil = Date.now() + 120000;
    const read=path=>fetch(path,{cache:"no-store",signal:AbortSignal.timeout(14000)}).then(readJson).catch(()=>null);
    contextRequest=Promise.all([read("/api/market-context"),read("/api/chips"),read("/api/etf/screen")])
      .then(([market,chips,etf])=>({...market,chips,etf}));
  }
  return contextRequest;
}

let scanVersion = 0, scanRunning = false, latestSignalState = null, lastSignalSlot = "";
function resetSignalScan() {
  scanVersion++;
  scanRunning = false;
  if (!$("signalGo")) return;
  $("signalGo").disabled = false;
  latestSignalState = null;
  $("signalRows").replaceChildren();
  $("signalStatus").textContent = "";
}

function scanItems(group,state) {
  return signalUniverse(group,state,effectiveHoldings(),evaluationDecisionKind);
}

function lightMarkup(item,state,chart,ctx=chart?.context) {
  if (chart?.symbol === "TAIEX") {
    const [color,reason]=technicalLight(chart,true);
    return `<div class="stock-lights"><span class="stock-light ${color}"><b>技術面 · ${signalColors[color]}</b> ${escapeHtml(reason)}</span></div>`;
  }
  const chip=chipLight(chart?.symbol||item?.symbol,ctx,chart?.as_of);
  const lights=stockLights(item,state,chart,taipeiDateString(),ctx);
  const isFund=/^00/.test(String(chart?.symbol||item?.symbol||""));
  const badge=(label,[color,reason])=>`<span class="stock-light ${color}"><b>${label} · ${signalColors[color]}</b> ${escapeHtml(reason)}</span>`;
  return `<div class="stock-lights">${badge(isFund?"ETF 體質":"基本面",lights.fundamental)}${badge("技術面",lights.technical)}${badge("籌碼面",chip)}</div>
    <dl class="light-plan"><div><dt>還沒買</dt><dd>${escapeHtml(lights.plan.buy)}</dd></div><div><dt>已經持有</dt><dd>${escapeHtml(lights.plan.hold)}</dd></div>${lights.plan.watch?`<div><dt>關鍵價位</dt><dd>${escapeHtml(lights.plan.watch)}</dd></div>`:""}${lights.plan.long?`<div><dt>長線支撐</dt><dd>${escapeHtml(lights.plan.long)}</dd></div>`:""}</dl>
    <div class="light-action">評估 ${escapeHtml(item?.as_of||"—")} · K 線 ${escapeHtml(chart?.as_of||"—")}${chart?.last_bar_partial?"（暫定）":""}</div>`;
}

async function scanSignals() {
  if (scanRunning) return;
  const group = $("signalGroup").value, version = ++scanVersion;
  const rows = $("signalRows"), status = $("signalStatus");
  scanRunning = $("signalGo").disabled = true;
  status.textContent = "更新名單中…";
  const state = await fetchValueCurrent(true).catch(()=>null);
  if (version !== scanVersion) return;
  latestSignalState = state;
  const items = new Map();
  for (const item of scanItems(group,state)) {
    const symbol = String(item.symbol || "").trim().toUpperCase();
    if (/^[0-9A-Z]{2,10}(\.(TW|TWO))?$/.test(symbol)) items.set(symbol, item);
  }
  rows.replaceChildren();
  if (!items.size) {
    scanRunning = $("signalGo").disabled = false;
    status.textContent = group === "holding" ? "沒有可用的持股，請確認庫存或手動清單。" : "沒有符合條件的標的，或最新評估尚未完成。";
    return;
  }
  const queue = [...items], context = marketContext();
  let done = 0, errors = 0;
  const stamp = `${brokerPositionsEnabled && !brokerInventory && ["holding","all"].includes(group)?"券商持股未確認 · ":""}評估日 ${state?.as_of || "未取得"}${state?.freshness?.status==="current" ? "" : " · 名單待更新"}`;
  const progress = () => { status.textContent = `${stamp} · 已掃描 ${done}/${items.size} · 失敗 ${errors} · ${new Date().toLocaleTimeString("zh-TW",{timeZone:"Asia/Taipei"})} 台北`; };
  progress();
  async function worker() {
    while (version === scanVersion && queue.length) {
      const [symbol,item] = queue.shift();
      const line = document.createElement("article"), button = document.createElement("button");
      button.type = "button";
      button.dataset.klinePick = symbol;
      button.textContent = [symbol,item.name,item.groups.join("／"),item.decision].filter(Boolean).join(" ");
      line.append(button);
      try {
        delete klineChartCache[symbol];
        const [chart,ctx] = await Promise.all([fetchKlineChart(symbol),context]);
        if (version !== scanVersion) return;
        const a = technicalAlert(chart,ctx,taipeiDateString());
        line.insertAdjacentHTML("beforeend",lightMarkup(item,state,chart,ctx));
        emitMarketNotice(chart,a);
        const head = document.createElement("strong");
        head.textContent = a.title.startsWith("進場觀察") && (group === "holding" || evaluationDecisionKind(item) !== "accumulate")
          ? "技術轉強｜請另核對今日買進條件" : a.title;
        line.append(head);
        const detail = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "缺口、均線、KD 與外資";
        detail.append(summary);
        line.append(detail);
        for (const text of [`日線 ${chart.as_of}｜${a.day}`,`週線含本週｜${a.week}`,a.flow]) {
          const p = document.createElement("div");
          p.textContent = text;
          detail.append(p);
        }
        for (const box of document.querySelectorAll(".kline-chart-box[open]")) {
          if (box.dataset.symbol !== symbol) continue;
          const body = box.querySelector(".kline-chart-body");
          if (body) renderKlineChartInto(body,{...chart,context:ctx,signalState:state},body.querySelector("button[data-tf].active")?.dataset.tf||"daily");
        }
      } catch {
        if (version !== scanVersion) return;
        errors++;
        line.insertAdjacentHTML("beforeend",lightMarkup(item,state,null));
        line.append("行情暫時無法取得");
      }
      rows.append(line);
      done++;
      progress();
    }
  }
  try { await Promise.all([worker(),worker()]); }
  finally { if (version === scanVersion) scanRunning = $("signalGo").disabled = false; }
}

const seenSignals=new Set();
function emitMarketNotice(chart,analysis) {
  const today=taipeiDateString();
  if (chart.as_of!==today || chart.trade_confirmed!==true) return;
  const event={events:[]};
  const active=$("fastSymbol")?.value?.split(".")[0];
  if ($("fastWatch")?.checked && active===chart.symbol.split(".")[0]) {
    event.events=priceEvents(chart,today,Number($("watchUpper").value),Number($("watchLower").value));
  }
  if (analysis.risk) event.events.push("技術轉弱");
  else if (analysis.rebound) event.events.push("技術轉強待確認");
  // Keep the quoted price in the message, but deduplicate by threshold.
  const key=e=>[today,chart.symbol,e.replace(/^成交價 [^ ]+ /,"")].join("|");
  const fresh=event.events.filter(e=>!seenSignals.has(key(e)));
  if (!fresh.length) return;
  fresh.forEach(e=>seenSignals.add(key(e)));
  const message=`${chart.symbol} ${chart.last_bar_partial?"盤中暫定":"收盤"} · ${fresh.join("、")}`;
  if ($("latestSignal")) $("latestSignal").textContent="本頁最近提醒　"+message;
  if (browserStore.getItem("quote-notify")==="on" && window.Notification?.permission==="granted") {
    try { new Notification("台股觀察",{body:message,tag:"stock-"+chart.symbol}); } catch { $("noticeInfo").textContent="此裝置只支援頁內提醒"; }
  }
}
$("noticeToggle")?.addEventListener("click",async()=>{
  if (browserStore.getItem("quote-notify")==="on") {
    browserStore.setItem("quote-notify","off");
    $("noticeToggle").textContent="開啟瀏覽器通知";
    $("noticeInfo").textContent="已關閉";
    return;
  }
  if (!window.Notification || await Notification.requestPermission()!=="granted") {
    $("noticeInfo").textContent="未取得通知權限，保留頁內提醒"; return;
  }
  browserStore.setItem("quote-notify","on");
  $("noticeToggle").textContent="關閉瀏覽器通知";
  $("noticeInfo").textContent="僅本頁開啟時通知新訊號";
});
if ($("noticeToggle") && browserStore.getItem("quote-notify")==="on") $("noticeToggle").textContent="關閉瀏覽器通知";

let watchBusy=false;
async function watchOne() {
  const symbol=$("fastSymbol")?.value;
  if (watchBusy || document.hidden || !symbol || !$("fastWatch")?.checked) return;
  watchBusy=true;
  try {
    delete klineChartCache[symbol];
    const [chart,ctx]=await Promise.all([fetchKlineChart(symbol),marketContext()]);
    if (!$("fastWatch").checked || symbol!==$("fastSymbol").value) return;
    const item=(latestSignalState||dailyValueState)?.evaluations?.find(i=>i.symbol===chart.symbol);
    $("watchResult").innerHTML=lightMarkup(item,latestSignalState||dailyValueState,chart,ctx);
    $("watchStamp").textContent=`${symbol} · ${chart.trade_confirmed===false?"未取得實際成交":chart.daily.close.at(-1)+" 元"} · 查詢 ${new Date().toLocaleTimeString("zh-TW",{timeZone:"Asia/Taipei"})}`;
    emitMarketNotice(chart,technicalAlert(chart,ctx,taipeiDateString()));
  } catch { $("watchStamp").textContent="行情未更新"; $("watchResult").replaceChildren(); }
  finally { watchBusy=false; }
}
$("fastWatch")?.addEventListener("change",()=>{
  const sym=$("fastSymbol").value.trim().toUpperCase();
  if (!/^[0-9]{4,6}[A-Z]?(\.TWO?)?$/.test(sym)) {
    $("fastWatch").checked=false; $("watchStamp").textContent="請確認代號"; return;
  }
  const upper=$("watchUpper"), lower=$("watchLower");
  if ($("fastWatch").checked && (!upper.validity.valid || !lower.validity.valid ||
    (upper.value && lower.value && Number(upper.value)<=Number(lower.value)))) {
    $("fastWatch").checked=false;
    $("watchStamp").textContent="請輸入正數，且上限須高於下限"; return;
  }
  upper.disabled=lower.disabled=$("fastWatch").checked;
  $("fastSymbol").value=sym;
  $("fastSymbol").disabled=$("fastWatch").checked;
  $("watchResult").replaceChildren(); $("watchStamp").textContent="";
  watchOne();
});
setInterval(()=>{
  const d=new Date(Date.now()+28800000),m=d.getUTCHours()*60+d.getUTCMinutes();
  if (d.getUTCDay()%6 && m>=540 && m<=810 && lastDailyRefresh?.trading_weekday!==false) watchOne();
},60000);

$("signalGo")?.addEventListener("click", () => { $("scanResults").open = true; scanSignals(); });
$("signalGroup")?.addEventListener("change", () => {
  resetSignalScan();
  if ($("signalAuto").checked) scanSignals();
});

function signalSlot() {
  const local = new Date(Date.now()+8*3600000);
  const minutes = local.getUTCHours()*60 + local.getUTCMinutes();
  if ([0,6].includes(local.getUTCDay()) || lastDailyRefresh?.trading_weekday === false) return "";
  const slot = minutes>=545 && minutes<=810 ? Math.floor(minutes/5)*5 :
    [1020,930,825].find(t=>minutes>=t);
  return slot ? local.toISOString().slice(0,10)+"-"+slot : "";
}

function pollSignals() {
  if (document.hidden || !$("signalAuto")?.checked || scanRunning) return;
  const slot=signalSlot();
  if (!slot || slot===lastSignalSlot) return;
  lastSignalSlot=slot;
  scanSignals();
}

if ($("signalAuto")) {
  const auto=$("signalAuto");
  auto.checked=browserStore.getItem("stock-auto-v1")!=="off";
  auto.addEventListener("change",()=>{
    browserStore.setItem("stock-auto-v1",auto.checked?"on":"off");
    if (auto.checked) { lastSignalSlot=signalSlot(); scanSignals(); }
    else if (scanRunning) resetSignalScan();
  });
  const initialVersion = scanVersion;
  Promise.allSettled([initialPortfolio,fetchValueCurrent()]).then(()=>{
    if (scanVersion!==initialVersion || !auto.checked) return;
    lastSignalSlot=signalSlot();
    scanSignals();
  });
  setInterval(pollSignals,30000);
  document.addEventListener("visibilitychange",pollSignals);
}
