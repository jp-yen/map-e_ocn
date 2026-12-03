// =============================================================================
// config-pppoe.js — PPPoE サービス・ユーザーテーブル／CSV 編集機能
//   依存: currentConfigStaging, configSortState, updateConfigSortIndicators,
//         onConfigInputChanged, validateDDNSInput, escapeHtml (tables.js / config-editor.js)
// =============================================================================

let pppoeEditMode = 'table'; // 'table' or 'csv'

function getPPPoEServerInstances() {
  if (!currentConfigStaging) currentConfigStaging = {};
  if (!currentConfigStaging.pppoe) currentConfigStaging.pppoe = {};
  if (!Array.isArray(currentConfigStaging.pppoe.server_instances)) {
    currentConfigStaging.pppoe.server_instances = [];
  }
  return currentConfigStaging.pppoe.server_instances;
}

function syncPPPoEServicesToStaging() {
  if (!currentConfigStaging) currentConfigStaging = {};
  if (!currentConfigStaging.pppoe) currentConfigStaging.pppoe = {};
  currentConfigStaging.pppoe.server_instances = getPPPoEServerInstances();
}

function getPPPoEDefinedServices() {
  const instances = getPPPoEServerInstances();
  const set = new Set();
  instances.forEach(inst => {
    const name = (inst.name || '').trim();
    if (name) set.add(name);
  });
  return Array.from(set);
}

function getPPPoECommonUsers() {
  if (!currentConfigStaging) currentConfigStaging = {};
  if (!currentConfigStaging.pppoe) currentConfigStaging.pppoe = {};
  if (!Array.isArray(currentConfigStaging.pppoe.users)) {
    currentConfigStaging.pppoe.users = [];
  }
  return currentConfigStaging.pppoe.users;
}

function syncPPPoECommonUsersToStaging() {
  getPPPoECommonUsers();
}

function renderPPPoEConfigTab() {
  const instances = getPPPoEServerInstances();
  const srvTbody = document.getElementById('cfg_pppoe_servers_tbody');

  // 1. サーバーテーブル描画 (サービス名, 閉域VRF, 操作)
  if (srvTbody) {
    if (instances.length === 0) {
      srvTbody.innerHTML = `<tr><td colspan="3" style="text-align:center; color:var(--text-faint); padding:12px;">サービス定義がありません。「＋ サービス追加」から追加できます。</td></tr>`;
    } else {
      srvTbody.innerHTML = sortStagedList(instances, configSortState.pppoeSrv).map(({ item: s, idx }) => {
        return `
          <tr>
            <td><input type="text" class="table-input" value="${escapeHtml(s.name || '')}" maxlength="11" placeholder="例: OCN (最大11文字)" oninput="onPPPoEServerChanged(${idx}, 'name', this.value, this)"></td>
            <td style="text-align:center; white-space:nowrap;">
              <label class="vrf-toggle" title="閉域 VRF: ON にすると同一サービス内のクライアント同士のみ通信可能になります">
                <input type="checkbox" ${s.vrf_enabled ? 'checked' : ''}
                  onchange="onPPPoEServerChanged(${idx}, 'vrf_enabled', this.checked, this)">
                <span class="vrf-toggle-label">🔒 閉域</span>
              </label>
            </td>
            <td style="text-align:center;"><button class="btn-del-row" onclick="deletePPPoEServerRow(${idx})">削除</button></td>
          </tr>
        `;
      }).join('');
    }
  }

  // 2. クライアント認証セクション描画 (全 VLAN 共通)
  renderPPPoEUsersTable();
}

