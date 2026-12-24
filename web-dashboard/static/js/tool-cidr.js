// =========================================================================
// tool-cidr.js — CIDR / サブネットマスク計算ツール UI 制御
//   依存: cidr-calc-core.js
// =========================================================================

const PRESET_PREFIXES = [32, 30, 29, 28, 27, 26, 25, 24];

let existingEntries = []; // { label, source, cidr, networkInt, prefix, note }
let lastInfo = null;
let lastCanonicalCidr = "";
let lastAdj = { prev: null, current: null, next: null };
let toastTimer = null;

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg) {
  const toast = document.getElementById("toast");
  const msgEl = document.getElementById("toastMsg");
  if (!toast || !msgEl) return;
  msgEl.textContent = msg;
  toast.classList.add("show");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("show"), 2000);
}

async function copyValue(text, label = "値") {
  if (!text || text === "-") return;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    showToast(`${label}をコピーしました: ${text}`);
  } catch (e) {
    showToast("コピーに失敗しました");
  }
}

function copyField(elementId, label) {
  const el = document.getElementById(elementId);
  if (el) copyValue(el.textContent.trim(), label);
}

function initPrefixControls() {
  const sel = document.getElementById("prefixSelect");
  sel.innerHTML = "";
  for (let p = 0; p <= 32; p++) {
    const opt = document.createElement("option");
    opt.value = String(p);
    opt.textContent = `/${p}`;
    if (p === 29) opt.selected = true;
    sel.appendChild(opt);
  }

  const chips = document.getElementById("prefixChips");
  chips.innerHTML = PRESET_PREFIXES.map((p) => (
    `<button type="button" class="chip mono" data-prefix="${p}" onclick="applyPrefix(${p})">/${p}</button>`
  )).join("");

  const qBody = document.getElementById("quickRefBody");
  qBody.innerHTML = getCidrQuickRefTable().map((row) => (
    `<tr class="clickable" data-ref-prefix="${row.prefix}" onclick="applyPrefix(${row.prefix})">
      <td>/${row.prefix}</td>
      <td>${row.subnetMask}</td>
      <td>${row.totalAddresses.toLocaleString()}</td>
      <td>${row.usableHosts.toLocaleString()}</td>
    </tr>`
  )).join("");
}

function highlightActivePrefix(prefix) {
  document.getElementById("prefixBadge").textContent = `/${prefix}`;
  document.getElementById("prefixSelect").value = String(prefix);
  document.querySelectorAll("#prefixChips .chip").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.prefix) === prefix);
  });
  document.querySelectorAll("#quickRefBody tr").forEach((el) => {
    el.classList.toggle("active-row", Number(el.dataset.refPrefix) === prefix);
  });
}

function applyPrefix(newPrefix) {
  const input = document.getElementById("cidrInput");
  const parsed = parseCidrInput(input.value, newPrefix);
  const ipPart = parsed.valid ? parsed.ip : "100.66.31.32";
  input.value = `${ipPart}/${newPrefix}`;
  calculate();
}

function alignToCanonical() {
  if (!lastInfo) return;
  document.getElementById("cidrInput").value = lastInfo.canonicalCidr;
  calculate();
}

function onCidrInput() {
  calculate();
}

function onPrefixSelectChange() {
  const p = parseInt(document.getElementById("prefixSelect").value, 10);
  if (!isNaN(p)) applyPrefix(p);
}

function jumpToAdjacent(which) {
  const target = lastAdj[which];
  if (!target) return;
  document.getElementById("cidrInput").value = target.canonicalCidr;
  calculate();
}

function formatBinaryColored(binStr, prefix) {
  let bitIdx = 0;
  let html = "";
  for (let i = 0; i < binStr.length; i++) {
    const ch = binStr[i];
    if (ch === ".") {
      html += `<span class="bit-dot">.</span>`;
      continue;
    }
    const cls = bitIdx < prefix ? "bit-net" : "bit-host";
    html += `<span class="${cls}">${ch}</span>`;
    bitIdx++;
  }
  return html;
}

function findOverlaps(networkInt, prefix) {
  return existingEntries.filter((entry) => (
    cidrsOverlap(networkInt, prefix, entry.networkInt, entry.prefix)
  ));
}

