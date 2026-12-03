// =============================================================================
// config-editor.js — 設定エディター共通制御
//   Config Modal 開閉 / タブ切り替え / アコーディオン
//   フォームバインド / ステージング / ソート共通
//   バリデーション / Apply / Reset / Discard / コンテナ再起動
//   PPPoE / IPoE 個別機能は config-pppoe.js / config-ipoe.js に分離
//   依存: loadData() (main.js)
// =============================================================================
let currentConfigLive = null;
let currentConfigStaging = null;
let isConfigDirty = false;
let configDebounceTimer = null;
let activeConfigPanel = 1;
let lastApplySuccess = false;

function closeConfigModal() {
  window.close();
}

function notifyReloadData() {
  if (typeof loadData === 'function') {
    try { loadData(true); } catch (e) {}
  }
  if (window.opener && typeof window.opener.loadData === 'function') {
    try { window.opener.loadData(true); } catch (e) {}
  }
}

function switchConfigTab(panelIndex) {
  activeConfigPanel = panelIndex;
  const tabBtns = document.querySelectorAll('.config-tab-btn');
  tabBtns.forEach((btn, idx) => {
    if (idx + 1 === panelIndex) {
      btn.classList.add('active');
    } else {
      btn.classList.remove('active');
    }
  });

  const panels = document.querySelectorAll('.config-tab-panel');
  panels.forEach((panel, idx) => {
    if (idx + 1 === panelIndex) {
      panel.classList.add('active');
    } else {
      panel.classList.remove('active');
    }
  });

  if (panelIndex === 2) {
    renderPPPoEConfigTab();
  } else if (panelIndex === 3) {
    renderStaticIPTable('ipoe', currentConfigStaging?.ipoe_common?.static_ips || []);
  }
}

function toggleAccordion(id) {
  const el = document.getElementById(id);
  if (el) el.classList.toggle('open');
}

async function loadConfigData() {
  try {
    const res = await fetch('/api/config');
    if (!res.ok) throw new Error('Failed to load config');
    const data = await res.json();
    currentConfigLive = data.live || {};
    currentConfigStaging = data.staging || {};
    const hasPending = !!data.has_pending_changes;

    bindConfigToForm(currentConfigStaging);
    updateConfigUIState(hasPending);
  } catch (err) {
    console.error('Error loading config:', err);
    showToast('設定の読み込みに失敗しました: ' + err.message, false);
  }
}

function updateConfigUIState(hasPending) {
  isConfigDirty = hasPending;
  const discardBtn = document.getElementById('btnConfigDiscard');
  const applyBtn = document.getElementById('btnConfigApply');
  const syncBadge = document.getElementById('configSyncBadge');
  const headerDot = document.getElementById('headerConfigDot');

  if (hasPending) {
    discardBtn.style.display = 'inline-flex';
    applyBtn.classList.add('dirty');
    syncBadge.className = 'config-sync-badge pending';
    syncBadge.textContent = '⚠️ 未反映の変更あり';
    if (headerDot) headerDot.style.display = 'inline-block';
  } else {
    discardBtn.style.display = 'none';
    applyBtn.classList.remove('dirty');
    syncBadge.className = 'config-sync-badge synced';
    syncBadge.textContent = '● 稼働設定と同期中';
    if (headerDot) headerDot.style.display = 'none';
  }
}

function isValidDDNSHostname(val) {
  if (!val || val.trim() === '' || val.trim() === '-') return true; // 空欄・未指定は正常
  const trimmed = val.trim().replace(/\.$/, ''); // 末尾ドットは除去して判定
  if (trimmed.length < 3 || trimmed.length > 253) return false;
  // @, 空白, 全角, 特殊記号が含まれているかチェック
  if (/[@_\s]/.test(trimmed)) return false;
  // 非ASCII文字 (全角など) が含まれているかチェック
  if (/[^\x20-\x7E]/.test(trimmed)) return false;

  const parts = trimmed.split('.');
  if (parts.length < 2) return false; // 最低2ラベル必要 (例: host.domain)
  const labelRegex = /^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/;
  return parts.every(p => labelRegex.test(p));
}

