// =============================================================================
// config-ipoe.js — IPoE 固定IP・DDNS テーブル／CSV 編集・プレフィックス表示・D&D 並べ替え
//   依存: currentConfigStaging, configSortState, updateConfigSortIndicators,
//         getConfiguredStaticIPVlans, onConfigInputChanged, validateDDNSInput,
//         getPPPoECommonUsers, syncPPPoECommonUsersToStaging, renderPPPoEUsersTable,
//         escapeHtml (tables.js / config-editor.js / config-pppoe.js)
// =============================================================================

let ipoeEditMode = 'table'; // 'table' or 'csv'
let configDragState = { scope: null, fromIdx: null, placeAfter: false };

function normalizeStaticVlanValue(val) {
  const trimmed = String(val ?? '').trim();
  if (!trimmed) return '';
  return /^\d+$/.test(trimmed) ? String(parseInt(trimmed, 10)) : trimmed;
}

function buildUsedStaticVlanSet(list) {
  const usedSet = new Set();
  (list || []).forEach(entry => {
    const v = normalizeStaticVlanValue(entry?.vlan);
    if (v) usedSet.add(v);
  });
  return usedSet;
}

function buildStaticIPVlanOptionsHtml(currentVlan, configuredVlans, usedVlanSet = new Set()) {
  const normCurrent = normalizeStaticVlanValue(currentVlan);
  const configuredNormalizedSet = new Set(configuredVlans.map(v => normalizeStaticVlanValue(v.vlan)));
  let optionsHtml = `<option value=""${!normCurrent ? ' selected' : ''}>-- 空欄 (未選択) --</option>`;
  configuredVlans.forEach(({ vlan, type: vType }) => {
    const normVlan = normalizeStaticVlanValue(vlan);
    if (normVlan !== normCurrent && usedVlanSet.has(normVlan)) return;
    const isSel = (normVlan === normCurrent);
    optionsHtml += `<option value="${escapeHtml(vlan)}"${isSel ? ' selected' : ''}>${escapeHtml(vlan)} (${escapeHtml(vType)})</option>`;
  });
  if (normCurrent && !configuredNormalizedSet.has(normCurrent)) {
    optionsHtml += `<option value="${escapeHtml(normCurrent)}" selected>${escapeHtml(normCurrent)} (VLAN未定義)</option>`;
  }
  return optionsHtml;
}

function updateStaticIPVlanSelects() {
  const list = currentConfigStaging?.ipoe_common?.static_ips || [];
  const configuredVlans = getConfiguredStaticIPVlans();
  const vlanInfoMap = new Map(configuredVlans.map(v => [normalizeStaticVlanValue(v.vlan), v]));
  const usedVlanSet = buildUsedStaticVlanSet(list);
  const selects = document.querySelectorAll('.ipoe-static-vlan-select');
  selects.forEach(selectEl => {
    const idx = parseInt(selectEl.getAttribute('data-static-idx'), 10);
    const item = list[idx] || {};
    const rawVlan = (item.vlan !== undefined && item.vlan !== null) ? item.vlan : selectEl.value;
    const currentVlan = normalizeStaticVlanValue(rawVlan);
    const optionsHtml = buildStaticIPVlanOptionsHtml(currentVlan, configuredVlans, usedVlanSet);
    if (selectEl.innerHTML !== optionsHtml) {
      selectEl.innerHTML = optionsHtml;
    }
    const targetDomVal = currentVlan ? (vlanInfoMap.get(currentVlan)?.vlan ?? currentVlan) : '';
    if (selectEl.value !== targetDomVal) {
      selectEl.value = targetDomVal;
    }
    const ipInput = document.querySelector(`.ipoe-static-ip-input[data-static-ip-idx="${idx}"]`);
    if (ipInput) {
      const isDynamicVlan = Boolean(vlanInfoMap.get(currentVlan)?.isDynamic);
      if (isDynamicVlan) {
        ipInput.disabled = true;
        ipInput.placeholder = '動的IP (入力値は無視)';
        ipInput.title = '動的IP用VLANのため、固定IPv4が入力されていても無視されます（値は消えず保持されます）';
      } else {
        ipInput.disabled = false;
        ipInput.placeholder = '空欄で動的 (例: 192.168.200.1/32)';
        ipInput.title = '';
      }
    }
  });
}

