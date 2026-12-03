// =============================================================================
// modals.js — モーダル・ダイアログ管理
//   Detail Modal (PPPoE/MAP-E 詳細)
//   Disconnect Modal (切断確認)
//   FortiGate Certificate Modal
//   ESC キーリスナー
//   依存: showToast(), loadData() (main.js), formatDateTime() (tables.js)
// =============================================================================
// Detail Modal Handlers
function openPPPoEDetail(idx) {
  const c = currentFilteredPPPoE[idx];
  if (!c) return;
  document.getElementById('detailModalIcon').textContent = '⚡';
  document.getElementById('detailModalTitle').textContent = `PPPoE クライアント詳細 (${c.username})`;

  const srvDisplay = c.service_name || c.ac_name;
  const srvMeta = (typeof pppoeServers !== 'undefined')
    ? pppoeServers.find(s => (s.service_name || s.ac_name) === srvDisplay)
    : null;
  const isVrf = Boolean(c.vrf_enabled ?? (srvMeta?.vrf_enabled ?? false));
  const vrfClass = isVrf ? ' server-ac-badge--vrf' : '';
  const vrfIcon = isVrf ? ' 🔒' : '';
  const vrfDevice = c.vrf_device || (isVrf && srvDisplay ? `vrf-${srvDisplay.replace(/\s+/g, '_').slice(0, 11)}` : null);

  const vrfBadge = document.getElementById('detailModalVrfBadge');
  if (vrfBadge) {
    vrfBadge.style.display = isVrf ? 'inline-block' : 'none';
  }

  const modeBadge = document.getElementById('detailModalModeBadge');
  const isFix = c.ip_mode === '固定IP';
  modeBadge.textContent = isFix ? '固定IP' : '動的';
  modeBadge.style.background = isFix ? 'rgba(16, 185, 129, 0.2)' : 'rgba(99, 102, 241, 0.2)';
  modeBadge.style.color = isFix ? 'var(--accent-emerald)' : 'var(--badge-accent-text)';
  modeBadge.style.borderColor = isFix ? 'rgba(16, 185, 129, 0.4)' : 'rgba(99, 102, 241, 0.4)';

  const rawIp = c.remote_ip_cidr || (c.remote_ip + '/32');
  const displayIp = rawIp.endsWith('/32') ? rawIp.slice(0, -3) : rawIp;
  const pingText = c.ping_ok
    ? `<span style="color:var(--accent-emerald); font-weight:600;">● 応答あり (${c.ping_rtt || '正常'})</span>`
    : `<span style="color:var(--accent-rose); font-weight:600;">✕ 応答なし</span>`;

  document.getElementById('detailModalBody').innerHTML = `
        <div class="detail-grid">
          <div class="detail-card">
            <div class="detail-label">ホスト名 (FQDN)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-size:13px; font-weight:600;" title="${c.ddns_v4 || '-'}">${c.ddns_v4 || '-'}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">備考 (Note)</div>
            <div class="detail-value nowrap" style="color:var(--accent-amber); font-weight:600;" title="${c.note || '-'}">${c.note || '-'}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">アカウント (ユーザー名)</div>
            <div class="detail-value user-tag nowrap" style="display:inline-block;">${c.username}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">クライアントIP</div>
            <div class="detail-value mono nowrap" style="color:var(--accent-cyan); font-weight:600; font-size:15px;">${displayIp}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">IF 名 (インターフェース)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-size:14px;">${c.interface}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">MAC アドレス</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-size:14px;">${c.mac || '-'}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">Service-Name</div>
            <div class="detail-value nowrap" style="display:flex; align-items:center;">
              ${(srvDisplay && srvDisplay !== '*')
      ? `<span class="server-ac-badge${vrfClass}" style="${getServiceBadgeStyle(srvDisplay)}">${srvDisplay}${vrfIcon}</span>`
      : '<span style="color:var(--text-faint);">-</span>'}
            </div>
          </div>
          <div class="detail-card">
            <div class="detail-label">閉域網分離 (VRF)</div>
            <div class="detail-value nowrap" style="display:flex; flex-direction:column; gap:2px;">
              ${isVrf
      ? `<span style="color:var(--accent-amber); font-weight:700; display:flex; align-items:center; gap:4px;">
                     <span>🔒</span> 有効 (${vrfDevice || 'VRF 分離中'})
                   </span>`
      : `<span style="color:var(--text-muted); font-weight:500;">無効 (グローバル / main)</span>`
    }
            </div>
          </div>
          <div class="detail-card">
            <div class="detail-label">接続 VLAN / 物理IF</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong);">${c.vlan || '-'}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">接続開始時刻</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft);">${formatDateTime(c.connect_time)}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">接続時間 (Uptime)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft); font-weight:600;">${c.uptime}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">プロセス PID</div>
            <div class="detail-value mono nowrap" style="color:var(--text-muted);">${c.pid || '-'}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">Ping 疎通</div>
            <div class="detail-value">${pingText}</div>
          </div>
        </div>
      `;

  document.getElementById('detailModalFooter').innerHTML = `
        <button class="btn-primary" style="padding:7px 14px; font-size:13px; display:inline-flex; align-items:center; gap:6px; background:linear-gradient(135deg, #f97316 0%, #ea580c 100%); border:none; color:#fff;" onclick="openRustScanModal('${c.remote_ip}', { vrf: '${vrfDevice || ''}', title: 'PPPoE: ${escapeHtml(c.username || c.remote_ip)}' })">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>
          ⚡ RustScan (全ポート)
        </button>
        <button class="btn-disconnect" style="padding:7px 14px; font-size:13px;" onclick="closeClientDetailModal(); confirmDisconnectPPPoE('${c.interface}', ${c.pid}, '${c.username}', '${c.remote_ip}')">切断</button>
        <button class="btn-cancel" onclick="closeClientDetailModal()">閉じる</button>
      `;
  document.getElementById('clientDetailModal').style.display = 'flex';
}