function validateDDNSInput(inputEl) {
  if (!inputEl) return;
  const val = inputEl.value;
  const isValid = isValidDDNSHostname(val);
  if (isValid) {
    inputEl.classList.remove('input-invalid');
    inputEl.title = '';
  } else {
    inputEl.classList.add('input-invalid');
    inputEl.title = '⚠️ 不適切なDDNSホスト名です。英数字、ハイフン、ドットのみ使用可能です（@や全角、アンダースコア等の記号は不可。例: router1.example.jp）';
  }
}

function validatePPPoEIPPool(inputEl) {
  if (!inputEl) return;
  const val = inputEl.value.trim();
  if (!val) {
    // 空欄は有効 (プールなし)
    inputEl.classList.remove('input-invalid');
    inputEl.title = '';
    return;
  }
  const cidrRe = /^(\d{1,3}\.){3}\d{1,3}\/(\d{1,2})$/;
  let valid = false;
  if (cidrRe.test(val)) {
    const [ipPart, prefixPart] = val.split('/');
    const octets = ipPart.split('.').map(Number);
    const prefix = parseInt(prefixPart, 10);
    if (octets.every(o => o >= 0 && o <= 255) && prefix >= 0 && prefix <= 32) {
      valid = true;
    }
  }
  if (valid) {
    inputEl.classList.remove('input-invalid');
    inputEl.title = '';
  } else {
    inputEl.classList.add('input-invalid');
    inputEl.title = '⚠️ CIDR 形式で入力してください（例: 10.9.0.0/24）';
  }
}

function getAllConfiguredVlans() {
  const low = (currentConfigStaging && currentConfigStaging.low_layer) ? currentConfigStaging.low_layer : {};
  const vlanMap = new Map(); // vlanId -> typeLabel

  const parseAndAdd = (field, label) => {
    const el = document.getElementById(`cfg_${field}`);
    const val = (el ? el.value : (low[field] || '')).trim();
    if (val) {
      val.split(/[\s,]+/).forEach(v => {
        const cleanV = v.trim();
        if (cleanV && /^\d+$/.test(cleanV)) {
          if (!vlanMap.has(cleanV)) {
            vlanMap.set(cleanV, label);
          }
        }
      });
    }
  };

  parseAndAdd('SLAAC_DYN_VLANS', 'SLAAC動的');
  parseAndAdd('PD_DYN_VLANS', 'DHCP-PD動的');
  parseAndAdd('SLAAC_FIX_VLANS', 'SLAAC固定');
  parseAndAdd('PD_FIX_VLANS', 'DHCP-PD固定');
  parseAndAdd('HGW_VLANS', 'HGW動的');
  parseAndAdd('HGW_FIX_VLANS', 'HGW固定');
  parseAndAdd('PPPOE_VLANS', 'PPPoE');

  return Array.from(vlanMap.entries())
    .map(([vlan, type]) => ({ vlan, type, num: parseInt(vlan, 10) }))
    .sort((a, b) => a.num - b.num);
}

function getConfiguredStaticIPVlans() {
  const ll = currentConfigStaging?.low_layer || {};
  const vlanMap = new Map();

  const parseAndAdd = (key, label, isDynamic) => {
    const el = document.getElementById(`cfg_${key}`);
    const val = (el ? el.value : (ll[key] || '')).trim();
    if (val) {
      val.split(/[\s,]+/).forEach(v => {
        const cleanV = v.trim();
        if (cleanV && /^\d+$/.test(cleanV)) {
          if (!vlanMap.has(cleanV)) {
            vlanMap.set(cleanV, { type: label, isDynamic });
          }
        }
      });
    }
  };

  parseAndAdd('SLAAC_DYN_VLANS', 'SLAAC動的', true);
  parseAndAdd('PD_DYN_VLANS', 'DHCP-PD動的', true);
  parseAndAdd('SLAAC_FIX_VLANS', 'SLAAC固定', false);
  parseAndAdd('PD_FIX_VLANS', 'DHCP-PD固定', false);
  parseAndAdd('HGW_VLANS', 'HGW動的', true);
  parseAndAdd('HGW_FIX_VLANS', 'HGW固定', false);

  return Array.from(vlanMap.entries())
    .map(([vlan, info]) => ({ vlan, type: info.type, isDynamic: info.isDynamic, num: parseInt(vlan, 10) }))
    .sort((a, b) => a.num - b.num);
}