function formatCombinedPrefix(baseSubnet, val, defaultLen = '64') {
  if (!val) return `${baseSubnet}::/${defaultLen}`;
  let clean = val.replace(/\$\{BASE_SUBNET\}/g, baseSubnet).trim();
  clean = clean.replace(/\/.*$/, '').replace(/:+$/, '');
  if (!clean.includes(':')) {
    clean = `${baseSubnet}:${clean}`;
  }
  return `${clean}::/${defaultLen}`;
}

function formatCombinedSuffix(baseSubnet, baseVal, suffixVal, fallbackSuffix = '1') {
  let cleanBase = (baseVal || '').replace(/\$\{BASE_SUBNET\}/g, baseSubnet).trim();
  cleanBase = cleanBase.replace(/\/.*$/, '').replace(/:+$/, '');
  if (!cleanBase.includes(':')) {
    cleanBase = `${baseSubnet}:${cleanBase}`;
  }
  const cleanSuffix = (suffixVal || fallbackSuffix).replace(/^:+/, '');
  return `${cleanBase}::${cleanSuffix}`;
}

function updateConfigCurrentValueDisplays() {
  try {
    const getVal = (id, fallback = '') => {
      const el = document.getElementById(id);
      return el ? (el.value.trim() || fallback) : fallback;
    };

    const mgtIpRaw = getVal('cfg_MGT_IP', '192.168.0.107/24') || '192.168.0.107';
    const mgtIp = mgtIpRaw.split('/')[0].trim();
    const dashPort = getVal('cfg_WEB_DASHBOARD_PORT', '1600') || '1600';

    const baseSubnet = (getVal('cfg_BASE_SUBNET', '2400:4150') || '2400:4150').replace(/:+$/, '');
    const brPrefixRaw = getVal('cfg_BR_PREFIX', '${BASE_SUBNET}:3620') || '${BASE_SUBNET}:3620';
    const provPrefixRaw = getVal('cfg_MAPE_PROV_PREFIX', '${BASE_SUBNET}:99') || '${BASE_SUBNET}:99';
    const brGateway = getVal('cfg_BR_GW_SUFFIX', '::ff0a') || '::ff0a';

    // Tab 4 values (also used in BR_GW_SUFFIX preview)
    const slaacBase = getVal('cfg_SLAAC_DYN_PREFIX_BASE', '1000') || '1000';
    const slaacFixPrefix = getVal('cfg_SLAAC_FIX_PREFIX_BASE', '3000') || '3000';
    const pdPool = getVal('cfg_PD_DYN_PREFIX_BASE', '2000') || '2000';
    const pdFixPool = getVal('cfg_PD_FIX_PREFIX_BASE', '4000') || '4000';
    const hgwBase = getVal('cfg_HGW_DYN_PREFIX_BASE', '5000') || '5000';
    const hgwFixBase = getVal('cfg_HGW_FIX_PREFIX_BASE', '6000') || '6000';

    const setDisplay = (id, text) => {
      const el = document.getElementById(id);
      if (el) el.textContent = text;
    };

    // Tab 1: VLAN & 基盤ネットワーク設定
    setDisplay('cur_WEB_DASHBOARD_PORT', `${mgtIp}:${dashPort}`);

    // Tab 3: IPoE 共通
    setDisplay('cur_BASE_SUBNET', `${baseSubnet}::/32`);
    setDisplay('cur_BR_PREFIX', formatCombinedPrefix(baseSubnet, brPrefixRaw, '48'));
    setDisplay('cur_MAPE_PROV_PREFIX', formatCombinedPrefix(baseSubnet, provPrefixRaw, '48'));

    const gwEl = document.getElementById('cur_BR_GW_SUFFIX');
    if (gwEl) {
      const gwSlaacDyn = formatCombinedSuffix(baseSubnet, slaacBase, brGateway, 'ff0a');
      const gwSlaacFix = formatCombinedSuffix(baseSubnet, slaacFixPrefix, brGateway, 'ff0a');
      const gwHgwDyn = formatCombinedSuffix(baseSubnet, hgwBase, brGateway, 'ff0a');
      const gwHgwFix = formatCombinedSuffix(baseSubnet, hgwFixBase, brGateway, 'ff0a');
      gwEl.innerHTML = `
        <span style="color:var(--text-muted); font-weight:500;">SLAAC動的:</span><span>${escapeHtml(gwSlaacDyn)}</span>
        <span style="color:var(--text-muted); font-weight:500;">SLAAC固定:</span><span>${escapeHtml(gwSlaacFix)}</span>
        <span style="color:var(--text-muted); font-weight:500;">HGW動的:</span><span>${escapeHtml(gwHgwDyn)}</span>
        <span style="color:var(--text-muted); font-weight:500;">HGW固定:</span><span>${escapeHtml(gwHgwFix)}</span>
      `;
    }

    // Tab 4: MAP-E 方式設定
    setDisplay('cur_SLAAC_DYN_PREFIX_BASE', formatCombinedPrefix(baseSubnet, slaacBase, '64'));
    setDisplay('cur_SLAAC_FIX_PREFIX_BASE', formatCombinedPrefix(baseSubnet, slaacFixPrefix, '64'));
    setDisplay('cur_PD_DYN_PREFIX_BASE', formatCombinedPrefix(baseSubnet, pdPool, '56'));
    setDisplay('cur_PD_FIX_PREFIX_BASE', formatCombinedPrefix(baseSubnet, pdFixPool, '56'));
    setDisplay('cur_HGW_DYN_PREFIX_BASE', formatCombinedPrefix(baseSubnet, hgwBase, '64'));
    setDisplay('cur_HGW_FIX_PREFIX_BASE', formatCombinedPrefix(baseSubnet, hgwFixBase, '64'));
  } catch (err) {
    console.error('Failed to update current value displays:', err);
  }
}

