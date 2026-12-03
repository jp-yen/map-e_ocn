# web-dashboard/ping_worker.py
"""
バックグラウンド死活監視 (Ping / NDP) ワーカーおよび放置トンネル自動回収モジュール。
"""

import datetime
import ipaddress
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from constants import WORKSPACE_DIR
from host_syncer import run_mape_tunnel_sync
from utils import (
    run_cmd,
    ping_target,
    load_tunnel_events,
    delete_dynamic_mape_routes,
)

# キャッシュ: key -> {"ok": bool, "rtt": str, "ping_target": str, "updated_at": float}
_PING_CACHE = {}
_PING_LOCK = threading.Lock()
_WATCHED_TARGETS = {}
_WORKER_STARTED = False
_TUNNEL_LAST_SEEN = {}  # ipv4 -> float timestamp

_VALID_NDP_STATES = {"REACHABLE", "DELAY", "PROBE"}


def _get_mape_collector():
    """collectors.py との循環 import を避けるための遅延取得ヘルパー"""
    from collectors import MAPECollector  # noqa: PLC0415
    return MAPECollector


def get_cached_ping(key):
    """キャッシュから Ping 死活状態を取得（完全ノンブロッキング）"""
    if not key or key in ("-", "0.0.0.0", "::"):
        return False, None, key
    with _PING_LOCK:
        entry = _PING_CACHE.get(key)
        if entry:
            return entry.get("ok", False), entry.get("rtt"), entry.get("ping_target", key)
    return False, None, key


def get_mape_ping_ipv4(v4_str):
    """
    MAP-E トンネル経由で対向 CE ルーターへ死活監視 Ping を送信するためのターゲット IPv4 を算出する。
    - /32 (動的・固定1IP): そのままの IP アドレス
    - サブネット (/28, /29 等): ルーターの先頭ホストアドレス (network_address + 1)
    """
    if not v4_str or v4_str in ("-", "0.0.0.0"):
        return None
    try:
        clean = v4_str.strip()
        if "/" in clean:
            net = ipaddress.IPv4Network(clean, strict=False)
            if net.prefixlen < 31:
                return str(net.network_address + 1)
            return str(net.network_address)
        return clean
    except Exception:
        return v4_str.split("/")[0]


def sync_active_ping_targets(pppoe_clients, mape_clients):
    """現在接続中のクライアント一覧に基づき監視対象ターゲットを同期更新"""
    new_targets = {}
    for c in pppoe_clients:
        ip = c.get("remote_ip")
        if ip and ip not in ("-", "0.0.0.0"):
            new_targets[ip] = {
                "type": "pppoe",
                "ip": ip,
                "vrf_device": c.get("vrf_device"),
                "interface": c.get("interface"),
            }

    for c in mape_clients:
        ce_ip6 = c.get("ce_ipv6")
        if ce_ip6 and ce_ip6 not in ("-", "::"):
            v4_raw = c.get("ipv4")
            v4_target = get_mape_ping_ipv4(v4_raw)
            new_targets[ce_ip6] = {
                "type": "mape",
                "ce_ipv6": ce_ip6,
                "gw_ipv6": c.get("gateway_ipv6"),
                "iface": c.get("interface"),
                "ipv4": v4_raw,
                "target_v4": v4_target,
                "status": c.get("status"),
            }

    # 事前登録トンネル (proto 250) も常時バックグラウンド監視対象に含め、自律接続 CE を即時検出する
    for t in _get_mape_collector()._get_active_tunnels():
        cip = t.get("ce_ipv6")
        if cip and cip not in new_targets:
            v4_raw = t.get("ipv4")
            new_targets[cip] = {
                "type": "mape",
                "ce_ipv6": cip,
                "ipv4": v4_raw,
                "target_v4": get_mape_ping_ipv4(v4_raw),
            }

    with _PING_LOCK:
        _WATCHED_TARGETS.clear()
        _WATCHED_TARGETS.update(new_targets)


def _eval_ndp_entry(ninfo):
    """NDP エントリの状態から (reachable, state, mac) を評価する。未確定時は None を返す。"""
    st = ninfo.get("state", "").upper()
    mac = ninfo.get("mac", "")
    if st in _VALID_NDP_STATES and mac:
        return True, st, mac
    if st == "FAILED":
        return False, "FAILED", ""
    return None