function openMAPEDetail(idx) {
  const c = currentFilteredMAPE[idx];
  if (!c) return;
  document.getElementById('detailModalIcon').textContent = '🔗';
  document.getElementById('detailModalTitle').textContent = `MAP-E クライアント詳細 (${c.ipv4})`;

  const vrfBadge = document.getElementById('detailModalVrfBadge');
  if (vrfBadge) {
    vrfBadge.style.display = 'none';
  }

  const modeBadge = document.getElementById('detailModalModeBadge');
  const mode = c.mode_display || 'DHCP-PD (動的)';
  const norm = String(mode).trim();
  let l1 = 'SLAAC';
  if (norm.includes('HGW')) {
    if (norm.includes('DHCP-PD') || norm.includes('PD')) {
      l1 = 'HGW・DHCP-PD';
    } else {
      l1 = 'HGW・SLAAC';
    }
  } else if (norm.includes('PD') || norm.includes('DHCP-PD')) {
    l1 = 'DHCP-PD';
  }
  const l2 = (norm.includes('固定') || norm.includes('fix') || norm.includes('static')) ? '固定' : '動的';

  const normKey = `${l1} ${l2}`;
  modeBadge.innerHTML = `<span class="badge-tier-main">${l1}</span><span class="badge-tier-sub">${l2}</span>`;
  modeBadge.className = 'server-ac-badge server-ac-badge--2tier';
  if (typeof getServiceBadgeStyle === 'function') {
    modeBadge.setAttribute('style', `${getServiceBadgeStyle(normKey)}`);
  }

  const pingText = c.ping_ok
    ? `<span style="color:var(--accent-emerald); font-weight:600;">● 応答あり (${c.ping_rtt || '正常'})</span>`
    : `<span style="color:var(--accent-rose); font-weight:600;">✕ 応答なし</span>`;

  document.getElementById('detailModalBody').innerHTML = `
        <div class="detail-grid">
          <!-- 1行目: 基本識別・備考 -->
          <div class="detail-card">
            <div class="detail-label">ホスト名 (FQDN)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-size:13px; font-weight:600;" title="${c.hostname}">${c.hostname}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">備考 (Note)</div>
            <div class="detail-value nowrap" style="color:var(--accent-amber); font-weight:600;" title="${c.note || '-'}">${c.note || '-'}</div>
          </div>

          <!-- 2行目: 物理・L2インターフェース -->
          <div class="detail-card">
            <div class="detail-label">IF 名 (インターフェース)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-size:14px;">${c.interface || '-'}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">MAC アドレス (HWADDR)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-size:14px;">${c.hwaddr !== '-' ? c.hwaddr : '-'}</div>
          </div>

          <!-- 3行目: 収容・ネットワークプレフィックス (左: VLAN / 右: 委任IPv6) -->
          <div class="detail-card">
            <div class="detail-label">VLAN 番号</div>
            <div class="detail-value mono nowrap" style="color:var(--text-strong); font-weight:600;">${c.vlan}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">委任 IPv6 プレフィックス</div>
            <div class="detail-value mono nowrap" style="color:var(--accent-primary-hover); font-size:12.5px; font-weight:600;" title="${c.prefix}">${c.prefix}</div>
          </div>

          <!-- 4行目: 通信アドレス (左: 割当IPv4 / 右: CE IPv6トンネル終端) -->
          <div class="detail-card">
            <div class="detail-label">割当 IPv4 アドレス</div>
            <div class="detail-value mono nowrap" style="color:var(--accent-cyan); font-size:15px; font-weight:700;">${c.ipv4}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">CE IPv6 アドレス (トンネル終端)</div>
            <div class="detail-value mono nowrap" style="color:var(--accent-primary-hover); font-size:11.8px; letter-spacing:-0.02em;" title="${c.ce_ipv6}">${c.ce_ipv6}</div>
          </div>

          <!-- 5行目: 共有ポート・対向BR (左: PSID / 右: Gateway IPv6リンクローカル) -->
          <div class="detail-card">
            <div class="detail-label">PSID (ポートセットID)</div>
            <div class="detail-value mono nowrap" style="color:var(--accent-cyan); font-weight:700; font-size:15px;">${c.psid ?? 0}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">Gateway IPv6 (リンクローカル)</div>
            <div class="detail-value mono nowrap" style="color:var(--accent-primary-hover); font-size:12px; letter-spacing:-0.01em;" title="${c.gateway_ipv6 || '-'}">${c.gateway_ipv6 || '-'}</div>
          </div>

          <!-- 6行目: 接続・トンネル日時 -->
          <div class="detail-card">
            <div class="detail-label">接続開始日時</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft);">${formatDateTime(c.connect_start || c.lease_start)}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">トンネル作成日時</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft);">${formatDateTime(c.tunnel_created)}</div>
          </div>

          <!-- 7行目: DHCP-PD リース日時 -->
          <div class="detail-card">
            <div class="detail-label">DHCP-PD リース開始 (初回 / 更新)</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft); font-size:12px;">
              ${formatDateTime(c.initial_lease_start || c.raw_lease_start)}
              ${c.last_renewed && c.last_renewed !== c.initial_lease_start && c.last_renewed !== '-' ? `<span style="font-size:11px;color:var(--text-muted);display:block;">更新: ${formatDateTime(c.last_renewed)}</span>` : ''}
            </div>
          </div>
          <div class="detail-card">
            <div class="detail-label">DHCP-PD 有効期限</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft);">${formatDateTime(c.lease_expire)} <span style="font-size:11px;color:var(--text-muted);">(${c.valid_lifetime})</span></div>
          </div>

          <!-- 8行目: プロビジョニング履歴・動的ステータス (Ping) -->
          <div class="detail-card">
            <div class="detail-label">最終プロビジョニング日時</div>
            <div class="detail-value mono nowrap" style="color:var(--text-soft);">${formatDateTime(c.last_provisioned)}</div>
          </div>
          <div class="detail-card">
            <div class="detail-label">Ping 疎通</div>
            <div class="detail-value">${pingText}</div>
          </div>

          <!-- 9行目: ハードウェア固有識別子 (全幅) -->
          <div class="detail-card" style="grid-column: 1 / -1;">
            <div class="detail-label">DHCPv6 DUID</div>
            <div class="detail-value mono nowrap" style="font-size:12px; color:var(--text-muted);" title="${c.duid}">${c.duid}</div>
          </div>
        </div>
      `;

  const targetV4 = (c.ping_target && !c.ping_target.includes(':') && c.ping_target !== '-')
    ? c.ping_target
    : (function(ip) {
        if (!ip || ip === '-' || ip === '0.0.0.0') return '';
        const clean = ip.trim();
        if (clean.includes('/')) {
          const parts = clean.split('/');
          const octets = parts[0].split('.');
          const prefixLen = parseInt(parts[1], 10);
          if (octets.length === 4 && prefixLen < 31) {
            octets[3] = String(Number(octets[3]) + 1);
            return octets.join('.');
          }
          return parts[0];
        }
        return clean;
      })(c.ipv4);

  const escHost = (typeof escapeHtml === 'function') ? escapeHtml(c.hostname || targetV4) : (c.hostname || targetV4);

  document.getElementById('detailModalFooter').innerHTML = `
        ${targetV4 ? `
        <button class="btn-primary" style="padding:7px 14px; font-size:13px; display:inline-flex; align-items:center; gap:6px; background:linear-gradient(135deg, #f97316 0%, #ea580c 100%); border:none; color:#fff;" onclick="openRustScanModal('${targetV4}', { title: 'MAP-E: ${escHost}' })">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>
          ⚡ RustScan (全ポート)
        </button>
        ` : ''}
        <button class="btn-disconnect" style="padding:7px 14px; font-size:13px;" onclick="closeClientDetailModal(); confirmDisconnectMAPE('${c.prefix}', '${c.ipv4}', '${c.ce_ipv6}')">切断</button>
        <button class="btn-cancel" onclick="closeClientDetailModal()">閉じる</button>
      `;
  document.getElementById('clientDetailModal').style.display = 'flex';
}

