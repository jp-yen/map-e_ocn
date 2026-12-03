async function fetchInterfaces() {
  const grid = document.getElementById('ifGrid');
  try {
    const res = await fetch('/api/interfaces');
    const data = await res.json();
    const ifaces = data.interfaces || [];

    if (ifaces.length === 0) {
      grid.innerHTML = '<div style="color:var(--text-faint, #64748b);">インターフェース情報が取得できませんでした。</div>';
      return;
    }

    grid.innerHTML = ifaces.map(item => {
      const isUp = (item.flags || []).includes('UP');
      const mac = item.address || '-';
      const mtu = item.mtu || '-';
      const addrs = item.addr_info || [];

      const v4 = addrs
        .filter(a => a.family === 'inet')
        .map(a => `${a.local}/${a.prefixlen}${a.address && a.address !== a.local ? ' peer ' + a.address : ''}`);
      const v6 = addrs
        .filter(a => a.family === 'inet6')
        .map(a => `${a.local}/${a.prefixlen}`);

      return `
        <div class="if-card">
          <div class="if-header">
            <span class="if-name">${item.ifname}</span>
            <span class="badge ${isUp ? 'badge-up' : 'badge-down'}">${isUp ? 'UP' : 'DOWN'}</span>
          </div>
          <div class="if-details">
            <div class="detail-row">
              <span class="detail-label">MAC アドレス:</span>
              <span class="detail-val">${mac}</span>
            </div>
            <div class="detail-row">
              <span class="detail-label">MTU / 状態:</span>
              <span class="detail-val">${mtu} / ${item.operstate || '-'}</span>
            </div>
            <div class="detail-row" style="flex-direction:column; gap:4px; margin-top:4px;">
              <span class="detail-label">IPv4 アドレス:</span>
              <div class="detail-val" style="text-align:left;">
                ${v4.length ? v4.map(ip => `<div class="ip-tag">${ip}</div>`).join('') : '<span style="color:var(--text-faint, #64748b);">なし</span>'}
              </div>
            </div>
            <div class="detail-row" style="flex-direction:column; gap:4px;">
              <span class="detail-label">IPv6 アドレス:</span>
              <div class="detail-val" style="text-align:left;">
                ${v6.length ? v6.map(ip => `<div class="ip-tag">${ip}</div>`).join('') : '<span style="color:var(--text-faint, #64748b);">なし</span>'}
              </div>
            </div>
          </div>
        </div>
      `;
    }).join('');
  } catch (e) {
    grid.innerHTML = '<div style="color:var(--accent-rose, #f43f5e);">エラー: ' + e.message + '</div>';
  }
}

fetchInterfaces();
