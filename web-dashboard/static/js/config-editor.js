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
  parseAndAdd('HGW_DYN_VLANS', 'HGW動的');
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
  parseAndAdd('HGW_DYN_VLANS', 'HGW動的', true);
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
    'HGW_DYN_VLANS', 'HGW_FIX_VLANS',
    'ACCESS_IF', 'PPPOE_SERVER_BASE_IP', 'PPPOE_IP_POOL', 'MGT_IF', 'MGT_IP', 'MGT_GW',
    'WEB_DASHBOARD_PORT', 'SYSTEM_DNS', 'SYSTEM_NTP', 'DOMAIN'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = ll[k] ?? '';
  });
  // IPプール入力欄の初期バリデーション
  const poolEl = document.getElementById('cfg_PPPOE_IP_POOL');
  if (poolEl) validatePPPoEIPPool(poolEl);
  const elNat = document.getElementById('cfg_NAT4_ENABLED');
  if (elNat) {
    elNat.checked = (ll.NAT4_ENABLED === '1' || ll.NAT4_ENABLED === true || ll.NAT4_ENABLED === 1);
  }
  const elNat6 = document.getElementById('cfg_NAT6_ENABLED');
  if (elNat6) {
    elNat6.checked = (ll.NAT6_ENABLED === '1' || ll.NAT6_ENABLED === true || ll.NAT6_ENABLED === 1);
  }
  const elPppoeUntag = document.getElementById('cfg_PPPOE_UNTAG');
  if (elPppoeUntag) {
    elPppoeUntag.checked = (ll.PPPOE_UNTAG === '1' || ll.PPPOE_UNTAG === true || ll.PPPOE_UNTAG === 1);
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
    'MAPE_DYN_IPV4_POOL', 'BASE_SUBNET', 'BR_PREFIX', 'BR_IPV4_ADDR', 'BR_GW_SUFFIX',
    'BR_IF', 'PROV_IF', 'MAPE_DOMAIN_SEARCH', 'MAPE_PROV_PREFIX'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) {
      if (k === 'BR_GW_SUFFIX') {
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
    'SLAAC_DYN_PREFIX_BASE', 'SLAAC_FIX_PREFIX_BASE'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = slaac[k] ?? '';
  });

  // 5. DHCP-PD
  const pd = cfg.dhcp_pd || {};
  [
    'PD_DYN_PREFIX_BASE', 'PD_FIX_PREFIX_BASE'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) el.value = pd[k] ?? '';
  });

  // 6. HGW
  const hgw = cfg.hgw || {};
  [
    'HGW_DYN_PREFIX_BASE', 'HGW_FIX_PREFIX_BASE'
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
    { label: 'HGW 動的', l1: 'HGW', l2: '動的', key: 'HGW_DYN_VLANS' },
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
    'HGW_DYN_VLANS', 'HGW_FIX_VLANS',
    'ACCESS_IF', 'PPPOE_SERVER_BASE_IP', 'PPPOE_IP_POOL', 'MGT_IF', 'MGT_IP', 'MGT_GW',
    'WEB_DASHBOARD_PORT', 'SYSTEM_DNS', 'SYSTEM_NTP', 'DOMAIN'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.low_layer[k] = el.value.trim();
  });
  const elNatForm = document.getElementById('cfg_NAT4_ENABLED');
  if (elNatForm) {
    currentConfigStaging.low_layer.NAT4_ENABLED = elNatForm.checked ? '1' : '0';
  }
  const elNat6Form = document.getElementById('cfg_NAT6_ENABLED');
  if (elNat6Form) {
    currentConfigStaging.low_layer.NAT6_ENABLED = elNat6Form.checked ? '1' : '0';
  }
  const elPppoeUntagForm = document.getElementById('cfg_PPPOE_UNTAG');
  if (elPppoeUntagForm) {
    currentConfigStaging.low_layer.PPPOE_UNTAG = elPppoeUntagForm.checked ? '1' : '0';
  }

  // 3. IPoE Common
  [
    'MAPE_DYN_IPV4_POOL', 'BASE_SUBNET', 'BR_PREFIX', 'BR_IPV4_ADDR', 'BR_GW_SUFFIX',
    'BR_IF', 'PROV_IF', 'MAPE_DOMAIN_SEARCH', 'MAPE_PROV_PREFIX'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.ipoe_common[k] = el.value.trim();
  });

  // 4. SLAAC
  [
    'SLAAC_DYN_PREFIX_BASE', 'SLAAC_FIX_PREFIX_BASE'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.slaac[k] = el.value.trim();
  });

  // 5. DHCP-PD
  [
    'PD_DYN_PREFIX_BASE', 'PD_FIX_PREFIX_BASE'
  ].forEach(k => {
    const el = document.getElementById(`cfg_${k}`);
    if (el) currentConfigStaging.dhcp_pd[k] = el.value.trim();
  });

  // 6. HGW
  if (!currentConfigStaging.hgw) currentConfigStaging.hgw = {};
  [
    'HGW_DYN_PREFIX_BASE', 'HGW_FIX_PREFIX_BASE'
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

// バリデーション / Apply / Reset / Discard / コンテナ再起動は config-actions.js に分離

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