function closeClientDetailModal() {
  document.getElementById('clientDetailModal').style.display = 'none';
}

// Global ESC key listener to close modals
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' || e.key === 'Esc') {
    const ntpModal = document.getElementById('ntpStatusModal');
    if (ntpModal && ntpModal.style.display !== 'none') {
      closeNtpStatusModal();
      return;
    }
    const detailModal = document.getElementById('clientDetailModal');
    if (detailModal && detailModal.style.display !== 'none') {
      closeClientDetailModal();
      return;
    }
    const discModal = document.getElementById("disconnectModal");
    if (discModal && discModal.style.display !== "none") {
      closeModal();
      return;
    }
  }
});

// Modal Handlers
const modal = document.getElementById('disconnectModal');
const modalMessage = document.getElementById('modalMessage');
const modalConfirmBtn = document.getElementById('modalConfirmBtn');

function closeModal() {
  modal.style.display = 'none';
  modalConfirmBtn.onclick = null;
}

function confirmDisconnectPPPoE(ifname, pid, username, ip) {
  modalMessage.innerHTML = `
        以下の PPPoE セッションを強制切断しますか？<br><br>
        <strong>アカウント:</strong> ${username}<br>
        <strong>クライアント IP:</strong> ${ip}<br>
        <strong>インターフェース:</strong> ${ifname} (PID: ${pid})<br><br>
        <span style="color:var(--accent-rose); font-size:12px;">※切断シグナル (SIGTERM) を送信して pppd を終了します。</span>
      `;
  modalConfirmBtn.onclick = async () => {
    closeModal();
    try {
      const res = await fetch('/api/disconnect/pppoe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ interface: ifname, pid: pid })
      });
      const json = await res.json();
      if (json.success) {
        showToast(`PPPoE ${ifname} (${username}) を切断しました。`, true);
        setTimeout(() => loadData(true), 800);
      } else {
        showToast(`切断に失敗しました: ${json.error || '不明なエラー'}`, false);
      }
    } catch (e) {
      showToast(`エラーが発生しました: ${e.message}`, false);
    }
  };
  modal.style.display = 'flex';
}