function formatPPPoEUsersToCSV(users) {
  if (!Array.isArray(users)) return '';
  const lines = [
    '# ユーザー名, パスワード, 割当IP, Service-Name, DDNSホスト名, 備考'
  ];
  users.forEach(u => {
    const uname = (u.username || '').trim();
    const pwd = (u.password || '').trim();
    const ip = (u.ip || '').trim();
    let srv = (u.service_name || u.ac_name || '*').trim() || '*';
    srv = srv.replace(/\s+/g, '_');
    const ddns = (u.ddns_v4 || '').trim();
    const note = (u.note || '').trim();

    // 全項目空の行はスキップ
    if (!uname && !pwd && !ip && !note && !ddns) return;

    lines.push(`${uname}, ${pwd}, ${ip}, ${srv}, ${ddns}, ${note}`);
  });
  return lines.join('\n');
}

function parsePPPoEUsersFromCSV(csvText) {
  const list = [];
  if (!csvText) return list;
  const lines = csvText.split(/\r?\n/);
  lines.forEach(rawLine => {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) return;

    let parts = [];
    if (line.includes('\t')) {
      parts = line.split('\t').map(s => s.trim());
    } else if (line.includes(',')) {
      parts = line.split(',').map(s => s.trim());
    } else {
      parts = line.split(/\s+/).map(s => s.trim());
    }

    if (parts.length === 0) return;

    const uname = parts[0] || '';
    const pwd = parts[1] || '';
    const ip = parts[2] || '';
    let srv = (parts[3] || '*').replace(/\s+/g, '_');
    if (!srv) srv = '*';

    let ddns = '';
    let note = '';

    if (line.includes(',') || line.includes('\t')) {
      ddns = parts[4] || '';
      if (parts.length > 5) {
        note = parts.slice(5).join(', ').trim();
      }
    } else {
      // スペース区切り形式
      if (parts.length === 5) {
        note = parts[4];
      } else if (parts.length >= 6) {
        ddns = parts[4];
        note = parts.slice(5).join(' ');
      }
    }

    list.push({
      username: uname,
      password: pwd,
      ip: ip,
      service_name: srv,
      ac_name: srv,
      ddns_v4: ddns,
      note: note
    });
  });
  return list;
}

function togglePPPoEUserEditMode() {
  const tableContainer = document.getElementById('cfg_pppoe_users_table_container');
  const csvContainer = document.getElementById('cfg_pppoe_users_csv_container');
  const toggleBtnText = document.getElementById('btn_pppoe_csv_toggle_text');
  const addBtn = document.getElementById('btn_pppoe_add_user');
  const textarea = document.getElementById('cfg_pppoe_users_csv_textarea');

  if (pppoeEditMode === 'table') {
    const users = getPPPoECommonUsers();
    if (textarea) textarea.value = formatPPPoEUsersToCSV(users);
    if (tableContainer) tableContainer.style.display = 'none';
    if (addBtn) addBtn.style.display = 'none';
    if (csvContainer) csvContainer.style.display = 'block';
    if (toggleBtnText) toggleBtnText.textContent = '📊 テーブル編集モード';
    pppoeEditMode = 'csv';
    if (textarea) textarea.focus();
  } else {
    applyPPPoECSVToTable();
    if (csvContainer) csvContainer.style.display = 'none';
    if (tableContainer) tableContainer.style.display = 'block';
    if (addBtn) addBtn.style.display = 'inline-block';
    if (toggleBtnText) toggleBtnText.textContent = '📝 CSV編集モード';
    pppoeEditMode = 'table';
    renderPPPoEUsersTable();
  }
}

function applyPPPoECSVToTable() {
  const textarea = document.getElementById('cfg_pppoe_users_csv_textarea');
  if (!textarea) return;

  if (!currentConfigStaging.pppoe) currentConfigStaging.pppoe = {};
  currentConfigStaging.pppoe.users = parsePPPoEUsersFromCSV(textarea.value);
  renderPPPoEUsersTable();
  onConfigInputChanged();
}

function onPPPoECSVInputChanged() {
  const textarea = document.getElementById('cfg_pppoe_users_csv_textarea');
  if (!textarea) return;

  if (!currentConfigStaging.pppoe) currentConfigStaging.pppoe = {};
  currentConfigStaging.pppoe.users = parsePPPoEUsersFromCSV(textarea.value);
  onConfigInputChanged();
}