def check_ndp_status(ce_ip6, gw_ip6=None, iface_val=None, neigh_cache=None, hwaddr=None):
    """
    IPv6近隣探索 (NDP) キャッシュから対向CEのL2/L3到達性を判定する。
    Firewall等でICMP Pingが遮断されていても、NDPが REACHABLE / STALE 等であれば接続中と判定。
    ただし、Gateway IPv6 が明示的に FAILED の場合や、PERMANENT 単体の場合は未達とみなす。
    """
    if neigh_cache is None:
        neigh_cache = _get_mape_collector()._load_neigh_cache()

    # 1. Gateway IPv6 の状態をチェック (リンクローカルの疎通性)
    if gw_ip6 and gw_ip6 not in ("-", "::"):
        for (nip, ndev), ninfo in neigh_cache.items():
            if nip == gw_ip6 and (not iface_val or iface_val == "-" or ndev == iface_val):
                res = _eval_ndp_entry(ninfo)
                if res is not None:
                    return res

    # 2. CE IPv6 直近エントリをチェック
    if ce_ip6 and ce_ip6 not in ("-", "::"):
        if iface_val and iface_val != "-":
            entry = neigh_cache.get((ce_ip6, iface_val))
            if entry:
                res = _eval_ndp_entry(entry)
                if res is not None:
                    return res

        for (nip, _ndev), ninfo in neigh_cache.items():
            if nip == ce_ip6:
                res = _eval_ndp_entry(ninfo)
                if res is not None:
                    return res

    # 3. MAC アドレス指定によるチェック (CE物理インターフェースの健全性)
    if hwaddr and hwaddr != "-":
        mac_norm = hwaddr.lower().replace("-", ":")
        for (_nip, ndev), ninfo in neigh_cache.items():
            if iface_val and iface_val != "-" and ndev != iface_val:
                continue
            if ninfo.get("mac", "").lower() == mac_norm:
                st = ninfo.get("state", "").upper()
                if st in _VALID_NDP_STATES:
                    return True, st, ninfo.get("mac", "")

    # 4. CE IPv6 と同一 /64 サブネット内の NDP エントリをチェック
    if ce_ip6 and ce_ip6 not in ("-", "::"):
        try:
            ce_net = ipaddress.IPv6Network(f"{ce_ip6}/64", strict=False)
            for (nip, ndev), ninfo in neigh_cache.items():
                if iface_val and iface_val != "-" and ndev != iface_val:
                    continue
                try:
                    n_addr = ipaddress.IPv6Address(nip)
                    if n_addr in ce_net:
                        st = ninfo.get("state", "").upper()
                        mac = ninfo.get("mac", "")
                        if st in _VALID_NDP_STATES and mac:
                            return True, st, mac
                except Exception:
                    pass
        except Exception:
            pass

    return False, "FAILED", ""


def _cleanup_stale_tunnels():
    """ネイバーが見えない (NDP 不達) 状態が 10 分 (600秒) 以上継続した MAP-E トンネル経路・ネイバーを自動削除"""
    now = time.time()
    mape_collector = _get_mape_collector()
    try:
        active_tunnels = mape_collector._get_active_tunnels()
        if not active_tunnels:
            return
        neigh_cache = mape_collector._load_neigh_cache()
        events = load_tunnel_events()

        try:
            all_clients = mape_collector.collect()
            client_map = {c.get("ipv4"): c for c in all_clients if c.get("ipv4")}
        except Exception:
            client_map = {}

        for t in active_tunnels:
            v4 = t.get("ipv4")
            ce_ip6 = t.get("ce_ipv6")
            if not v4 or not ce_ip6:
                continue
            # mape-tunnel-sync が事前登録した経路 (proto 250) は自動削除しない
            # (未接続の自律型 CE 向けに常時保持する。削除は mape-tunnel-sync が担当)
            if t.get("preseed"):
                continue

            c_info = client_map.get(v4, {})
            hw = c_info.get("hwaddr")
            gw = c_info.get("gateway_ipv6")
            iface = c_info.get("interface")
            prefix = c_info.get("prefix")

            # ネイバーが可視 (L2/L3 近隣生存) か判定
            ping_ok, _, _ = get_cached_ping(ce_ip6)
            ndp_ok, _, _ = check_ndp_status(ce_ip6, gw, iface, neigh_cache, hwaddr=hw)
            is_alive = bool(ping_ok or ndp_ok)

            if is_alive:
                _TUNNEL_LAST_SEEN[v4] = now
            else:
                if v4 not in _TUNNEL_LAST_SEEN:
                    ev = events.get(v4, {})
                    t_str = ev.get("last_provisioned") or ev.get("tunnel_created")
                    t_epoch = None
                    if t_str and t_str != "-":
                        try:
                            clean_t = t_str.split("+")[0].split(".")[0].replace(" ", "T")
                            dt = datetime.datetime.fromisoformat(clean_t)
                            t_epoch = dt.timestamp()
                        except Exception:
                            pass
                    _TUNNEL_LAST_SEEN[v4] = t_epoch if t_epoch else (now - 601)

                inactive_sec = now - _TUNNEL_LAST_SEEN[v4]
                if inactive_sec >= 600:  # 10分以上ネイバー不達
                    print(
                        f"[TUNNEL-AUTOCLEAN] Purging stale tunnel route {v4} -> {ce_ip6} "
                        f"(neighbor unseen for {int(inactive_sec)}s)",
                        file=sys.stderr,
                    )
                    # 1. mpe-common 動的トンネルルート削除 (proto 250 事前登録ルートは保護)
                    delete_dynamic_mape_routes(v4)

                    # 2. 静的 (PERMANENT) ネイバーエントリの削除
                    if ce_ip6 and iface:
                        run_cmd(["ip", "-6", "neigh", "del", ce_ip6, "dev", iface], privileged=True)
                    if ce_ip6:
                        for (nip, ndev), _ninfo in neigh_cache.items():
                            if nip == ce_ip6:
                                run_cmd(["ip", "-6", "neigh", "del", nip, "dev", ndev], privileged=True)

                    # 3. 委任プレフィックスのルーティングが残っていれば削除
                    if prefix and prefix not in ("-", ""):
                        run_cmd(["ip", "-6", "route", "del", prefix], privileged=True)

                    _TUNNEL_LAST_SEEN.pop(v4, None)
                    run_mape_tunnel_sync(WORKSPACE_DIR)
    except Exception as e:
        print(f"[TUNNEL-AUTOCLEAN] Error: {e}", file=sys.stderr)