function confirmDisconnectMAPE(prefix, ipv4, ce_ipv6) {
  modalMessage.innerHTML = `
        以下の MAP-E クライアントセッションを切断しますか？<br><br>
        <strong>IPv6 Prefix:</strong> ${prefix}<br>
        <strong>割り当て IPv4:</strong> ${ipv4}<br>
        <strong>CE IPv6:</strong> ${ce_ipv6}<br><br>
        <span style="color:var(--accent-rose); font-size:12px;">※Kea DHCPv6 リース情報、mpe-common トンネルルート、および近傍キャッシュを削除します。</span>
      `;
  modalConfirmBtn.onclick = async () => {
    closeModal();
    try {
      const res = await fetch('/api/disconnect/mape', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prefix: prefix, ipv4: ipv4, ce_ipv6: ce_ipv6 })
      });
      const json = await res.json();
      if (json.success) {
        showToast(`MAP-E クライアント (${prefix}) を切断しました。`, true);
        setTimeout(() => loadData(true), 800);
      } else {
        showToast(`切断に失敗しました: ${json.error || '不明なエラー'}`, false);
      }
    } catch (e) {
      showToast(`エラーが発生しました: ${e.message}`, false);
    }
  };
  modal.style.display = 'flex';
}

function confirmResetMAPE() {
  modalMessage.innerHTML = `
        MAP-E の接続状態をすべてリセットしますか？<br><br>
        <span style="color:var(--text-muted); font-size:12.5px;">
          切断操作をせずに CE 機器を入れ替えた場合などに実行してください。<br>
          以下を一括でクリアし、事前登録ルートを再同期します：
        </span>
        <ul style="margin: 8px 0 10px 18px; font-size: 12.5px; color: var(--text-soft);">
          <li>Kea DHCPv6 の全リース情報（IA_PD / IA_NA）</li>
          <li>DHCPv6-PD 動的 IPv6 経路および動的トンネル経路</li>
          <li>旧 MAC アドレスの PERMANENT / グローバル NDP キャッシュ</li>
        </ul>
        <span style="color:var(--accent-rose); font-size:12px;">※接続中の CE は一時的に通信が切れるため、CE 側で再接続（またはケーブル挿抜）を行ってください。</span>
      `;
  modalConfirmBtn.onclick = async () => {
    closeModal();
    try {
      const res = await fetch('/api/reset/mape', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({})
      });
      const json = await res.json();
      if (json.success) {
        showToast(json.message || 'MAP-E 状態をリセットしました。', true);
        setTimeout(() => loadData(true), 800);
      } else {
        showToast(`リセットに失敗しました: ${json.error || '不明なエラー'}`, false);
      }
    } catch (e) {
      showToast(`エラーが発生しました: ${e.message}`, false);
    }
  };
  modal.style.display = 'flex';
}