function renderPPPoEUsersTable() {
  const usrTbody = document.getElementById('cfg_pppoe_users_tbody');
  if (!usrTbody) return;

  const usrList = getPPPoECommonUsers();
  const definedServices = getPPPoEDefinedServices();

  if (usrList.length === 0) {
    usrTbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-faint); padding:12px;">登録ユーザーがありません。「＋ ユーザー追加」または「CSV編集モード」から追加できます。</td></tr>`;
  } else {
    usrTbody.innerHTML = usrList.map((u, idx) => {
      let currentSrv = (u.service_name || u.ac_name || '*').trim() || '*';
      currentSrv = currentSrv.replace(/\s+/g, '_');
      let optionsHtml = `<option value="*">* (全サービス共通 / 未指定)</option>`;
      definedServices.forEach(s => {
        const isSel = (s === currentSrv);
        optionsHtml += `<option value="${escapeHtml(s)}"${isSel ? ' selected' : ''}>${escapeHtml(s)}</option>`;
      });
      if (currentSrv !== '*' && !definedServices.includes(currentSrv)) {
        optionsHtml += `<option value="${escapeHtml(currentSrv)}" selected>${escapeHtml(currentSrv)} (未定義)</option>`;
      }

      return `
        <tr ondragstart="onConfigRowDragStart(event, 'pppoeUsr', ${idx})" ondragover="onConfigRowDragOver(event, 'pppoeUsr', ${idx})" ondrop="onConfigRowDrop(event, 'pppoeUsr', ${idx})" ondragend="onConfigRowDragEnd(event)">
          <td class="row-order-cell">
            <span class="drag-handle" title="ドラッグして並び替え" onmousedown="onConfigDragHandleMouseDown(this)" onmouseup="onConfigDragHandleMouseUp(this)">⋮⋮</span>
          </td>
          <td><input type="text" class="table-input" value="${escapeHtml(u.username || '')}" placeholder="例: user01@example" oninput="onPPPoEUserChanged(${idx}, 'username', this.value)"></td>
          <td><input type="text" class="table-input" value="${escapeHtml(u.password || '')}" placeholder="パスワード" oninput="onPPPoEUserChanged(${idx}, 'password', this.value)"></td>
          <td><input type="text" class="table-input" value="${escapeHtml(u.ip || '')}" placeholder="192.168.1.1 / * / 空欄（プール）" oninput="onPPPoEUserChanged(${idx}, 'ip', this.value)"></td>
          <td>
            <select class="table-input pppoe-user-srv-select" data-user-idx="${idx}" onchange="onPPPoEUserChanged(${idx}, 'service_name', this.value); onPPPoEUserChanged(${idx}, 'ac_name', this.value);">
              ${optionsHtml}
            </select>
          </td>
          <td><input type="text" class="table-input ddns-input" value="${escapeHtml(u.ddns_v4 || '')}" placeholder="例: router1.pppoe.ocn.ad.jp" oninput="onPPPoEUserChanged(${idx}, 'ddns_v4', this.value); validateDDNSInput(this);"></td>
          <td><input type="text" class="table-input" value="${escapeHtml(u.note || '')}" placeholder="備考" oninput="onPPPoEUserChanged(${idx}, 'note', this.value)"></td>
          <td style="text-align:center;"><button class="btn-del-row" onclick="deletePPPoEUserRow(${idx})">削除</button></td>
        </tr>
      `;
    }).join('');
    usrTbody.querySelectorAll('.ddns-input').forEach(validateDDNSInput);
  }
}