function bindConfigToForm(cfg) {
  if (!cfg) return;

  // 1. Low Layer
  const ll = cfg.low_layer || {};
  [
    'PPPOE_VLANS', 'SLAAC_DYN_VLANS', 'PD_DYN_VLANS', 'SLAAC_FIX_VLANS', 'PD_FIX_VLANS',
    'HGW_VLANS', 'HGW_FIX_VLANS',
    'MAPE_IF', 'PPPOE_SERVER_BASE_IP', 'PPPOE_IP_POOL', 'MGT_IF', 'MGT_IP', 'MGT_GW',
    'WEB_DASHBOARD_PORT', 'SYSTEM_DNS', 'SYSTEM_NTP', 'DOMAIN'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = ll[k] ?? '';
  });
  // IPプール入力欄の初期バリデーション
  const poolEl = document.getElementById('cfg_PPPOE_IP_POOL');
  if (poolEl) validatePPPoEIPPool(poolEl);
  const elNat = document.getElementById('cfg_NAT_ENABLED');
  if (elNat) {
    elNat.checked = (ll.NAT_ENABLED === '1' || ll.NAT_ENABLED === true || ll.NAT_ENABLED === 1);
  }

  // 2. PPPoE
  renderPPPoEConfigTab();
  if (typeof pppoeEditMode !== 'undefined' && pppoeEditMode === 'csv') {
    const pppoeCsvEl = document.getElementById('cfg_pppoe_users_csv_textarea');
    if (pppoeCsvEl) pppoeCsvEl.value = formatPPPoEUsersToCSV(getPPPoECommonUsers());
  }

  // 3. IPoE Common
  const ipoe = cfg.ipoe_common || {};
  [
    'BR_IPV4_POOL', 'BASE_SUBNET', 'BR_PREFIX', 'BR_IPV4_ADDR', 'BR_GATEWAY',
    'BR_IF', 'PROV_IF', 'MAPE_DOMAIN_SEARCH', 'MAPE_PROV_PREFIX'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) {
      if (k === 'BR_GATEWAY') {
        el.value = ipoe[k] ?? '::ff0a';
      } else {
        el.value = ipoe[k] ?? '';
      }
    }
  });
  const staticList = ipoe.static_ips || [];
  renderStaticIPTable('ipoe', staticList);
  if (typeof ipoeEditMode !== 'undefined' && ipoeEditMode === 'csv') {
    const ipoeCsvEl = document.getElementById('cfg_ipoe_static_csv_textarea');
    if (ipoeCsvEl) ipoeCsvEl.value = formatIPoEStaticToCSV(staticList);
  }

  // 4. SLAAC
  const slaac = cfg.slaac || {};
  [
    'SLAAC_BR_BASE', 'SLAAC_FIX_BR_PREFIX'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = slaac[k] ?? '';
  });

  // 5. DHCP-PD
  const pd = cfg.dhcp_pd || {};
  [
    'PD_POOL', 'PD_FIX_POOL'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = pd[k] ?? '';
  });

  // 6. HGW
  const hgw = cfg.hgw || {};
  [
    'HGW_BR_BASE', 'HGW_FIX_BR_BASE'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = hgw[k] ?? '';
  });

  renderIPoEVlanBanner(cfg);
  updateConfigCurrentValueDisplays();
}

function renderIPoEVlanBanner(cfg) {
  const container = document.getElementById('cfg_ipoe_vlan_banner');
  if (!container) return;
  const ll = cfg?.low_layer || {};
  const modeConfigs = [
    { label: 'SLAAC 動的', l1: 'SLAAC', l2: '動的', key: 'SLAAC_DYN_VLANS' },
    { label: 'DHCP-PD 動的', l1: 'DHCP-PD', l2: '動的', key: 'PD_DYN_VLANS' },
    { label: 'SLAAC 固定', l1: 'SLAAC', l2: '固定', key: 'SLAAC_FIX_VLANS' },
    { label: 'DHCP-PD 固定', l1: 'DHCP-PD', l2: '固定', key: 'PD_FIX_VLANS' },
    { label: 'HGW 動的', l1: 'HGW', l2: '動的', key: 'HGW_VLANS' },
    { label: 'HGW 固定', l1: 'HGW', l2: '固定', key: 'HGW_FIX_VLANS' }
  ];
  container.innerHTML = modeConfigs.map(m => {
    const rawVal = (ll[m.key] || '').trim();
    const vList = rawVal ? rawVal.split(/[\s,]+/).filter(Boolean) : [];
    const vlanDisplay = vList.length > 0 ? vList.join(', ') : '(未割当)';
    const badgeStyle = typeof getServiceBadgeStyle === 'function' ? getServiceBadgeStyle(m.label) : '';
    return `
        <div class="server-info-item">
          <span class="server-ac-badge server-ac-badge--2tier" style="${badgeStyle}">
            <span class="badge-tier-main">${m.l1}</span>
            <span class="badge-tier-sub">${m.l2}</span>
          </span>
          <span class="server-detail">VLAN: <strong style="color:var(--accent-cyan);">${vlanDisplay}</strong></span>
        </div>
      `;
  }).join('');
}