def _probe_target(item):
    """単一監視ターゲットへ Ping を送信し (key, ok, rtt, actual_target) を返す"""
    key, info = item
    ttype = info.get("type")
    if ttype == "pppoe":
        ip = info.get("ip")
        vrf_dev = info.get("vrf_device")
        iface = info.get("interface")
        ok, rtt = ping_target(ip, timeout=0.5, vrf=vrf_dev, iface=iface)
        return key, ok, rtt, ip
    if ttype == "mape":
        # MAP-E トンネルの IPv4 アドレスにのみ Ping を送信 (トンネル未確立時の誤判定を防止)
        v4_target = info.get("target_v4") or get_mape_ping_ipv4(info.get("ipv4"))
        v4_ok, rtt = (False, None)
        if v4_target and v4_target not in ("-", "0.0.0.0"):
            v4_ok, rtt = ping_target(v4_target, timeout=0.5)

        # アンダーレイ IPv6 (Gateway または CE IPv6) の近隣探索をリフレッシュ
        gw = info.get("gw_ipv6")
        iface = info.get("iface")
        ce_v6 = info.get("ce_ipv6")
        if gw and gw not in ("-", "::") and iface:
            ping_target(gw, timeout=0.2, iface=iface)
        elif ce_v6 and ce_v6 not in ("-", "::") and iface:
            ping_target(ce_v6, timeout=0.2, iface=iface)

        return key, v4_ok, rtt, v4_target or key
    return key, False, None, key


def _background_ping_worker_loop():
    """定期的に登録ターゲットの死活確認および放置トンネル自動削除を行うバックグラウンドスレッド"""
    while True:
        try:
            _cleanup_stale_tunnels()
        except Exception as e:
            print(f"[PingWorker] Error in tunnel cleanup: {e}", file=sys.stderr)

        try:
            with _PING_LOCK:
                targets = dict(_WATCHED_TARGETS)

            if targets:
                with ThreadPoolExecutor(max_workers=10) as executor:
                    results = list(executor.map(_probe_target, targets.items()))

                with _PING_LOCK:
                    now = time.time()
                    for key, ok, rtt, actual_target in results:
                        _PING_CACHE[key] = {
                            "ok": ok,
                            "rtt": rtt,
                            "ping_target": actual_target,
                            "updated_at": now,
                        }
        except Exception as e:
            print(f"[PingWorker] Error in background ping: {e}", file=sys.stderr)

        time.sleep(5)


def start_background_ping_worker():
    """バックグラウンド死活監視スレッドを起動（冪等）"""
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    _WORKER_STARTED = True

    # 起動直後の初期ターゲット登録
    try:
        tunnels = _get_mape_collector()._get_active_tunnels()
        init_targets = {}
        for t in tunnels:
            cip = t.get("ce_ipv6")
            if cip:
                init_targets[cip] = {"type": "mape", "ce_ipv6": cip, "ipv4": t.get("ipv4")}
        with _PING_LOCK:
            _WATCHED_TARGETS.update(init_targets)
    except Exception:
        pass

    t = threading.Thread(target=_background_ping_worker_loop, daemon=True, name="BackgroundPingWorker")
    t.start()