function updatePPPoEUserServiceSelects() {
  const usrList = getPPPoECommonUsers();
  const definedServices = getPPPoEDefinedServices();

  const selects = document.querySelectorAll('.pppoe-user-srv-select');
  selects.forEach(selectEl => {
    const idx = parseInt(selectEl.getAttribute('data-user-idx'), 10);
    const u = usrList[idx] || {};
    let currentSrv = (u.service_name || u.ac_name || selectEl.value || '*').trim() || '*';
    currentSrv = currentSrv.replace(/\s+/g, '_');
    let optionsHtml = `<option value="*">* (全サービス共通 / 未指定)</option>`;
    definedServices.forEach(s => {
      const isSel = (s === currentSrv);
      optionsHtml += `<option value="${escapeHtml(s)}"${isSel ? ' selected' : ''}>${escapeHtml(s)}</option>`;
    });
    if (currentSrv !== '*' && !definedServices.includes(currentSrv)) {
      optionsHtml += `<option value="${escapeHtml(currentSrv)}" selected>${escapeHtml(currentSrv)} (未定義)</option>`;
    }
    if (selectEl.innerHTML !== optionsHtml) {
      selectEl.innerHTML = optionsHtml;
      selectEl.value = currentSrv;
    }
  });
}

function addPPPoEServerRow() {
  const instances = getPPPoEServerInstances();

  const existingNames = new Set(instances.map(s => (s.name || '').trim()).filter(Boolean));
  let nextNum = 1;
  let newName = `Group${nextNum}`;
  while (existingNames.has(newName)) {
    nextNum++;
    newName = `Group${nextNum}`;
  }

  instances.push({
    name: newName,
    vrf_enabled: false
  });

  syncPPPoEServicesToStaging();
  renderPPPoEConfigTab();
  onConfigInputChanged();
}

function deletePPPoEServerRow(idx) {
  const instances = getPPPoEServerInstances();
  if (instances[idx]) {
    instances.splice(idx, 1);
    syncPPPoEServicesToStaging();
    renderPPPoEConfigTab();
    onConfigInputChanged();
  }
}

function onPPPoEServerChanged(idx, key, val, inputEl) {
  const instances = getPPPoEServerInstances();
  const inst = instances[idx];
  if (!inst) return;

  if (key === 'name') {
    // スペースはアンダースコアに変換、最大11文字に制限
    let normalized = (val || '').replace(/\s+/g, '_');
    if (normalized.length > 11) {
      normalized = normalized.slice(0, 11);
    }
    if (inputEl && inputEl.value !== normalized) {
      const start = inputEl.selectionStart;
      const end = inputEl.selectionEnd;
      inputEl.value = normalized;
      if (start !== null && end !== null) {
        inputEl.setSelectionRange(Math.min(start, 11), Math.min(end, 11));
      }
    }
    val = normalized;
  } else if (key === 'vrf_enabled') {
    val = !!val; // boolean に正規化
  }
  inst[key] = val;
  syncPPPoEServicesToStaging();
  if (key === 'name') {
    updatePPPoEUserServiceSelects();
  }
  onConfigInputChanged();
}

function addPPPoEUserRow() {
  const usrList = getPPPoECommonUsers();
  usrList.unshift({ username: '', password: '', ip: '', service_name: '*', ac_name: '*', ddns_v4: '', note: '' });
  configSortState.pppoeUsr.col = '';
  updateConfigSortIndicators();
  syncPPPoECommonUsersToStaging();
  renderPPPoEConfigTab();
  onConfigInputChanged();
}

function deletePPPoEUserRow(idx) {
  const usrList = getPPPoECommonUsers();
  if (usrList[idx]) {
    usrList.splice(idx, 1);
    syncPPPoECommonUsersToStaging();
    renderPPPoEConfigTab();
    onConfigInputChanged();
  }
}

function onPPPoEUserChanged(idx, key, val) {
  const usrList = getPPPoECommonUsers();
  if (usrList[idx]) {
    if (key === 'service_name' || key === 'ac_name') {
      val = (val || '').replace(/\s+/g, '_');
    }
    usrList[idx][key] = val;
    syncPPPoECommonUsersToStaging();
    onConfigInputChanged();
  }
}