/* === Config editor table sorting === */
const configSortState = {
  pppoeSrv: { col: '', asc: true },
  pppoeUsr: { col: '', asc: true },
  ipoeStatic: { col: '', asc: true },
};

// 元の配列インデックスを保持したままソートした (item, idx) リストを返す
function sortStagedList(list, sortState) {
  const pairs = (list || []).map((item, i) => ({ item, idx: i }));
  if (!sortState || !sortState.col) return pairs;
  const col = sortState.col;
  pairs.sort((a, b) => {
    let va = a.item[col] ?? '';
    let vb = b.item[col] ?? '';
    if (col === 'ip' || col === 'server_ip') {
      va = ipToNumber(a.item[col]);
      vb = ipToNumber(b.item[col]);
    } else if (col === 'vlan') {
      va = parseInt(va, 10) || 0;
      vb = parseInt(vb, 10) || 0;
    } else {
      va = String(va).toLowerCase();
      vb = String(vb).toLowerCase();
    }
    if (va < vb) return sortState.asc ? -1 : 1;
    if (va > vb) return sortState.asc ? 1 : -1;
    return 0;
  });
  return pairs;
}

const CONFIG_SORT_PREFIX = { pppoeSrv: 'srv', pppoeUsr: 'usr', ipoeStatic: 'static' };

function sortConfigTable(tableKey, col) {
  const st = configSortState[tableKey];
  if (!st) return;
  if (st.col === col) {
    st.asc = !st.asc;
  } else {
    st.col = col;
    st.asc = true;
  }
  updateConfigSortIndicators();

  if (tableKey === 'pppoeSrv') {
    renderPPPoEConfigTab();
  } else if (tableKey === 'pppoeUsr') {
    const list = getPPPoECommonUsers();
    if (list.length > 1) {
      const sortedPairs = sortStagedList(list, st);
      const changed = sortedPairs.some((p, i) => p.idx !== i);
      if (changed) {
        currentConfigStaging.pppoe.users = sortedPairs.map(p => p.item);
        renderPPPoEUsersTable();
        onConfigInputChanged();
      } else {
        renderPPPoEUsersTable();
      }
    } else {
      renderPPPoEUsersTable();
    }
  } else if (tableKey === 'ipoeStatic') {
    const list = currentConfigStaging?.ipoe_common?.static_ips;
    if (Array.isArray(list) && list.length > 1) {
      const sortedPairs = sortStagedList(list, st);
      const changed = sortedPairs.some((p, i) => p.idx !== i);
      if (changed) {
        currentConfigStaging.ipoe_common.static_ips = sortedPairs.map(p => p.item);
        renderStaticIPTable('ipoe', currentConfigStaging.ipoe_common.static_ips);
        onConfigInputChanged();
      } else {
        renderStaticIPTable('ipoe', list);
      }
    } else {
      renderStaticIPTable('ipoe', list || []);
    }
  }
}

function updateConfigSortIndicators() {
  const fields = {
    pppoeSrv: ['name'],
    pppoeUsr: ['username', 'password', 'ip', 'service_name', 'ddns_v4', 'note'],
    ipoeStatic: ['vlan', 'ip', 'ddns_v6', 'ddns_v4', 'note'],
  };
  Object.keys(fields).forEach(tk => {
    const st = configSortState[tk];
    fields[tk].forEach(col => {
      const ind = document.getElementById(`${CONFIG_SORT_PREFIX[tk]}Ind-${col}`);
      if (ind) {
        ind.textContent = (st.col === col) ? (st.asc ? ' ▲' : ' ▼') : '';
      }
    });
  });
}