function renderOverlapBanner(info) {
  const box = document.getElementById("overlapStatusBox");
  if (!info) {
    box.className = "status-banner warn";
    box.innerHTML = `<div class="status-banner-row"><span>有効な CIDR を入力すると既存設定との重複を確認します。</span></div>`;
    return;
  }
  if (existingEntries.length === 0) {
    box.className = "status-banner ok";
    box.innerHTML = `<div class="status-banner-row"><span>ℹ️ 比較対象の既存固定 IP / プールが登録されていません。</span></div>`;
    return;
  }

  const overlaps = findOverlaps(info.networkInt, info.prefix);
  if (overlaps.length === 0) {
    box.className = "status-banner ok";
    box.innerHTML = `<div class="status-banner-row"><span>✅ 既存設定 (${existingEntries.length}件) との重複なし</span></div>`;
    return;
  }

  const listHtml = overlaps.map((o) => (
    `<div>・<strong>${escapeHtml(o.cidr)}</strong> — ${escapeHtml(o.label)}${o.note ? ` (${escapeHtml(o.note)})` : ""}</div>`
  )).join("");
  box.className = "status-banner warn";
  box.innerHTML = `
    <div class="status-banner-row">
      <span><strong>⚠️ 既存設定と重複あり (${overlaps.length}件)</strong></span>
    </div>
    <div class="mono" style="font-size:11.5px;">${listHtml}</div>
  `;
}

function populateSplitOptions(prefix) {
  const sel = document.getElementById("splitPrefixSelect");
  const prevVal = parseInt(sel.value, 10);
  sel.innerHTML = "";
  if (prefix >= 32) {
    const opt = document.createElement("option");
    opt.value = "32";
    opt.textContent = "/32";
    sel.appendChild(opt);
    sel.disabled = true;
    return;
  }
  sel.disabled = false;
  const maxTarget = Math.min(32, prefix + 6);
  for (let p = prefix + 1; p <= maxTarget; p++) {
    const opt = document.createElement("option");
    opt.value = String(p);
    opt.textContent = `/${p}`;
    sel.appendChild(opt);
  }
  if (!isNaN(prevVal) && prevVal > prefix && prevVal <= maxTarget) {
    sel.value = String(prevVal);
  } else {
    sel.value = String(Math.min(maxTarget, prefix + 1));
  }
}

function renderSplitTable() {
  const tbody = document.getElementById("splitTableBody");
  const summary = document.getElementById("splitSummary");
  if (!lastInfo) {
    tbody.innerHTML = "";
    summary.textContent = "";
    return;
  }
  if (lastInfo.prefix >= 32) {
    summary.textContent = "/32 は最小単位（単一ホスト）のためこれ以上分割できません。";
    tbody.innerHTML = `<tr><td colspan="5" style="color:var(--text-muted); text-align:center;">分割対象なし</td></tr>`;
    return;
  }

  const targetPrefix = parseInt(document.getElementById("splitPrefixSelect").value, 10);
  const res = splitSubnet(lastInfo.networkInt, lastInfo.prefix, targetPrefix, 64);
  summary.textContent = res.truncated
    ? `${lastInfo.canonicalCidr} を /${targetPrefix} に分割: 全 ${res.totalBlocks} ブロック（先頭 64 件を表示）`
    : `${lastInfo.canonicalCidr} を /${targetPrefix} に分割: 全 ${res.totalBlocks} ブロック`;

  tbody.innerHTML = res.blocks.map((b, idx) => {
    const overlaps = findOverlaps(b.networkInt, b.prefix);
    const statusHtml = overlaps.length > 0
      ? `<span class="badge badge-warn" title="${escapeHtml(overlaps.map((o) => o.label).join(', '))}">重複 ${overlaps.length}件</span>`
      : `<span class="badge badge-ok">空き</span>`;
    return `
      <tr>
        <td>${idx + 1}</td>
        <td style="color:var(--accent-cyan); font-weight:600;">${b.cidr}</td>
        <td>${b.usableRange}</td>
        <td>${statusHtml}</td>
        <td>
          <button type="button" class="btn-copy" onclick="selectCidr('${b.cidr}')">選択</button>
          <button type="button" class="btn-copy" onclick="copyValue('${b.cidr}', 'CIDR')">コピー</button>
        </td>
      </tr>
    `;
  }).join("");
}

