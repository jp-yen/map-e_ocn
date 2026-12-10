// =============================================================================
// config-actions.js — 設定エディター バリデーション & モーダル操作アクション
//   DDNS / PPPoE プール / 全体設定バリデーション
//   Reset / Discard / Apply / コンテナ再起動モーダルと実行処理
//   依存: config-editor.js (currentConfigLive, currentConfigStaging 等)
// =============================================================================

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