function readFormValuesToStaging() {
  if (!currentConfigStaging) currentConfigStaging = {};
  if (!currentConfigStaging.low_layer) currentConfigStaging.low_layer = {};
  if (!currentConfigStaging.ipoe_common) currentConfigStaging.ipoe_common = {};
  if (!currentConfigStaging.slaac) currentConfigStaging.slaac = {};
  if (!currentConfigStaging.dhcp_pd) currentConfigStaging.dhcp_pd = {};

  // 1. Low Layer
  [
    'PPPOE_VLANS', 'SLAAC_DYN_VLANS', 'PD_DYN_VLANS', 'SLAAC_FIX_VLANS', 'PD_FIX_VLANS',
    'HGW_VLANS', 'HGW_FIX_VLANS',
    'MAPE_IF', 'PPPOE_SERVER_BASE_IP', 'PPPOE_IP_POOL', 'MGT_IF', 'MGT_IP', 'MGT_GW',
    'WEB_DASHBOARD_PORT', 'SYSTEM_DNS', 'SYSTEM_NTP', 'DOMAIN'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.low_layer[k] = el.value.trim();
  });
  const elNatForm = document.getElementById('cfg_NAT_ENABLED');
  if (elNatForm) {
    currentConfigStaging.low_layer.NAT_ENABLED = elNatForm.checked ? '1' : '0';
  }

  // 3. IPoE Common
  [
    'BR_IPV4_POOL', 'BASE_SUBNET', 'BR_PREFIX', 'BR_IPV4_ADDR', 'BR_GATEWAY',
    'BR_IF', 'PROV_IF', 'MAPE_DOMAIN_SEARCH', 'MAPE_PROV_PREFIX'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.ipoe_common[k] = el.value.trim();
  });

  // 4. SLAAC
  [
    'SLAAC_BR_BASE', 'SLAAC_FIX_BR_PREFIX'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.slaac[k] = el.value.trim();
  });

  // 5. DHCP-PD
  [
    'PD_POOL', 'PD_FIX_POOL'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.dhcp_pd[k] = el.value.trim();
  });

  // 6. HGW
  if (!currentConfigStaging.hgw) currentConfigStaging.hgw = {};
  [
    'HGW_BR_BASE', 'HGW_FIX_BR_BASE'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.hgw[k] = el.value.trim();
  });

  // PPPoE CSV 編集モードが開かれている場合はテキストエリアの内容を同期
  if (typeof pppoeEditMode !== 'undefined' && pppoeEditMode === 'csv') {
    const textarea = document.getElementById('cfg_pppoe_users_csv_textarea');
    if (textarea) {
      const parsedUsers = parsePPPoEUsersFromCSV(textarea.value);
      if (!currentConfigStaging.pppoe) currentConfigStaging.pppoe = {};
      currentConfigStaging.pppoe.users = parsedUsers;
    }
  }

  // IPoE CSV 編集モードが開かれている場合はテキストエリアの内容を同期
  if (typeof ipoeEditMode !== 'undefined' && ipoeEditMode === 'csv') {
    const textarea = document.getElementById('cfg_ipoe_static_csv_textarea');
    if (textarea) {
      if (!currentConfigStaging.ipoe_common) currentConfigStaging.ipoe_common = {};
      currentConfigStaging.ipoe_common.static_ips = parseIPoEStaticFromCSV(textarea.value);
    }
  }
}

function onConfigInputChanged() {
  readFormValuesToStaging();
  renderIPoEVlanBanner(currentConfigStaging);
  updateStaticIPVlanSelects();
  updateConfigCurrentValueDisplays();
  updateConfigUIState(true);

  if (configDebounceTimer) clearTimeout(configDebounceTimer);
  configDebounceTimer = setTimeout(async () => {
    try {
      const res = await fetch('/api/config/stage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(currentConfigStaging)
      });
      const ret = await res.json();
      updateConfigUIState(!!ret.has_pending_changes);
    } catch (e) {
      console.error('Failed to auto-stage config:', e);
    }
  }, 500);
}