function selectCidr(cidr) {
  document.getElementById("cidrInput").value = cidr;
  calculate();
}

function clearResults() {
  ["resCanonical", "resCounts", "resNetwork", "resBroadcast", "resMask", "resWildcard", "resUsableRange", "resRouterHint"]
    .forEach((id) => { document.getElementById(id).textContent = "-"; });
  ["binIp", "binMask", "binNetwork"].forEach((id) => { document.getElementById(id).textContent = "-"; });
  ["adjPrevText", "adjCurText", "adjNextText"].forEach((id) => { document.getElementById(id).textContent = "-"; });
  document.getElementById("adjPrevBtn").disabled = true;
  document.getElementById("adjNextBtn").disabled = true;
  document.getElementById("splitTableBody").innerHTML = "";
  document.getElementById("splitSummary").textContent = "";
}

function calculate() {
  const inputEl = document.getElementById("cidrInput");
  const statusBox = document.getElementById("inputStatusBox");
  const fallbackPrefix = parseInt(document.getElementById("prefixSelect").value, 10);
  const parsed = parseCidrInput(inputEl.value, isNaN(fallbackPrefix) ? 29 : fallbackPrefix);

  if (!parsed.valid) {
    lastInfo = null;
    lastCanonicalCidr = "";
    statusBox.style.display = "flex";
    statusBox.className = "status-banner err";
    statusBox.innerHTML = `<span>❌ ${escapeHtml(parsed.error)}</span>`;
    clearResults();
    renderOverlapBanner(null);
    return;
  }

  const info = calcCidrInfo(parsed.ipInt, parsed.prefix);
  lastInfo = info;
  lastCanonicalCidr = info.canonicalCidr;
  highlightActivePrefix(info.prefix);

  if (!info.isCanonical) {
    statusBox.style.display = "flex";
    statusBox.className = "status-banner warn";
    statusBox.innerHTML = `
      <div class="status-banner-row">
        <span>⚠️ 入力 IP (<code class="mono">${info.inputIp}</code>) はネットワーク境界ではありません。正規 CIDR は <code class="mono"><strong>${info.canonicalCidr}</strong></code> です。</span>
        <button type="button" class="btn btn-sm" onclick="alignToCanonical()">ネットワーク境界に揃える</button>
      </div>
    `;
  } else {
    statusBox.style.display = "none";
    statusBox.innerHTML = "";
  }

  document.getElementById("resCanonical").textContent = info.canonicalCidr;
  document.getElementById("resCounts").textContent =
    `${info.totalAddresses.toLocaleString()} 個 / 利用可能 ${info.usableHosts.toLocaleString()} 個`;
  document.getElementById("resNetwork").textContent = info.network;
  document.getElementById("resBroadcast").textContent = info.broadcast;
  document.getElementById("resMask").textContent = info.subnetMask;
  document.getElementById("resWildcard").textContent = info.wildcardMask;
  document.getElementById("resUsableRange").textContent = info.usableRange;
  document.getElementById("resRouterHint").textContent = info.routerHostHint;

  // Adjacent blocks
  lastAdj = getAdjacentBlocks(info.networkInt, info.prefix);
  document.getElementById("adjCurText").textContent = lastAdj.current ? lastAdj.current.canonicalCidr : "-";
  const prevBtn = document.getElementById("adjPrevBtn");
  const nextBtn = document.getElementById("adjNextBtn");
  if (lastAdj.prev) {
    prevBtn.disabled = false;
    document.getElementById("adjPrevText").textContent = lastAdj.prev.canonicalCidr;
  } else {
    prevBtn.disabled = true;
    document.getElementById("adjPrevText").textContent = "なし";
  }
  if (lastAdj.next) {
    nextBtn.disabled = false;
    document.getElementById("adjNextText").textContent = lastAdj.next.canonicalCidr;
  } else {
    nextBtn.disabled = true;
    document.getElementById("adjNextText").textContent = "なし";
  }

  // Binary representation
  document.getElementById("binIp").innerHTML = formatBinaryColored(info.ipBinary, info.prefix);
  document.getElementById("binMask").innerHTML = formatBinaryColored(info.maskBinary, info.prefix);
  document.getElementById("binNetwork").innerHTML = formatBinaryColored(info.networkBinary, info.prefix);

  // Overlap & Split
  renderOverlapBanner(info);
  populateSplitOptions(info.prefix);
  renderSplitTable();
}