function formatIPoEStaticToCSV(list) {
  if (!Array.isArray(list)) return '';
  const lines = [
    '# VLAN番号, 固定IPv4, IPv6 DDNSホスト名, IPv4 DDNSホスト名, 備考'
  ];
  list.forEach(entry => {
    const vlan = (entry.vlan || '').trim();
    const ipRaw = (entry.ip || '').trim();
    const ip = (ipRaw && ipRaw !== '-') ? ipRaw : '';
    const ddnsV6 = (entry.ddns_v6 || '').trim();
    const ddnsV4 = (entry.ddns_v4 || '').trim();
    const note = (entry.note || '').trim();

    if (!vlan && !ip && !ddnsV6 && !ddnsV4 && !note) return;

    lines.push(`${vlan}, ${ip}, ${ddnsV6}, ${ddnsV4}, ${note}`);
  });
  return lines.join('\n');
}

function parseIPoEStaticFromCSV(csvText) {
  const list = [];
  if (!csvText) return list;
  const lines = csvText.split(/\r?\n/);
  lines.forEach(rawLine => {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) return;

    let parts = [];
    const isStructured = line.includes('\t') || line.includes(',');
    if (line.includes('\t')) {
      parts = line.split('\t').map(s => s.trim());
    } else if (line.includes(',')) {
      parts = line.split(',').map(s => s.trim());
    } else {
      parts = line.split(/\s+/).map(s => s.trim());
    }

    if (parts.length === 0) return;

    const vlan = parts[0] || '';
    const rawIp = parts[1] || '';
    const ip = (!rawIp || rawIp === '-') ? '' : normalizeIPv4Subnet(rawIp);
    const rawV6 = parts[2] || '';
    const ddnsV6 = (rawV6 === '-') ? '' : rawV6;
    const rawV4 = parts[3] || '';
    const ddnsV4 = (rawV4 === '-') ? '' : rawV4;
    const note = parts.length > 4
      ? parts.slice(4).join(isStructured ? ', ' : ' ').trim()
      : '';

    list.push({
      vlan,
      ip,
      ddns_v6: ddnsV6,
      ddns_v4: ddnsV4,
      note
    });
  });
  return list;
}