// Reset (Template Initialize) Modal & Action
function promptResetConfig() {
  document.getElementById('resetConfirmModal').style.display = 'flex';
}
async function executeResetConfig() {
  document.getElementById('resetConfirmModal').style.display = 'none';
  try {
    const res = await fetch('/api/config/template');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const tmpl = data.template;
    if (!tmpl) throw new Error('No template data returned');

    // テンプレートをステージングとして採用
    currentConfigStaging = tmpl;

    // ステージングをサーバーへ送信
    await fetch('/api/config/stage', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(currentConfigStaging)
    });

    // フォームを再描画
    bindConfigToForm(currentConfigStaging);
    updateConfigUIState(true);
  } catch (e) {
    alert('設定の初期化に失敗しました: ' + e.message);
    console.error('Reset config error:', e);
  }
}

// Discard Modal & Action
function promptDiscardConfig() {
  document.getElementById('discardConfirmModal').style.display = 'flex';
}
function closeDiscardConfirmModal() {
  document.getElementById('discardConfirmModal').style.display = 'none';
}
async function executeDiscardConfig() {
  closeDiscardConfirmModal();
  try {
    const res = await fetch('/api/config/discard', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    const ret = await res.json();
    if (ret.success) {
      currentConfigLive = ret.config;
      currentConfigStaging = JSON.parse(JSON.stringify(ret.config));
      bindConfigToForm(currentConfigStaging);
      updateConfigUIState(false);
      showToast('設定を現在稼働中の状態に戻しました');
    } else {
      showToast('設定のリセットに失敗しました', false);
    }
  } catch (err) {
    showToast('エラー: ' + err.message, false);
  }
}

// Config Validation
function validateConfigData(config) {
  const errors = [];
  if (!config) return ['設定データが存在しません。'];

  // 1. PPPoE 設定
  const pppoe = config.pppoe || {};

  // サービス定義
  const instances = Array.isArray(pppoe.server_instances) ? pppoe.server_instances : [];
  const seenSvcs = new Set();
  instances.forEach((s, idx) => {
    let name = (s.name || '').trim().replace(/\s+/g, '_');
    s.name = name;
    const rowNum = idx + 1;
    if (!name) {
      errors.push(`PPPoE サービス定義: ${rowNum}行目の Service-Name が未入力です。`);
    } else if (!/^[a-zA-Z0-9_-]+$/.test(name)) {
      errors.push(`PPPoE サービス定義: Service-Name「${name}」に使用できない不正な文字が含まれています。半角英数字、アンダースコア（_）、ハイフン（-）を使用してください（例: Flets_VPN_west）。`);
    } else if (seenSvcs.has(name.toLowerCase())) {
      errors.push(`PPPoE サービス定義: Service-Name「${name}」が重複しています。`);
    } else {
      seenSvcs.add(name.toLowerCase());
    }
  });

  // ユーザー設定
  const users = Array.isArray(pppoe.users) ? pppoe.users : [];
  const seenUnames = new Set();
  users.forEach((u, idx) => {
    const uname = (u.username || '').trim();
    const pwd = (u.password || '').trim();
    const ip = (u.ip || '').trim();
    let srv = (u.service_name || u.ac_name || '*').trim().replace(/\s+/g, '_');
    u.service_name = srv;
    u.ac_name = srv;
    const note = (u.note || '').trim();
    const ddns = (u.ddns_v4 || '').trim();
    const rowNum = idx + 1;

    // すべて空欄の行は入力意図がないため読み飛ばす
    if (!uname && !pwd && !ip && !note && !ddns) return;

    // IP 欄が '*' または空欄の場合はプール払い出し指定 -> バリデーションスキップ
    const isPoolUser = (ip === '*' || ip === '');

    const missing = [];
    if (!uname) missing.push('ユーザー名');
    if (!pwd) missing.push('パスワード');
    if (!ip && !isPoolUser) missing.push('クライアントIP');

    if (missing.length > 0) {
      const target = uname ? `ユーザー「${uname}」` : `${rowNum}行目`;
      errors.push(`PPPoE 認証情報: ${target} の必須項目（${missing.join(', ')}）が未入力です。`);
    } else if (uname) {
      if (seenUnames.has(uname)) {
        errors.push(`PPPoE 認証情報: ユーザー名「${uname}」が重複しています。`);
      }
      seenUnames.add(uname);
    }
  });

  // 2. 固定IP・DDNS設定
  const staticIps = config.ipoe_common?.static_ips;
  if (Array.isArray(staticIps)) {
    const seenVlans = new Set();
    staticIps.forEach((entry, idx) => {
      const vlan = (entry.vlan || '').trim();
      const ip = (entry.ip || '').trim();
      const ddnsV6 = (entry.ddns_v6 || '').trim();
      const ddnsV4 = (entry.ddns_v4 || '').trim();
      const note = (entry.note || '').trim();
      const rowNum = idx + 1;

      // すべて空欄の行は入力意図がないため読み飛ばす
      if (!vlan && !ip && !ddnsV6 && !ddnsV4 && !note) return;

      if (!vlan) {
        errors.push(`IPoE クライアント登録: ${rowNum}行目のVLAN番号が未入力です。`);
      } else if (!/^\d+$/.test(vlan) || parseInt(vlan, 10) < 1 || parseInt(vlan, 10) > 4094) {
        errors.push(`IPoE クライアント登録: ${rowNum}行目「${vlan}」は有効なVLAN番号（1〜4094の半角数字）ではありません。`);
      } else {
        const normalizedVlan = String(parseInt(vlan, 10));
        if (seenVlans.has(normalizedVlan)) {
          errors.push(`IPoE クライアント登録: VLAN番号「${vlan}」が重複しています。`);
        } else {
          seenVlans.add(normalizedVlan);
        }
      }

      if (ddnsV6 && ddnsV6 !== '-' && !isValidDDNSHostname(ddnsV6)) {
        errors.push(`IPoE クライアント登録: ${rowNum}行目の IPv6 DDNS ホスト名「${ddnsV6}」の形式が不正です。`);
      }
      if (ddnsV4 && ddnsV4 !== '-' && !isValidDDNSHostname(ddnsV4)) {
        errors.push(`IPoE クライアント登録: ${rowNum}行目の IPv4 DDNS ホスト名「${ddnsV4}」の形式が不正です。`);
      }
    });
  }

  return errors;
}

// Apply Modal & Action
function promptApplyConfig() {
  readFormValuesToStaging();
  const errors = validateConfigData(currentConfigStaging);
  if (errors.length > 0) {
    alert('【入力エラー】\n設定内容に未入力・不備があるため反映できません。\n以下の項目を確認・修正してください:\n\n・' + errors.join('\n・'));
    return;
  }
  document.getElementById('applyConfirmModal').style.display = 'flex';
}
function closeApplyConfirmModal() {
  document.getElementById('applyConfirmModal').style.display = 'none';
}
async function executeApplyConfig() {
  closeApplyConfirmModal();
  readFormValuesToStaging();

  const errors = validateConfigData(currentConfigStaging);
  if (errors.length > 0) {
    alert('【入力エラー】\n設定内容に未入力・不備があるため反映できません。\n以下の項目を確認・修正してください:\n\n・' + errors.join('\n・'));
    return;
  }

  const pModal = document.getElementById('applyProgressModal');
  const pTitle = document.getElementById('applyProgressTitle');
  const pIcon = document.getElementById('applyProgressIcon');
  const pSpinner = document.getElementById('applyProgressSpinner');
  const pLog = document.getElementById('applyLogBox');
  const pFooter = document.getElementById('applyProgressFooter');

  pModal.style.display = 'flex';
  pTitle.textContent = '設定を反映中...';
  pIcon.textContent = '⏳';
  pSpinner.style.display = 'flex';
  pLog.textContent = 'サービス再起動を開始しました...\n';
  pFooter.style.display = 'none';

  try {
    const res = await fetch('/api/config/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(currentConfigStaging)
    });
    const ret = await res.json();
    pSpinner.style.display = 'none';
    pFooter.style.display = 'flex';

    if (ret.success) {
      lastApplySuccess = true;
      pTitle.textContent = '反映が完了しました';
      pIcon.textContent = '✅';
      pLog.textContent += '\n' + (ret.logs || ret.message);
      showToast('設定の反映が完了しました');
      updateConfigUIState(false);
      await loadConfigData();
      notifyReloadData();
    } else {
      lastApplySuccess = false;
      pTitle.textContent = 'エラーが発生しました';
      pIcon.textContent = '❌';
      let errText = '';
      if (ret.message) errText += '\n【エラー】' + ret.message + '\n';
      if (ret.logs) errText += '\n' + ret.logs;
      pLog.textContent += errText || '\n詳細不明なエラーが発生しました。';
      showToast('設定反映中にエラーが発生しました', false);
    }
  } catch (err) {
    lastApplySuccess = false;
    pSpinner.style.display = 'none';
    pFooter.style.display = 'flex';
    pTitle.textContent = '通信エラー';
    pIcon.textContent = '❌';
    pLog.textContent += '\n例外エラー: ' + err.message;
    showToast('エラー: ' + err.message, false);
  } finally {
    if (pLog) {
      pLog.scrollTop = pLog.scrollHeight;
      requestAnimationFrame(() => { pLog.scrollTop = pLog.scrollHeight; });
    }
  }
}

