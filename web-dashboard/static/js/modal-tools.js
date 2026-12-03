// =============================================================================
// modal-tools.js — ツール系モーダル制御 (NTP ステータス / RustScan 全ポートスキャン)
//   依存: copyTextToClipboard() (modals.js), showToast() (main.js), escapeHtml() (tables.js)
// =============================================================================

// =============================================================================
// NTP Status Modal Handlers (chrony)
// =============================================================================
async function openNtpStatusModal() {
  const modal = document.getElementById('ntpStatusModal');
  if (!modal) return;
  modal.style.display = 'flex';
  await refreshNtpStatus();
}

function closeNtpStatusModal() {
  const modal = document.getElementById('ntpStatusModal');
  if (modal) modal.style.display = 'none';
}

async function refreshNtpStatus() {
  const loading = document.getElementById('ntpModalLoading');
  const content = document.getElementById('ntpModalContent');
  if (loading) loading.style.display = 'block';
  if (content) content.style.display = 'none';

  try {
    const res = await fetch('/api/ntp/status');
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    renderNtpStatus(data);
  } catch (err) {
    if (loading) {
      loading.innerHTML = `<div style="color:var(--accent-rose, #ef4444); padding:16px;">NTP ステータスの取得に失敗しました: ${typeof escapeHtml === 'function' ? escapeHtml(err.message) : err.message}</div>`;
    }
  }
}