function collectExistingEntriesFromConfig(cfg) {
  const entries = [];
  if (!cfg || typeof cfg !== "object") return entries;

  const pushEntry = (rawIp, label, source, note = "") => {
    const s = String(rawIp || "").trim();
    if (!s || s === "-" || s === "*") return;
    const parsed = parseCidrInput(s, 32);
    if (!parsed.valid) return;
    const info = calcCidrInfo(parsed.ipInt, parsed.prefix);
    entries.push({
      label,
      source,
      cidr: info.canonicalCidr,
      networkInt: info.networkInt,
      prefix: info.prefix,
      note: String(note || "").trim(),
    });
  };

  // IPoE (MAP-E) 動的IPプール
  const brPool = cfg.ipoe_common?.MAPE_DYN_IPV4_POOL;
  if (brPool) {
    pushEntry(brPool, "MAP-E 動的プール", "pool", "MAPE_DYN_IPV4_POOL");
  }

  // IPoE (MAP-E) 固定IP一覧
  const staticIps = cfg.ipoe_common?.static_ips;
  if (Array.isArray(staticIps)) {
    staticIps.forEach((row) => {
      if (row && row.ip) {
        pushEntry(row.ip, `VLAN ${row.vlan || "?"}`, "ipoe", row.note || "");
      }
    });
  }

  // PPPoE プール & 固定IPユーザー
  const pppoePool = cfg.low_layer?.PPPOE_IP_POOL || cfg.pppoe?.ip_pool || cfg.pppoe?.PPPOE_IP_POOL;
  if (pppoePool) {
    pushEntry(pppoePool, "PPPoE 動的プール", "pool", "PPPOE_IP_POOL");
  }
  const pppoeUsers = cfg.pppoe?.users;
  if (Array.isArray(pppoeUsers)) {
    pppoeUsers.forEach((u) => {
      if (u && u.ip) {
        pushEntry(u.ip, `PPPoE ${u.username || "?"}`, "pppoe", u.note || "");
      }
    });
  }

  return entries;
}

function renderExistingChips() {
  const wrap = document.getElementById("existingChips");
  const badge = document.getElementById("existingCountBadge");
  badge.textContent = `${existingEntries.length}件`;
  if (existingEntries.length === 0) {
    wrap.innerHTML = `<span class="input-hint">登録済みの固定 IP / プールはありません。</span>`;
    return;
  }
  wrap.innerHTML = existingEntries.map((e) => (
    `<button type="button" class="chip chip-existing mono" onclick="selectCidr('${e.cidr}')" title="${escapeHtml(e.note || e.label)}">
      <span>${escapeHtml(e.cidr)}</span>
      <span class="chip-note">${escapeHtml(e.label)}</span>
    </button>`
  )).join("");
}

async function loadExistingConfig(showToastMsg = false) {
  try {
    const res = await fetch("/api/config");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const live = data.live || {};
    existingEntries = collectExistingEntriesFromConfig(live);
    renderExistingChips();
    calculate();
    if (showToastMsg) showToast(`既存設定を再読込しました (${existingEntries.length}件)`);
  } catch (e) {
    existingEntries = [];
    document.getElementById("existingChips").innerHTML =
      `<span class="input-hint">既存設定の取得に失敗しました（計算機能は引き続き利用できます）</span>`;
    calculate();
    if (showToastMsg) showToast("既存設定の読み込みに失敗しました");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initPrefixControls();
  const params = new URLSearchParams(window.location.search);
  const queryCidr = (params.get("cidr") || "").trim();
  if (queryCidr) {
    document.getElementById("cidrInput").value = queryCidr;
  }
  calculate();
  loadExistingConfig(false);
});