function toggleIPoEStaticEditMode() {
  const tableContainer = document.getElementById('cfg_ipoe_static_table_container');
  const csvContainer = document.getElementById('cfg_ipoe_static_csv_container');
  const toggleBtnText = document.getElementById('btn_ipoe_csv_toggle_text');
  const addBtn = document.getElementById('btn_ipoe_add_static');
  const textarea = document.getElementById('cfg_ipoe_static_csv_textarea');

  if (ipoeEditMode === 'table') {
    const list = currentConfigStaging?.ipoe_common?.static_ips || [];
    if (textarea) textarea.value = formatIPoEStaticToCSV(list);
    if (tableContainer) tableContainer.style.display = 'none';
    if (addBtn) addBtn.style.display = 'none';
    if (csvContainer) csvContainer.style.display = 'block';
    if (toggleBtnText) toggleBtnText.textContent = '📊 テーブル編集モード';
    ipoeEditMode = 'csv';
    if (textarea) textarea.focus();
  } else {
    applyIPoECSVToTable();
    if (csvContainer) csvContainer.style.display = 'none';
    if (tableContainer) tableContainer.style.display = 'block';
    if (addBtn) addBtn.style.display = 'inline-block';
    if (toggleBtnText) toggleBtnText.textContent = '📝 CSV編集モード';
    ipoeEditMode = 'table';
    renderStaticIPTable('ipoe', currentConfigStaging?.ipoe_common?.static_ips || []);
  }
}

function applyIPoECSVToTable() {
  const textarea = document.getElementById('cfg_ipoe_static_csv_textarea');
  if (!textarea) return;

  if (!currentConfigStaging.ipoe_common) currentConfigStaging.ipoe_common = {};
  currentConfigStaging.ipoe_common.static_ips = parseIPoEStaticFromCSV(textarea.value);
  configSortState.ipoeStatic.col = '';
  updateConfigSortIndicators();
  renderStaticIPTable('ipoe', currentConfigStaging.ipoe_common.static_ips);
  onConfigInputChanged();
}

function onIPoECSVInputChanged() {
  const textarea = document.getElementById('cfg_ipoe_static_csv_textarea');
  if (!textarea) return;

  if (!currentConfigStaging.ipoe_common) currentConfigStaging.ipoe_common = {};
  currentConfigStaging.ipoe_common.static_ips = parseIPoEStaticFromCSV(textarea.value);
  onConfigInputChanged();
}

function clearConfigRowDragClasses(tbody) {
  if (!tbody) return;
  tbody.querySelectorAll('tr').forEach(tr => {
    tr.classList.remove('row-dragging', 'row-drag-over-above', 'row-drag-over-below');
  });
}

function onConfigDragHandleMouseDown(handleEl) {
  const tr = handleEl?.closest('tr');
  if (tr) tr.draggable = true;
}

function onConfigDragHandleMouseUp(handleEl) {
  const tr = handleEl?.closest('tr');
  if (tr) tr.draggable = false;
}

function onConfigRowDragStart(e, scope, idx) {
  configDragState = { scope, fromIdx: idx, placeAfter: false };
  e.dataTransfer.effectAllowed = 'move';
  try {
    e.dataTransfer.setData('text/plain', String(idx));
  } catch (_) {}
  e.currentTarget.classList.add('row-dragging');
}

function onConfigRowDragOver(e, scope, idx) {
  if (configDragState.scope !== scope || configDragState.fromIdx === null) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  const tr = e.currentTarget;
  const tbody = tr.parentElement;
  tbody.querySelectorAll('tr').forEach(row => {
    if (row !== tr) row.classList.remove('row-drag-over-above', 'row-drag-over-below');
  });
  if (idx === configDragState.fromIdx) {
    tr.classList.remove('row-drag-over-above', 'row-drag-over-below');
    return;
  }
  const rect = tr.getBoundingClientRect();
  const placeAfter = (e.clientY - rect.top) > (rect.height / 2);
  configDragState.placeAfter = placeAfter;
  tr.classList.toggle('row-drag-over-below', placeAfter);
  tr.classList.toggle('row-drag-over-above', !placeAfter);
}