function renderNtpStatus(data) {
  const loading = document.getElementById('ntpModalLoading');
  const content = document.getElementById('ntpModalContent');
  if (loading) loading.style.display = 'none';
  if (content) content.style.display = 'block';

  const esc = (typeof escapeHtml === 'function') ? escapeHtml : (s => String(s ?? ''));
  const trk = data.tracking || {};
  const stratum = trk['Stratum'] || '-';
  const refId = trk['Reference ID'] || '-';
  const lastOffset = trk['Last offset'] || '-';
  const freq = trk['Frequency'] || '-';

  // 1. Stratum バッジ
  const badge = document.getElementById('ntpStratumBadge');
  if (badge) {
    if (stratum === '10') {
      badge.textContent = `Stratum ${stratum} (ローカル時計)`;
      badge.style.background = 'rgba(245, 158, 11, 0.18)';
      badge.style.color = 'var(--accent-amber, #f59e0b)';
      badge.style.borderColor = 'rgba(245, 158, 11, 0.4)';
    } else if (stratum !== '-' && Number(stratum) > 0 && Number(stratum) < 16) {
      badge.textContent = `Stratum ${stratum} (同期中)`;
      badge.style.background = 'rgba(16, 185, 129, 0.18)';
      badge.style.color = 'var(--accent-emerald, #10b981)';
      badge.style.borderColor = 'rgba(16, 185, 129, 0.4)';
    } else {
      badge.textContent = `Stratum ${stratum} (未同期)`;
      badge.style.background = 'rgba(239, 68, 68, 0.18)';
      badge.style.color = 'var(--accent-rose, #ef4444)';
      badge.style.borderColor = 'rgba(239, 68, 68, 0.4)';
    }
  }

  // 2. ステータスカード
  const elSync = document.getElementById('ntpValSyncStatus');
  if (elSync) {
    if (stratum === '10') {
      elSync.innerHTML = '<span style="color:var(--accent-amber, #f59e0b);">● 単独稼働 (Local Orphan)</span>';
    } else if (stratum !== '-' && Number(stratum) > 0 && Number(stratum) < 16) {
      elSync.innerHTML = '<span style="color:var(--accent-emerald, #10b981);">● 正常同期中</span>';
    } else {
      elSync.innerHTML = '<span style="color:var(--accent-rose, #ef4444);">✕ 未同期</span>';
    }
  }

  const elRef = document.getElementById('ntpValRefId');
  if (elRef) elRef.textContent = refId;
  const elOff = document.getElementById('ntpValOffset');
  if (elOff) elOff.textContent = lastOffset;
  const elFreq = document.getElementById('ntpValFreq');
  if (elFreq) elFreq.textContent = freq;

  // 3. 上位 NTP Sources テーブル
  const tbody = document.getElementById('ntpSourcesTableBody');
  if (tbody) {
    const sources = data.sources || [];
    if (sources.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" style="padding:14px; text-align:center; color:var(--text-faint, #64748b);">登録された上位 NTP サーバーがありません (または到達不能)</td></tr>';
    } else {
      tbody.innerHTML = sources.map(s => {
        let stateBadge = '';
        if (s.state === '*') {
          stateBadge = '<span class="badge-mode" style="background:rgba(16,185,129,0.2); color:var(--accent-emerald, #10b981); border-color:rgba(16,185,129,0.4);">★ マスター</span>';
        } else if (s.state === '+') {
          stateBadge = '<span class="badge-mode" style="background:rgba(59,130,246,0.2); color:var(--accent-cyan, #06b6d4); border-color:rgba(59,130,246,0.4);">＋ 候補</span>';
        } else if (s.state === '-') {
          stateBadge = '<span class="badge-mode" style="background:rgba(148,163,184,0.15); color:var(--text-soft, #94a3b8);">－ 良好</span>';
        } else if (s.state === '?') {
          stateBadge = '<span class="badge-mode" style="background:rgba(239,68,68,0.15); color:var(--accent-rose, #ef4444); border-color:rgba(239,68,68,0.3);">？ 未達/不達</span>';
        } else {
          stateBadge = `<span class="badge-mode">${esc(s.state)}</span>`;
        }

        const reachVal = s.reach;
        const reachDisplay = (reachVal === '377')
          ? '<span style="color:var(--accent-emerald, #10b981); font-weight:600;">377 (良好)</span>'
          : (reachVal === '0')
            ? '<span style="color:var(--accent-rose, #ef4444); font-weight:600;">0 (未達)</span>'
            : `<span style="color:var(--accent-amber, #f59e0b);">${esc(reachVal)}</span>`;

        return `
          <tr style="border-bottom: 1px solid var(--border-subtle, rgba(255,255,255,0.06));">
            <td style="padding: 8px 10px;">${stateBadge}</td>
            <td style="padding: 8px 10px; font-weight: 600; color: var(--text-strong, #f8fafc); font-family: monospace;">${esc(s.name)}</td>
            <td style="padding: 8px 10px; font-family: monospace;">${esc(s.stratum)}</td>
            <td style="padding: 8px 10px; font-family: monospace;">${reachDisplay}</td>
            <td style="padding: 8px 10px; font-family: monospace;">${esc(s.poll)}</td>
            <td style="padding: 8px 10px; font-family: monospace; color: var(--text-soft, #94a3b8);">${esc(s.last_sample)}</td>
          </tr>
        `;
      }).join('');
    }
  }

  // 4. Raw テキスト
  const elRawTrk = document.getElementById('ntpRawTracking');
  if (elRawTrk) elRawTrk.textContent = data.raw_tracking || '-';
  const elRawCli = document.getElementById('ntpRawClients');
  if (elRawCli) elRawCli.textContent = data.raw_clients || '-';
}

// =============================================================================
// RustScan 全ポートスキャンモーダル制御 (エスケープシーケンス除去 & 高視認性フォーマッタ)
// =============================================================================
window._rustscanSource = null;
window._rustscanRawOutput = '';

function stripAnsiCodes(text) {
  if (!text) return '';
  return text.replace(/[\u001b\u009b][[()#;?]*(?:[0-9]{1,4}(?:;[0-9]{0,4})*)?[0-9A-ORZcf-nqry=><]/g, '');
}

function formatRustScanLogLine(rawLine) {
  const line = stripAnsiCodes(rawLine);
  const esc = (typeof escapeHtml === 'function') ? escapeHtml : (s => String(s ?? ''));
  const trimmed = line.trim();

  if (!trimmed) {
    return '<div>&nbsp;</div>';
  }

  // 1. オープンポート検出 (RustScan)
  if (trimmed.startsWith('Open ')) {
    return `<div style="color:#10b981; font-weight:700; background:rgba(16,185,129,0.1); padding:2px 6px; border-radius:4px; margin:2px 0;">🟢 [OPEN] ${esc(trimmed)}</div>`;
  }

  // 2. Nmap テーブルヘッダー
  if (trimmed.startsWith('PORT') && trimmed.includes('STATE')) {
    return `<div style="color:#38bdf8; font-weight:700; border-bottom:1px solid rgba(56,189,248,0.3); padding:4px 0 2px; margin-top:6px;">${esc(trimmed)}</div>`;
  }

  // 3. Nmap スキャン結果行 (open)
  if (/^\d+\/\w+\s+open\s+/.test(trimmed)) {
    return `<div style="color:#34d399; font-weight:600; padding:1px 0;">  ✔ ${esc(trimmed)}</div>`;
  }

  // 4. Nmap スキャン結果行 (filtered / closed)
  if (/^\d+\/\w+\s+(filtered|closed)\s+/.test(trimmed)) {
    return `<div style="color:#94a3b8; font-size:11.5px; padding:1px 0;">  · ${esc(trimmed)}</div>`;
  }

  // 5. ホスト疎通確認 / スキャン進行情報
  if (trimmed.startsWith('Host is up') || trimmed.startsWith('Initiating') || trimmed.startsWith('Completed') || trimmed.startsWith('Scanning')) {
    return `<div style="color:#60a5fa; font-size:11.5px;">ℹ ${esc(trimmed)}</div>`;
  }

  // 6. Nmap 完了行
  if (trimmed.startsWith('Nmap done:')) {
    return `<div style="color:#c084fc; font-weight:600; margin-top:6px; border-top:1px dashed rgba(192,132,252,0.3); padding-top:4px;">✨ ${esc(trimmed)}</div>`;
  }

  // 7. オープンポートなし / 警告
  if (trimmed.includes("didn't find any open ports") || trimmed.startsWith('[!]')) {
    return `<div style="color:#fbbf24; font-weight:600; background:rgba(245,158,11,0.1); padding:4px 8px; border-radius:4px; margin:4px 0;">⚠️ ${esc(trimmed)}</div>`;
  }

  // 8. ulimit / 内部情報
  if (trimmed.includes('ulimit value') || trimmed.startsWith('[~]') || trimmed.startsWith('[>]')) {
    return `<div style="color:#64748b; font-size:11px;">${esc(trimmed)}</div>`;
  }

  // 通常行
  return `<div style="color:#e2e8f0;">${esc(trimmed)}</div>`;
}

function openRustScanModal(targetIp, options = {}) {
  if (!targetIp || targetIp === '-' || targetIp === '0.0.0.0') {
    if (typeof showToast === 'function') {
      showToast('有効なスキャン対象 IPv4 アドレスがありません', false);
    } else {
      alert('有効なスキャン対象 IPv4 アドレスがありません');
    }
    return;
  }

  const vrf = options.vrf || '';
  const title = options.title || targetIp;

  // モーダル要素の初期化
  const elTarget = document.getElementById('rustscanTargetIp');
  if (elTarget) elTarget.textContent = `${targetIp} (${title})`;

  const elVrf = document.getElementById('rustscanVrfBadge');
  if (elVrf) {
    if (vrf) {
      elVrf.textContent = `VRF: ${vrf}`;
      elVrf.style.background = 'rgba(59, 130, 246, 0.2)';
      elVrf.style.color = 'var(--accent-cyan)';
      elVrf.style.borderColor = 'rgba(59, 130, 246, 0.4)';
    } else {
      elVrf.textContent = 'Global';
      elVrf.style.background = 'rgba(245, 158, 11, 0.18)';
      elVrf.style.color = 'var(--accent-amber)';
      elVrf.style.borderColor = 'rgba(245, 158, 11, 0.4)';
    }
  }

  const elCmd = document.getElementById('rustscanCmdText');
  if (elCmd) {
    elCmd.textContent = vrf
      ? `sudo ip vrf exec ${vrf} rustscan --accessible --no-banner --ulimit 5000 -b 2000 -t 1000 -a ${targetIp} -r 1-65535 -- -sV -Pn`
      : `sudo rustscan --accessible --no-banner --ulimit 5000 -b 2000 -t 1000 -a ${targetIp} -r 1-65535 -- -sV -Pn`;
  }

  const elStatus = document.getElementById('rustscanStatusBadge');
  if (elStatus) {
    elStatus.className = 'status-badge badge-active';
    elStatus.innerHTML = '<span class="pulse-dot" style="width:6px;height:6px;background:#f97316;"></span> スキャン中...';
  }

  const elStopBtn = document.getElementById('rustscanStopBtn');
  if (elStopBtn) elStopBtn.style.display = 'inline-block';

  window._rustscanRawOutput = `[RustScan] ターゲット ${targetIp} (1-65535 全ポート) への高速ポートスキャンを開始...\n`;

  const elOutput = document.getElementById('rustscanOutput');
  if (elOutput) {
    elOutput.innerHTML = `<div style="color:var(--accent-cyan); font-weight:600; margin-bottom:6px;">⚡ [RustScan] ターゲット ${targetIp} (全 65535 ポート) への高速走査を開始中...</div>`;
  }

  // 既存の接続があれば切断
  if (window._rustscanSource) {
    window._rustscanSource.close();
    window._rustscanSource = null;
  }

  // モーダル表示
  const modal = document.getElementById('rustscanModal');
  if (modal) modal.style.display = 'flex';

  // SSE 接続開始
  let url = `/api/rustscan/stream?host=${encodeURIComponent(targetIp)}`;
  if (vrf) {
    url += `&vrf=${encodeURIComponent(vrf)}`;
  }

  const es = new EventSource(url);
  window._rustscanSource = es;

  es.onmessage = function (e) {
    const rawLine = e.data || '';
    const cleanLine = stripAnsiCodes(rawLine);
    window._rustscanRawOutput += cleanLine + '\n';

    if (elOutput) {
      elOutput.insertAdjacentHTML('beforeend', formatRustScanLogLine(cleanLine));
      elOutput.scrollTop = elOutput.scrollHeight;
    }
  };

  es.addEventListener('done', function (e) {
    es.close();
    window._rustscanSource = null;
    if (elStatus) {
      elStatus.className = 'status-badge badge-active';
      elStatus.innerHTML = '<span class="pulse-dot" style="width:6px;height:6px;background:#10b981;"></span> スキャン完了';
    }
    if (elStopBtn) elStopBtn.style.display = 'none';

    const endMsg = `\n[✓] 全ポートスキャンが完了しました (終了コード: ${e.data})\n`;
    window._rustscanRawOutput += endMsg;
    if (elOutput) {
      elOutput.insertAdjacentHTML('beforeend', `<div style="color:#10b981; font-weight:700; margin-top:8px; padding-top:6px; border-top:1px solid rgba(16,185,129,0.3);">✔ 全ポートスキャンが正常に完了しました (終了コード: ${e.data})</div>`);
      elOutput.scrollTop = elOutput.scrollHeight;
    }
  });

  es.addEventListener('error', function (e) {
    if (e.data) {
      const errLine = stripAnsiCodes(e.data);
      window._rustscanRawOutput += `\n[!] エラー: ${errLine}\n`;
      if (elOutput) {
        elOutput.insertAdjacentHTML('beforeend', `<div style="color:#ef4444; font-weight:600; margin-top:6px;">❌ エラー: ${errLine}</div>`);
        elOutput.scrollTop = elOutput.scrollHeight;
      }
    }
    es.close();
    window._rustscanSource = null;
    if (elStatus) {
      elStatus.className = 'status-badge badge-unreachable';
      elStatus.innerHTML = 'スキャン終了';
    }
    if (elStopBtn) elStopBtn.style.display = 'none';
  });
}

function stopRustScan() {
  if (window._rustscanSource) {
    window._rustscanSource.close();
    window._rustscanSource = null;
  }
  const elStatus = document.getElementById('rustscanStatusBadge');
  if (elStatus) {
    elStatus.className = 'status-badge badge-unreachable';
    elStatus.innerHTML = '中断';
  }
  const elStopBtn = document.getElementById('rustscanStopBtn');
  if (elStopBtn) elStopBtn.style.display = 'none';

  const stopMsg = '\n[!] ユーザーによってスキャンが中断されました。\n';
  window._rustscanRawOutput += stopMsg;
  const elOutput = document.getElementById('rustscanOutput');
  if (elOutput) {
    elOutput.insertAdjacentHTML('beforeend', `<div style="color:#f59e0b; font-weight:600; margin-top:6px;">⏹ スキャンが手動停止されました。</div>`);
    elOutput.scrollTop = elOutput.scrollHeight;
  }
}

function closeRustScanModal() {
  stopRustScan();
  const modal = document.getElementById('rustscanModal');
  if (modal) modal.style.display = 'none';
}

function copyRustScanOutput() {
  const text = window._rustscanRawOutput || (document.getElementById('rustscanOutput') ? document.getElementById('rustscanOutput').innerText : '');
  if (!text || !text.trim()) {
    if (typeof showToast === 'function') {
      showToast('コピーする内容がありません', false);
    }
    return;
  }
  copyTextToClipboard(text)
    .then(() => {
      if (typeof showToast === 'function') {
        showToast('RustScan スキャン結果をコピーしました', true);
      }
    })
    .catch(err => {
      if (typeof showToast === 'function') {
        showToast('コピーに失敗しました: ' + err, false);
      }
    });
}