function closeApplyProgressModal() {
  const pModal = document.getElementById('applyProgressModal');
  if (pModal) pModal.style.display = 'none';
  if (lastApplySuccess) {
    closeConfigModal();
  }
}

// Container Restart Modal & Action
function promptRestartContainers() {
  const m = document.getElementById("restartConfirmModal");
  if (m) m.style.display = "flex";
}

function closeRestartConfirmModal() {
  const m = document.getElementById("restartConfirmModal");
  if (m) m.style.display = "none";
}

async function executeRestartContainers() {
  closeRestartConfirmModal();

  const pModal = document.getElementById("applyProgressModal");
  const pTitle = document.getElementById("applyProgressTitle");
  const pIcon = document.getElementById("applyProgressIcon");
  const pSpinner = document.getElementById("applyProgressSpinner");
  const pLog = document.getElementById("applyLogBox");
  const pFooter = document.getElementById("applyProgressFooter");

  pModal.style.display = "flex";
  pTitle.textContent = "コンテナを再起動中...";
  pIcon.textContent = "⟳";
  pSpinner.style.display = "flex";
  pSpinner.querySelector("span").textContent = "ネットワーク設定とコンテナを再起動しています...";
  pLog.textContent = "処理を開始しました...\n";
  pFooter.style.display = "none";

  try {
    const res = await fetch("/api/containers/restart", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}"
    });
    const ret = await res.json();
    pSpinner.style.display = "none";
    pFooter.style.display = "flex";

    if (ret.success) {
      pTitle.textContent = "再起動が完了しました";
      pIcon.textContent = "✅";
      pLog.textContent += "\n" + (ret.logs || ret.message);
      showToast("コンテナを再起動しました");
      notifyReloadData();
    } else {
      pTitle.textContent = "再起動エラー";
      pIcon.textContent = "❌";
      let errText = "";
      if (ret.message) errText += "\n【エラー】" + ret.message + "\n";
      if (ret.logs) errText += "\n" + ret.logs;
      pLog.textContent += errText || "\nコンテナ再起動に失敗しました。";
      showToast("コンテナ再起動に失敗しました", false);
    }
  } catch (err) {
    pSpinner.style.display = "none";
    pFooter.style.display = "flex";
    pTitle.textContent = "通信エラー";
    pIcon.textContent = "❌";
    pLog.textContent += "\n例外エラー: " + err.message;
    showToast("エラー: " + err.message, false);
  } finally {
    if (pLog) {
      pLog.scrollTop = pLog.scrollHeight;
      requestAnimationFrame(() => { pLog.scrollTop = pLog.scrollHeight; });
    }
  }
}

if (typeof showToast === 'undefined') {
  var showToast = function (message, isSuccess = true) {
    const container = document.getElementById('toastContainer');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast ${isSuccess ? 'toast-success' : 'toast-error'}`;
    toast.innerHTML = `<span>${isSuccess ? '✓' : '⚠️'}</span> <span>${message}</span>`;
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transform = 'translateY(10px)';
      toast.style.transition = 'all 0.3s';
      setTimeout(() => toast.remove(), 300);
    }, 3500);
  };
}

document.addEventListener('DOMContentLoaded', async () => {
  if (!document.body.classList.contains('config-page')) return;
  await loadConfigData();
  const hash = window.location.hash;
  let tab = 1;
  if (hash.startsWith('#tab=')) {
    tab = parseInt(hash.replace('#tab=', ''), 10) || 1;
  }
  switchConfigTab(tab);
});