function onConfigRowDrop(e, scope, targetIdx) {
  e.preventDefault();
  const fromIdx = configDragState.fromIdx;
  const placeAfter = configDragState.placeAfter;
  const tbody = e.currentTarget?.parentElement;
  clearConfigRowDragClasses(tbody);
  configDragState = { scope: null, fromIdx: null, placeAfter: false };

  if (fromIdx === null || fromIdx === targetIdx) return;

  let list = null;
  if (scope === 'pppoeUsr') {
    list = getPPPoECommonUsers();
  } else if (scope === 'ipoe') {
    list = currentConfigStaging?.ipoe_common?.static_ips;
  } else {
    list = currentConfigStaging?.[scope]?.static_ips;
  }
  if (!Array.isArray(list) || fromIdx < 0 || fromIdx >= list.length || targetIdx < 0 || targetIdx >= list.length) return;

  let insertIdx = placeAfter ? targetIdx + 1 : targetIdx;
  const [moved] = list.splice(fromIdx, 1);
  if (fromIdx < insertIdx) insertIdx -= 1;
  if (insertIdx === fromIdx) {
    list.splice(fromIdx, 0, moved);
    return;
  }
  list.splice(insertIdx, 0, moved);

  if (scope === 'pppoeUsr') {
    configSortState.pppoeUsr.col = '';
    updateConfigSortIndicators();
    syncPPPoECommonUsersToStaging();
    renderPPPoEUsersTable();
  } else {
    configSortState.ipoeStatic.col = '';
    updateConfigSortIndicators();
    renderStaticIPTable(scope, list);
  }
  onConfigInputChanged();
}

function onConfigRowDragEnd(e) {
  const tr = e.currentTarget;
  if (tr) {
    tr.draggable = false;
    clearConfigRowDragClasses(tr.parentElement);
  }
  configDragState = { scope: null, fromIdx: null, placeAfter: false };
}

function renderStaticIPTable(type, list) {
  const tbody = document.getElementById(`cfg_${type}_static_tbody`);
  if (!tbody) return;
  if (!list || list.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center; color:var(--text-faint); padding:12px;">固定 IP / 回線備考の登録はありません。「＋ 回線追加」または「CSV編集モード」から登録できます。</td></tr>`;
  } else {
    const configuredVlans = getConfiguredStaticIPVlans();
    const vlanInfoMap = new Map(configuredVlans.map(v => [normalizeStaticVlanValue(v.vlan), v]));
    const usedVlanSet = buildUsedStaticVlanSet(list);
    tbody.innerHTML = list.map((item, idx) => {
      const currentVlan = normalizeStaticVlanValue(item.vlan);
      const optionsHtml = buildStaticIPVlanOptionsHtml(currentVlan, configuredVlans, usedVlanSet);
      const isDynamicVlan = Boolean(vlanInfoMap.get(currentVlan)?.isDynamic);
      const displayIp = (item.ip && item.ip !== '-') ? item.ip : '';
      const ipDisabledAttr = isDynamicVlan
        ? 'disabled placeholder="動的IP (入力値は無視)" title="動的IP用VLANのため、固定IPv4が入力されていても無視されます（値は消えず保持されます）"'
        : 'placeholder="空欄で動的 (例: 192.168.200.1/32)"';
      return `
        <tr ondragstart="onConfigRowDragStart(event, '${type}', ${idx})" ondragover="onConfigRowDragOver(event, '${type}', ${idx})" ondrop="onConfigRowDrop(event, '${type}', ${idx})" ondragend="onConfigRowDragEnd(event)">
          <td class="row-order-cell">
            <span class="drag-handle" title="ドラッグして並び替え" onmousedown="onConfigDragHandleMouseDown(this)" onmouseup="onConfigDragHandleMouseUp(this)">⋮⋮</span>
          </td>
          <td>
            <select class="table-input ipoe-static-vlan-select" data-static-idx="${idx}" onchange="onStaticIPChanged('${type}', ${idx}, 'vlan', this.value)">
              ${optionsHtml}
            </select>
          </td>
          <td><input type="text" class="table-input ipoe-static-ip-input" data-static-ip-idx="${idx}" value="${escapeHtml(displayIp)}" ${ipDisabledAttr} oninput="onStaticIPChanged('${type}', ${idx}, 'ip', this.value)" onblur="onStaticIPBlur('${type}', ${idx}, this)"></td>
          <td><input type="text" class="table-input ddns-input" value="${escapeHtml(item.ddns_v6 || '')}" placeholder="例: cebox1.p-ns.flets-west.jp" oninput="onStaticIPChanged('${type}', ${idx}, 'ddns_v6', this.value); validateDDNSInput(this);"></td>
          <td><input type="text" class="table-input ddns-input" value="${escapeHtml(item.ddns_v4 || '')}" placeholder="例: cebox1.v4.flets-west.jp" oninput="onStaticIPChanged('${type}', ${idx}, 'ddns_v4', this.value); validateDDNSInput(this);"></td>
          <td><input type="text" class="table-input" value="${escapeHtml(item.note || '')}" placeholder="例: 動的検証機 (NEC Aterm)" oninput="onStaticIPChanged('${type}', ${idx}, 'note', this.value)"></td>
          <td style="text-align:center;"><button class="btn-del-row" onclick="deleteStaticIPRow('${type}', ${idx})">削除</button></td>
        </tr>
      `;
    }).join('');
    tbody.querySelectorAll('.ddns-input').forEach(validateDDNSInput);
  }
}

