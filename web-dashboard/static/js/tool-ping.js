const urlParams = new URLSearchParams(window.location.search);
const hostParam = urlParams.get('host');
const vrfParam = urlParams.get('vrf');

async function loadVrfs() {
  try {
    const res = await fetch('/api/vrfs');
    const data = await res.json();
    const sel = document.getElementById('vrfSelect');
    const vrfs = data.vrfs || [];
    for (const v of vrfs) {
      const opt = document.createElement('option');
      opt.value = v;
      opt.textContent = `🔒 VRF: ${v}`;
      if (vrfParam && vrfParam === v) opt.selected = true;
      sel.appendChild(opt);
    }
  } catch (e) {
    console.warn('Failed to load VRFs:', e);
  }
}

loadVrfs().then(() => {
  if (hostParam) {
    document.getElementById('hostInput').value = decodeURIComponent(hostParam);
    runPing();
  }
});

function runPing() {
  // CIDR 記法（192.168.1.1/24 など）をペーストされた場合、/ 以降を無視してアドレス部のみを使用
  const raw = document.getElementById('hostInput').value.trim();
  const host = raw.split('/')[0].trim();
  if (!host) return;

  const vrf = document.getElementById('vrfSelect').value;
  const count = document.getElementById('countSelect').value;
  const btn = document.getElementById('execBtn');
  const term = document.getElementById('termOutput');
  const status = document.getElementById('statusText');

  if (btn.disabled) return;
  btn.disabled = true;
  status.textContent = 'Ping 送信中... (リアルタイム表示)';
  const vrfNote = vrf ? ` [VRF: ${vrf}]` : '';
  term.textContent = `Pinging ${host}${vrfNote} with ${count} packets...\n`;

  let finished = false;
  let es = null;
  try {
    const vrfQuery = vrf ? `&vrf=${encodeURIComponent(vrf)}` : '';
    es = new EventSource(
      `/api/ping/stream?host=${encodeURIComponent(host)}&count=${count}${vrfQuery}`
    );

    es.addEventListener('message', (e) => {
      // ping の出力行がリアルタイムに届くたびに追記
      term.textContent += e.data + '\n';
      term.scrollTop = term.scrollHeight;
    });

    es.addEventListener('done', (e) => {
      const rc = parseInt(e.data, 10);
      status.textContent = (rc === 0)
        ? '🟢 応答あり (Success)'
        : '🔴 応答なし (Failed)';
      es.close();
      btn.disabled = false;
      finished = true;
    });

    es.addEventListener('error', (e) => {
      term.textContent += (e.data || 'Error') + '\n';
      status.textContent = 'エラー';
      es.close();
      btn.disabled = false;
      finished = true;
    });

    // タイムアウト保証（SSE が終了しない場合の安全策）
    setTimeout(() => {
      if (!finished && es) {
        es.close();
        btn.disabled = false;
        status.textContent = '⚠️ タイムアウト';
      }
    }, count * 5000 + 8000);
  } catch (err) {
    term.textContent += `Error: ${err.message}\n`;
    status.textContent = 'エラー';
    btn.disabled = false;
  }
}