// FortiGate Certificate Modal Handlers
async function openCertModal() {
  const modal = document.getElementById('certModal');
  const box = document.getElementById('certCommandBox');
  const rbox = document.getElementById('refreshCommandBox');
  modal.style.display = 'flex';

  try {
    const res = await fetch('/api/cert/fortigate');
    if (!res.ok) throw new Error('証明書データの取得に失敗しました');
    const data = await res.json();
    box.textContent = data.import_command || '証明書が見つかりませんでした';
    rbox.textContent = data.refresh_command || '';
  } catch (err) {
    box.textContent = 'エラー: ' + err.message;
  }
}

function closeCertModal() {
  document.getElementById('certModal').style.display = 'none';
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (e) {
      // フォールバックへ移行
    }
  }
  // Firefox や HTTP 環境向けのフォールバック処理 (textarea + execCommand)
  const textArea = document.createElement('textarea');
  textArea.value = text;
  textArea.style.position = 'fixed';
  textArea.style.left = '-999999px';
  textArea.style.top = '-999999px';
  textArea.setAttribute('readonly', '');
  document.body.appendChild(textArea);
  textArea.focus();
  textArea.select();
  try {
    const successful = document.execCommand('copy');
    document.body.removeChild(textArea);
    if (!successful) {
      throw new Error('execCommand でのコピーに失敗しました');
    }
  } catch (err) {
    document.body.removeChild(textArea);
    throw err;
  }
}

function copyCertCommand() {
  const box = document.getElementById('certCommandBox');
  const btn = document.getElementById('btnCopyCert');
  copyTextToClipboard(box.textContent).then(() => {
    btn.textContent = '✓ コピー完了！';
    btn.classList.add('copied');
    showToast('FortiGate オレオレ証明書インポートコマンドをコピーしました', true);
    setTimeout(() => {
      btn.textContent = '📋 コピー';
      btn.classList.remove('copied');
    }, 2500);
  }).catch(err => {
    showToast('コピーに失敗しました: ' + err, false);
  });
}

function copyRefreshCommand() {
  const rbox = document.getElementById('refreshCommandBox');
  const btn = document.getElementById('btnCopyRefresh');
  copyTextToClipboard(rbox.textContent).then(() => {
    btn.textContent = '✓ コピー完了！';
    btn.classList.add('copied');
    showToast('再プロビジョニングコマンドをコピーしました', true);
    setTimeout(() => {
      btn.textContent = '📋 コピー';
      btn.classList.remove('copied');
    }, 2500);
  }).catch(err => {
    showToast('コピーに失敗しました: ' + err, false);
  });
}