function normalizeIPv4Subnet(cidrStr) {
  if (!cidrStr || typeof cidrStr !== 'string') return cidrStr;
  const trimmed = cidrStr.trim();
  if (!trimmed.includes('/')) return trimmed;
  const parts = trimmed.split('/');
  if (parts.length !== 2) return trimmed;
  const ip = parts[0].trim();
  const prefixLen = parseInt(parts[1].trim(), 10);
  if (isNaN(prefixLen) || prefixLen < 0 || prefixLen > 32) return trimmed;

  const octets = ip.split('.').map(Number);
  if (octets.length !== 4 || octets.some(o => isNaN(o) || o < 0 || o > 255)) return trimmed;

  const ipNum = ((octets[0] << 24) | (octets[1] << 16) | (octets[2] << 8) | octets[3]) >>> 0;
  const mask = prefixLen === 0 ? 0 : (~0 << (32 - prefixLen)) >>> 0;
  const netNum = (ipNum & mask) >>> 0;

  const n1 = (netNum >>> 24) & 255;
  const n2 = (netNum >>> 16) & 255;
  const n3 = (netNum >>> 8) & 255;
  const n4 = netNum & 255;

  return `${n1}.${n2}.${n3}.${n4}/${prefixLen}`;
}

function onStaticIPBlur(type, idx, inputEl) {
  if (!inputEl) return;
  const raw = inputEl.value;
  const normalized = normalizeIPv4Subnet(raw);
  if (normalized && normalized !== raw) {
    inputEl.value = normalized;
    onStaticIPChanged(type, idx, 'ip', normalized);
  }
}

function addStaticIPRow(type) {
  if (!currentConfigStaging) currentConfigStaging = {};
  const targetObj = (type === 'ipoe')
    ? (currentConfigStaging.ipoe_common = currentConfigStaging.ipoe_common || {})
    : (currentConfigStaging[type] = currentConfigStaging[type] || {});
  if (!Array.isArray(targetObj.static_ips)) {
    targetObj.static_ips = [];
  }
  targetObj.static_ips.unshift({ vlan: '', ip: '', ddns_v6: '', ddns_v4: '', note: '' });
  configSortState.ipoeStatic.col = '';
  updateConfigSortIndicators();
  renderStaticIPTable(type, targetObj.static_ips);
  onConfigInputChanged();
}

function deleteStaticIPRow(type, idx) {
  const targetObj = (type === 'ipoe')
    ? currentConfigStaging?.ipoe_common
    : currentConfigStaging?.[type];
  if (targetObj?.static_ips) {
    targetObj.static_ips.splice(idx, 1);
    renderStaticIPTable(type, targetObj.static_ips);
    onConfigInputChanged();
  }
}

function onStaticIPChanged(type, idx, key, val) {
  const targetObj = (type === 'ipoe')
    ? currentConfigStaging?.ipoe_common
    : currentConfigStaging?.[type];
  if (targetObj?.static_ips?.[idx]) {
    targetObj.static_ips[idx][key] = val;
    if (key === 'vlan') {
      renderStaticIPTable(type, targetObj.static_ips);
    }
    onConfigInputChanged();
  }
}
