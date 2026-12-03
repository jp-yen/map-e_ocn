# web-dashboard/collectors.py
"""
Section 3: Data Collectors
  - PPPoECollector : PPPoE セッション情報の収集・整形・死活監視
  - MAPECollector  : MAP-E トンネル情報の収集・整形・死活監視
"""

import datetime
import ipaddress
import json
import os
import re
import sys
import time

from constants import KEA_LEASE_CSV, LOG_DIR, DATA_DIR, PPPOE_SESSION_CACHE
from config_app import APP_CONFIG
from config_parsers import parse_ddns_conf
from config_manager import ConfigManager
from utils import (
    run_cmd, format_duration, normalize_datetime,
    load_pppoe_conf_notes, load_static_ip_notes,
    load_kea_subnet_vlan_map, load_tunnel_events, classify_mape_mode,
    KeaClient, delete_dynamic_mape_routes,
)
from ping_worker import (
    get_cached_ping,
    get_mape_ping_ipv4,
    sync_active_ping_targets,
    check_ndp_status,
    start_background_ping_worker,
)

__all__ = [
    "PPPoECollector",
    "MAPECollector",
    "get_cached_ping",
    "get_mape_ping_ipv4",
    "sync_active_ping_targets",
    "check_ndp_status",
    "start_background_ping_worker",
]


class PPPoECollector:
    """PPPoE セッション情報の収集・整形および並行死活監視を担当するコレクター"""

    @classmethod
    def collect(cls):
        notes = load_pppoe_conf_notes()

        # 1. 稼働中の ppp インターフェースを取得
        ppp_interfaces = cls._get_ppp_interfaces()

        # 2. 稼働中の pppd プロセス情報を取得
        pppd_procs = cls._get_pppd_procs()

        # 3. /var/log/pppoe-server.log から認証・IP マッピングを取得
        auth_by_remote_ip, _auth_by_pid = cls._parse_auth_logs()

        # 4. セッション統合
        active_clients = cls._synthesize_sessions(ppp_interfaces, pppd_procs, auth_by_remote_ip, notes)

        # 5. 並行 Ping 実行
        return cls._ping_enrich(active_clients)

    @staticmethod
    def _get_ppp_interfaces():
        ret, out, _ = run_cmd(["ip", "-j", "addr", "show"])
        interfaces = []
        if ret == 0 and out.strip():
            try:
                interfaces = json.loads(out)
            except Exception:
                pass

        ppp_interfaces = {}
        for iface in interfaces:
            name = iface.get("ifname", "")
            if name.startswith("ppp"):
                local_ip, remote_ip = "", ""
                for addr in iface.get("addr_info", []):
                    if addr.get("family") == "inet":
                        local_ip = addr.get("local", "")
                        remote_ip = addr.get("address", "")
                ppp_interfaces[name] = {
                    "local_ip": local_ip,
                    "remote_ip": remote_ip,
                    "flags": iface.get("flags", []),
                }
        return ppp_interfaces

    @staticmethod
    def _get_pppd_procs():
        sys_uptime = 0.0
        try:
            with open("/proc/uptime", "r") as f:
                sys_uptime = float(f.read().split()[0])
        except Exception:
            pass
        clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100

        # pppd の PID 一覧を取得 (pgrep を優先使用して全 /proc 走査をスキップ)
        candidate_pids = []
        ret, out, _ = run_cmd(["pgrep", "-x", "pppd"])
        if ret == 0 and out.strip():
            candidate_pids = [int(p) for p in out.split() if p.isdigit()]
        else:
            for pid_str in os.listdir("/proc"):
                if pid_str.isdigit():
                    candidate_pids.append(int(pid_str))

        pppd_procs = {}
        for pid in candidate_pids:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    raw = f.read().decode("latin1", errors="ignore").split("\x00")
                if any("pppd" in part for part in raw):
                    cmd_line = " ".join(raw)
                    sess_match = re.search(r"rp_pppoe_sess\s+(\d+):([0-9a-fA-F:]+)", cmd_line)
                    nic_match = re.search(r"nic-([^\s]+)", cmd_line)
                    remote_mac_match = re.search(r"remotenumber\s+([0-9a-fA-F:]+)", cmd_line)

                    proc_uptime = 0.0
                    try:
                        with open(f"/proc/{pid}/stat", "r") as f:
                            fields = f.read().split()
                            starttime_ticks = int(fields[21])
                            proc_uptime = max(0.0, sys_uptime - (starttime_ticks / clk_tck))
                    except Exception:
                        pass

                    sess_id = int(sess_match.group(1)) if sess_match else None
                    mac_val = (
                        remote_mac_match.group(1) if remote_mac_match else (sess_match.group(2) if sess_match else "")
                    ).upper()
                    pppd_procs[pid] = {
                        "sess_id": sess_id,
                        "mac": mac_val,
                        "nic": nic_match.group(1) if nic_match else "",
                        "proc_uptime": proc_uptime,
                        "cmd": cmd_line,
                    }
            except Exception:
                pass
        return pppd_procs

    @classmethod
    def _load_session_cache(cls):
        """
        セッション情報キャッシュ (pppoe_sessions.json) を読み込む。
        停止後の誤情報を防ぐため、最終更新タイムスタンプが 1時間 (3600秒) 以上前なら破棄してクリアする。
        """
        if not os.path.exists(PPPOE_SESSION_CACHE):
            return {}
        try:
            with open(PPPOE_SESSION_CACHE, "r", encoding="utf-8") as f:
                data = json.load(f)
            now = time.time()
            last_updated = data.get("last_updated", 0)
            if now - last_updated > 3600:
                return {}
            return data.get("sessions", {})
        except Exception as e:
            print(f"[PPPoE] Error loading session cache {PPPOE_SESSION_CACHE}: {e}", file=sys.stderr)
            return {}

    @classmethod
    def _save_session_cache(cls, sessions_dict):
        """現在アクティブなセッション情報をアトミックにキャッシュファイルへ保存・更新する。"""
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp_file = PPPOE_SESSION_CACHE + ".tmp"
            payload = {
                "last_updated": time.time(),
                "sessions": sessions_dict,
            }
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_file, PPPOE_SESSION_CACHE)
        except Exception as e:
            print(f"[PPPoE] Error saving session cache {PPPOE_SESSION_CACHE}: {e}", file=sys.stderr)

    @staticmethod
    def _parse_auth_logs():
        auth_by_remote_ip = {}
        auth_by_pid = {}
        log_paths = [
            os.path.join(LOG_DIR, "pppoe-server.log.1"),
            os.path.join(LOG_DIR, "pppoe-server.log"),
        ]
        pending_by_pid = {}
        for log_path in log_paths:
            if not os.path.exists(log_path):
                continue
            try:
                with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        m_auth = re.search(
                            r"^([A-Z][a-z]{2}\s+\d+\s+[\d:]+)\s+.*pppd\[(\d+)\]:\s+Peer\s+(.+?)\s+authenticated",
                            line,
                        )
                        if m_auth:
                            tstr, p, u = m_auth.groups()
                            p = int(p)
                            pending = pending_by_pid.setdefault(p, {})
                            pending["username"] = u.strip()
                            pending["time_str"] = tstr

                        m_mac = re.search(r"pppd\[(\d+)\]:\s+peer from calling number\s+([0-9a-fA-F:]+)", line)
                        if m_mac:
                            p, mac = m_mac.groups()
                            p = int(p)
                            pending = pending_by_pid.setdefault(p, {})
                            pending["mac"] = mac.upper()

                        m_ip = re.search(
                            r"^([A-Z][a-z]{2}\s+\d+\s+[\d:]+)\s+.*pppd\[(\d+)\]:\s+remote IP address\s+([\d\.]+)",
                            line,
                        )
                        if m_ip:
                            tstr, p, rip = m_ip.groups()
                            p = int(p)
                            pending = pending_by_pid.setdefault(p, {})
                            pending["remote_ip"] = rip
                            pending["time_str"] = tstr
                            auth_by_remote_ip[rip] = dict(pending)
                            auth_by_pid[p] = dict(pending)
            except Exception as e:
                print(f"[PPPoE] Error parsing log {log_path}: {e}", file=sys.stderr)
        return auth_by_remote_ip, auth_by_pid

    @staticmethod
    def _build_vrf_map():
        """APP_CONFIG からサービス名 -> VRF 有効フラグの辞書を構築する"""
        vrf_map = {}
        try:
            for s in getattr(APP_CONFIG, "pppoe_servers", []):
                sn = s.get("service_name") or s.get("ac_name")
                if sn:
                    vrf_map[sn] = s.get("vrf_enabled", False)
        except Exception:
            pass
        return vrf_map

    @staticmethod
    def _resolve_user_conf(remote_ip, matched_auth, cached, notes):
        """認証ログ・キャッシュ・pppoe.conf からユーザー名と設定情報を解決する"""
        username = matched_auth.get("username") or cached.get("username")
        user_conf = notes.get(username) if username else None
        if not user_conf:
            for uname, udata in notes.items():
                if udata.get("configured_ip", "").split("/")[0] == remote_ip:
                    username = uname
                    user_conf = udata
                    break
        return (username or "-"), (user_conf or {})

    @staticmethod
    def _match_pppd_proc(mac, local_ip, procs_by_mac, used_pids):
        """MAC アドレスおよびローカル IP で該当 pppd プロセスの PID を引き当てる"""
        if not mac or mac == "-" or mac not in procs_by_mac:
            return None
        for pid, pdata in procs_by_mac[mac]:
            if pid not in used_pids:
                if local_ip and local_ip != "-" and f"{local_ip}:" not in pdata.get("cmd", ""):
                    continue
                used_pids.add(pid)
                return pid
        return None

    @staticmethod
    def _detect_vrf_info(ifname, srv_key, vrf_map):
        """カーネル上の master リンクおよびサービス設定から VRF 有効性とデバイス名を判定する"""
        actual_master = None
        master_link = f"/sys/class/net/{ifname}/master"
        if os.path.islink(master_link):
            try:
                actual_master = os.path.basename(os.readlink(master_link))
            except Exception:
                pass
        cfg_vrf = vrf_map.get(srv_key, False)
        is_vrf = bool(actual_master or cfg_vrf)
        vrf_dev = actual_master or (f"vrf-{srv_key.replace(' ', '_')[:11]}" if cfg_vrf else None)
        return is_vrf, vrf_dev

    @classmethod
    def _synthesize_sessions(cls, ppp_interfaces, pppd_procs, auth_by_remote_ip, notes):
        # 過去のセッションキャッシュを読み込み（1時間以上前なら自動クリア済み）
        session_cache = cls._load_session_cache()
        updated_cache = {}
        now = time.time()
        vrf_map = cls._build_vrf_map()

        procs_by_mac = {}
        for pid, pdata in pppd_procs.items():
            procs_by_mac.setdefault(pdata["mac"], []).append((pid, pdata))

        used_pids = set()
        active_clients = []

        for ifname, ifinfo in sorted(ppp_interfaces.items()):
            remote_ip = ifinfo["remote_ip"]
            local_ip = ifinfo["local_ip"]
            matched_auth = auth_by_remote_ip.get(remote_ip, {})
            cached = session_cache.get(remote_ip, {})

            username, user_conf = cls._resolve_user_conf(remote_ip, matched_auth, cached, notes)
            note = user_conf.get("note", "")
            service_name = user_conf.get("service_name", user_conf.get("ac_name", "")) or cached.get("service_name", "")
            ac_name = service_name
            configured_ip = user_conf.get("configured_ip", "")
            mac = matched_auth.get("mac") or cached.get("mac") or "-"

            matched_pid = cls._match_pppd_proc(mac, local_ip, procs_by_mac, used_pids)
            if (not mac or mac == "-") and matched_pid:
                mac = pppd_procs.get(matched_pid, {}).get("mac", "-")

            vlan = pppd_procs.get(matched_pid, {}).get("nic", "-") if matched_pid else cached.get("vlan", "-")

            # 接続開始時刻: ログの time_str を優先、なければキャッシュから取得
            raw_time_str = matched_auth.get("time_str") or cached.get("connect_time") or "-"
            connect_time_str = normalize_datetime(raw_time_str)

            uptime_str = "-"
            dur_sec = 0.0
            if matched_pid and matched_pid in pppd_procs:
                dur_sec = pppd_procs[matched_pid].get("proc_uptime", 0.0)
                uptime_str = format_duration(dur_sec)

            # 現在接続中の情報をキャッシュに登録・更新（初回接続時刻を保持）
            if remote_ip and remote_ip != "-":
                first_connect_time = cached.get("connect_time")
                if not first_connect_time or first_connect_time == "-":
                    first_connect_time = connect_time_str

                updated_cache[remote_ip] = {
                    "interface": ifname,
                    "remote_ip": remote_ip,
                    "local_ip": local_ip,
                    "username": username,
                    "mac": mac,
                    "vlan": vlan,
                    "service_name": service_name,
                    "connect_time": first_connect_time,
                    "updated_at": now,
                }

            cidr_suffix = "/32"
            if configured_ip and "/" in configured_ip:
                try:
                    cidr_suffix = "/" + configured_ip.split("/")[1].strip()
                except Exception:
                    cidr_suffix = "/32"
            remote_ip_cidr = f"{remote_ip}{cidr_suffix}" if remote_ip and remote_ip != "-" else "-"
            ip_mode = "固定IP" if (configured_ip and configured_ip != "-") else "動的"

            is_vrf, vrf_dev = cls._detect_vrf_info(ifname, service_name or ac_name, vrf_map)

            active_clients.append({
                "interface": ifname,
                "remote_ip": remote_ip,
                "remote_ip_cidr": remote_ip_cidr,
                "local_ip": local_ip,
                "username": username,
                "service_name": service_name,
                "ac_name": ac_name,
                "note": note,
                "configured_ip": configured_ip,
                "ip_mode": ip_mode,
                "mac": mac,
                "vlan": vlan,
                "connect_time": connect_time_str,
                "uptime": uptime_str,
                "uptime_sec": dur_sec,
                "pid": matched_pid,
                "vrf_enabled": is_vrf,
                "vrf_device": vrf_dev,
                "status": "active",
            })

        # PPPoE は LCP keepalive で管理されているためパージせずそのまま全セッションを返す
        cls._save_session_cache(updated_cache)
        return active_clients

    @staticmethod
    def _ping_enrich(clients):
        for c in clients:
            ip = c.get("remote_ip")
            ok, rtt, _ = get_cached_ping(ip)
            c["ping_ok"] = ok
            c["ping_rtt"] = rtt
            c["is_online"] = bool(ok or c.get("status") == "active")
        return clients


class MAPECollector:
    """MAP-E クライアント情報の検出・集約および並行死活監視を担当するコレクター"""

    @classmethod
    def collect(cls):
        subnet_map = load_kea_subnet_vlan_map()
        tunnel_events = load_tunnel_events()
        static_notes_mac, static_notes_ip = load_static_ip_notes()
        try:
            ddns_map = parse_ddns_conf(ConfigManager.DDNS_CONF_PATH)
        except Exception:
            ddns_map = {}

        # 1. 稼働中のトンネルルート (mpe-common) を取得
        active_tunnels = cls._get_active_tunnels()
        if not active_tunnels:
            return []

        # 2. Kea リース情報を読み込む
        kea_leases_by_pfx = cls._load_kea_leases()

        # 3. IPv6 近隣探索 (NDP) キャッシュを取得
        neigh_cache = cls._load_neigh_cache()

        # 4. IPv6 ルーティングテーブルを取得
        v6_routes, v6_routes_all = cls._load_v6_routes()

        # 5. 各トンネル経路ごとにクライアント情報を合成
        clients = [
            cls._enrich_tunnel(
                tunnel,
                subnet_map,
                tunnel_events,
                kea_leases_by_pfx,
                neigh_cache,
                v6_routes,
                v6_routes_all,
                static_notes_mac,
                static_notes_ip,
                ddns_map=ddns_map,
            )
            for tunnel in active_tunnels
        ]

        # 6. 同じ MAC アドレスを持つ重複エントリを検出し、古いものをパージ（不要なカーネルルートも削除）
        clients = cls._purge_duplicate_macs(clients)

        # 7. 並行 Ping 実行 & 未接続の事前登録 (proto 250) ルートを除外
        enriched = cls._ping_enrich(clients)
        return [
            c for c in enriched
            if not c.get("preseed") or c.get("ping_ok") or c.get("ndp_ok") or c.get("has_active_lease")
        ]

    @classmethod
    def _purge_duplicate_macs(cls, clients):
        """
        同じ MAC アドレスを持つエントリが複数存在する場合、
        最新のプロビジョニング・接続時刻を持つエントリを残し、古いエントリをリストからパージする。
        パージされた古いエントリの不要なトンネルルート (mpe-common) もカーネルから削除する。
        """
        if not clients:
            return []

        def get_sort_key(c):
            for key in ("last_provisioned", "tunnel_created", "connect_start", "raw_lease_start"):
                val = c.get(key)
                if val and val != "-":
                    try:
                        clean_v = str(val).split("+")[0].split(".")[0].replace("T", " ").strip()
                        dt = datetime.datetime.strptime(clean_v, "%Y-%m-%d %H:%M:%S")
                        return dt.timestamp()
                    except Exception:
                        pass
            return 0.0

        grouped = {}
        no_mac_clients = []

        for c in clients:
            hw = (c.get("hwaddr") or "").strip().lower()
            if not hw or hw == "-":
                no_mac_clients.append(c)
            else:
                grouped.setdefault(hw, []).append(c)

        deduped_clients = []
        for hw, c_list in grouped.items():
            if len(c_list) == 1:
                deduped_clients.append(c_list[0])
            else:
                c_list.sort(key=lambda x: (get_sort_key(x), 1 if x.get("ndp_ok") else 0), reverse=True)
                newest = c_list[0]
                deduped_clients.append(newest)

                for older in c_list[1:]:
                    old_v4 = older.get("ipv4")
                    if old_v4 and old_v4 != newest.get("ipv4"):
                        print(
                            f"[MAPE-PURGE] Purging stale dynamic state for duplicate MAC {hw}: "
                            f"{old_v4} (keeping {newest.get('ipv4')})",
                            file=sys.stderr,
                        )
                        try:
                            delete_dynamic_mape_routes(old_v4)
                        except Exception as e:
                            print(f"[MAPE-PURGE] Failed to del route {old_v4}: {e}", file=sys.stderr)

                    old_pfx = older.get("prefix")
                    if old_pfx and old_pfx != "-" and old_pfx != newest.get("prefix") and older.get("has_active_lease"):
                        try:
                            KeaClient.delete_pd_lease(old_pfx)
                            run_cmd(["ip", "-6", "route", "del", old_pfx, "proto", "static"], privileged=True)
                            print(f"[MAPE-PURGE] Released stale PD lease {old_pfx} for moved MAC {hw}", file=sys.stderr)
                        except Exception as e:
                            print(f"[MAPE-PURGE] Failed to release stale PD lease {old_pfx}: {e}", file=sys.stderr)

                    old_iface = older.get("interface")
                    if old_iface and old_iface != "-" and old_iface != newest.get("interface"):
                        try:
                            res_n, out_n, _ = run_cmd(["ip", "-6", "neigh", "show", "dev", old_iface], privileged=True)
                            if res_n == 0:
                                for n_line in out_n.splitlines():
                                    if hw in n_line.lower():
                                        n_ip = n_line.split()[0]
                                        run_cmd(["ip", "-6", "neigh", "del", n_ip, "dev", old_iface], privileged=True)
                                        print(
                                            f"[MAPE-PURGE] Purged stale neigh {n_ip} on {old_iface} for duplicate MAC {hw}",
                                            file=sys.stderr,
                                        )
                        except Exception as e:
                            print(f"[MAPE-PURGE] Failed to del stale neigh on {old_iface}: {e}", file=sys.stderr)

        return deduped_clients + no_mac_clients

    @staticmethod
    def _parse_tunnel_route_line(line):
        """ip route 行から MAP-E トンネル基本情報を抽出する。非該当時は None。"""
        m = re.search(r"^([\d\.]+)(?:/(\d+))?\s+encap ip6.*?dst\s+([0-9a-fA-F:]+)", line)
        if not m:
            return None
        m_tbl = re.search(r"\btable\s+(\d+)\b", line)
        tbl_id = int(m_tbl.group(1)) if m_tbl else 254
        v4 = m.group(1)
        plen = m.group(2) or "32"
        ce_ip6 = m.group(3)
        m_dev = re.search(r"\bdev\s+([^\s]+)", line)
        dev = m_dev.group(1) if m_dev else "mpe-common"
        display_v4 = f"{v4}/{plen}" if plen != "32" else v4
        preseed = bool(re.search(r"\bproto\s+250\b", line))
        return {
            "ipv4": display_v4,
            "raw_ipv4": v4,
            "prefixlen": plen,
            "ce_ipv6": ce_ip6,
            "dev": dev,
            "preseed": preseed,
            "table": tbl_id,
            "psid": (tbl_id - 300) if (301 <= tbl_id <= 363) else 0,
        }

    @classmethod
    def _get_active_tunnels(cls):
        # table all により PBR テーブル (301..363) と main テーブルの両方を取得
        ret, out, _ = run_cmd(["ip", "route", "show", "table", "all", "dev", "mpe-common"])
        if ret != 0 or not out.strip():
            ret, out, _ = run_cmd(["ip", "route", "show", "dev", "mpe-common"])
            if ret != 0 or not out.strip():
                ret, out, _ = run_cmd(["ip", "route", "show"])

        if ret != 0:
            return []

        pbr_tunnels = []
        main_candidates = []
        pbr_seen_v4 = set()

        for line in out.splitlines():
            parsed = cls._parse_tunnel_route_line(line)
            if not parsed:
                continue
            tbl_id = parsed["table"]
            if 301 <= tbl_id <= 363:
                pbr_seen_v4.add(parsed["raw_ipv4"])
                pbr_tunnels.append(parsed)
            elif tbl_id == 254:
                main_candidates.append(parsed)

        # 既に PBR テーブルで登録されている同一 IPv4 のフォールバックルートは重複表示しない
        main_tunnels = [t for t in main_candidates if t["raw_ipv4"] not in pbr_seen_v4]
        return pbr_tunnels + main_tunnels

    @staticmethod
    def _load_kea_leases_from_csv():
        """CSV (.2 ローテーション含む) から Kea リース履歴・初回接続時刻を読み込む"""
        leases = {}
        for csv_path in (f"{KEA_LEASE_CSV}.2", KEA_LEASE_CSV):
            if not os.path.exists(csv_path):
                continue
            raw_text = None
            try:
                with open(csv_path, "r", encoding="utf-8", errors="ignore") as f:
                    raw_text = f.read()
            except PermissionError:
                ret_c, out_c, _ = run_cmd(["cat", csv_path], privileged=True)
                if ret_c == 0:
                    raw_text = out_c
            except Exception as e:
                print(f"[MAPE] Error reading {csv_path}: {e}", file=sys.stderr)

            if not raw_text:
                continue
            try:
                lines = [l.strip() for l in raw_text.splitlines() if l.strip()]
                if len(lines) > 1:
                    headers = lines[0].split(",")
                    for line in lines[1:]:
                        cols = line.split(",")
                        if len(cols) != len(headers):
                            continue
                        d = dict(zip(headers, cols))
                        if d.get("state", "0").strip() != "0":
                            continue
                        addr = d.get("address", "").strip()
                        plen = d.get("prefix_len", "56").strip()
                        if not addr:
                            continue
                        try:
                            net = ipaddress.IPv6Network(f"{addr}/{plen}", strict=False)
                            exp = int(d.get("expire", 0))
                            vlft = int(d.get("valid_lifetime", 7200))
                            st = exp - vlft if exp > 0 else 0
                            if net not in leases:
                                d["first_seen_st"] = st
                                leases[net] = d
                            else:
                                cur_first = leases[net].get("first_seen_st", st)
                                if st > 0 and (cur_first == 0 or st < cur_first):
                                    leases[net]["first_seen_st"] = st
                                if exp > int(leases[net].get("expire", 0)):
                                    saved_first = leases[net]["first_seen_st"]
                                    d["first_seen_st"] = saved_first
                                    leases[net] = d
                        except Exception:
                            pass
            except Exception as e:
                print(f"[MAPE] Error parsing {csv_path}: {e}", file=sys.stderr)
        return leases

    @staticmethod
    def _load_kea_leases_from_socket(csv_leases):
        """Kea 制御ソケット (lease6-get-all) からメモリ上のリアルタイムリースを取得する"""
        resp = KeaClient.send_cmd({"command": "lease6-get-all"})
        if resp.get("result") != 0:
            return None

        live_leases = {}
        for row in resp.get("arguments", {}).get("leases", []):
            if int(row.get("state", 0)) != 0:
                continue
            addr = (row.get("ip-address") or "").strip()
            plen = str(row.get("prefix-len", 56))
            if not addr:
                continue
            try:
                net = ipaddress.IPv6Network(f"{addr}/{plen}", strict=False)
                cltt = int(row.get("cltt", 0))
                vlft = int(row.get("valid-lft", 1800))
                exp = cltt + vlft if cltt > 0 else 0
                prev = csv_leases.get(net, {})
                first_st = prev.get("first_seen_st", 0)
                if cltt > 0 and (first_st == 0 or cltt < first_st):
                    first_st = cltt
                live_leases[net] = {
                    "address": addr,
                    "duid": row.get("duid", ""),
                    "valid_lifetime": str(vlft),
                    "expire": str(exp),
                    "subnet_id": str(row.get("subnet-id", "")),
                    "pref_lifetime": str(row.get("preferred-lft", 0)),
                    "lease_type": row.get("type", "IA_PD"),
                    "iaid": str(row.get("iaid", 0)),
                    "prefix_len": plen,
                    "hostname": row.get("hostname", ""),
                    "hwaddr": row.get("hw-address", ""),
                    "state": str(row.get("state", 0)),
                    "first_seen_st": first_st,
                }
            except Exception:
                pass
        return live_leases

    @classmethod
    def _load_kea_leases(cls):
        csv_leases = cls._load_kea_leases_from_csv()
        # Kea 制御ソケットでメモリ上のリアルタイムリースを正として同期
        live_leases = cls._load_kea_leases_from_socket(csv_leases)
        return live_leases if live_leases is not None else csv_leases

    @staticmethod
    def _load_neigh_cache():
        neigh_cache = {}
        ret_n, out_n, _ = run_cmd(["ip", "-6", "neigh", "show"])
        if ret_n == 0:
            for line in out_n.splitlines():
                parts = line.split()
                if len(parts) >= 4:
                    ip_addr = parts[0]
                    dev_val = parts[parts.index("dev") + 1] if "dev" in parts else ""
                    mac_val = parts[parts.index("lladdr") + 1] if "lladdr" in parts else ""
                    state = parts[-1]
                    is_router = "router" in parts
                    neigh_cache[(ip_addr, dev_val)] = {
                        "ip": ip_addr,
                        "dev": dev_val,
                        "mac": mac_val,
                        "state": state,
                        "is_router": is_router,
                    }
        return neigh_cache

    @staticmethod
    def _load_v6_routes():
        v6_routes = []
        v6_routes_all = []
        ret_v6, out_v6, _ = run_cmd(["ip", "-6", "route", "show"])
        if ret_v6 == 0:
            for line in out_v6.splitlines():
                m_via = re.search(r"^([0-9a-fA-F:]+/\d+)\s+via\s+([0-9a-fA-F:]+)\s+dev\s+([^\s]+)", line)
                if m_via:
                    pfx_str, gw_str, dev_str = m_via.groups()
                    try:
                        pfx_net = ipaddress.IPv6Network(pfx_str, strict=False)
                        entry = {"network": pfx_net, "gateway": gw_str, "dev": dev_str}
                        v6_routes.append(entry)
                        v6_routes_all.append(entry)
                    except Exception:
                        pass
                else:
                    m_kern = re.search(r"^([0-9a-fA-F:]+/\d+)\s+dev\s+([^\s]+)", line)
                    if m_kern:
                        pfx_str, dev_str = m_kern.groups()
                        try:
                            pfx_net = ipaddress.IPv6Network(pfx_str, strict=False)
                            v6_routes_all.append({"network": pfx_net, "gateway": None, "dev": dev_str})
                        except Exception:
                            pass
        return v6_routes, v6_routes_all

    @staticmethod
    def _match_v6_route(ce_ip6, v6_routes, v6_routes_all, neigh_cache):
        """CE IPv6 アドレスに一致する IPv6 経路を検索し (prefix_str, iface_val, gw_ip6) を返す"""
        matched_v6_route = None
        try:
            ce_ip6_obj = ipaddress.IPv6Address(ce_ip6)
            for r in v6_routes:
                if ce_ip6_obj in r["network"]:
                    matched_v6_route = r
                    break
            if not matched_v6_route:
                for r in v6_routes_all:
                    if ce_ip6_obj in r["network"]:
                        matched_v6_route = r
                        break
        except Exception:
            pass

        if matched_v6_route:
            prefix_str = str(matched_v6_route["network"])
            iface_val = matched_v6_route["dev"]
            gw_ip6 = matched_v6_route["gateway"] or "-"
            # SLAAC オンリンクルート: gateway が None の場合、同一 dev の NDP ルーターエントリから補完
            if gw_ip6 == "-" and iface_val and iface_val != "-":
                for (nip, ndev), ninfo in neigh_cache.items():
                    if ndev == iface_val and ninfo.get("is_router") and nip.startswith("fe80:"):
                        gw_ip6 = nip
                        break
            return prefix_str, iface_val, gw_ip6

        try:
            prefix_str = str(ipaddress.IPv6Network(f"{ce_ip6}/64", strict=False))
        except Exception:
            prefix_str = f"{ce_ip6}/64"
        return prefix_str, "-", "-"

    @staticmethod
    def _extract_lease_metadata(matched_lease, subnet_map, iface_val):
        """Kea リース情報から DUID / MAC / 時刻 / VLAN / IF 情報を抽出する"""
        duid = "-"
        hwaddr = "-"
        initial_lease_start_dt = "-"
        lease_start_dt = "-"
        lease_expire_dt = "-"
        valid_lft_str = "-"
        vlan_val = "-"

        if matched_lease:
            duid = matched_lease.get("duid", "-")
            hwaddr = matched_lease.get("hwaddr", "-")
            exp = int(matched_lease.get("expire", 0))
            vlft = int(matched_lease.get("valid_lifetime", 7200))
            first_st = int(matched_lease.get("first_seen_st", 0))
            if first_st > 0:
                initial_lease_start_dt = datetime.datetime.fromtimestamp(first_st).strftime("%Y-%m-%d %H:%M:%S")
            if exp > 0:
                st = exp - vlft
                lease_start_dt = datetime.datetime.fromtimestamp(st).strftime("%Y-%m-%d %H:%M:%S")
                if initial_lease_start_dt == "-":
                    initial_lease_start_dt = lease_start_dt
                lease_expire_dt = datetime.datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M:%S")
                valid_lft_str = f"{vlft}s"
            sid = str(matched_lease.get("subnet_id", ""))
            sub_info = subnet_map.get(sid, {})
            vlan_val = sub_info.get("vlan", "-")
            if sub_info.get("interface"):
                iface_val = sub_info.get("interface")

        if vlan_val == "-" and "." in iface_val:
            vlan_val = iface_val.split(".")[-1]

        return duid, hwaddr, initial_lease_start_dt, lease_start_dt, lease_expire_dt, valid_lft_str, vlan_val, iface_val

    @staticmethod
    def _resolve_hwaddr_and_vlan(ce_ip6, gw_ip6, hwaddr, iface_val, vlan_val, neigh_cache, v6_routes_all):
        """4段階フォールバックにより MAC アドレス / インターフェース / VLAN 番号を補完する"""
        # 1. CE IPv6 直近エントリ
        if hwaddr == "-" or iface_val == "-" or vlan_val == "-":
            for (nip, ndev), ninfo in neigh_cache.items():
                if nip == ce_ip6 and ninfo.get("mac"):
                    if hwaddr == "-":
                        hwaddr = ninfo["mac"]
                    if iface_val == "-" and ndev:
                        iface_val = ndev
                    break

        # 2. IPv6 ルートテーブルの dev (SLAAC /64 kernel route)
        if iface_val == "-":
            for r in v6_routes_all:
                try:
                    ce_addr = ipaddress.IPv6Address(ce_ip6)
                    if ce_addr in r["network"]:
                        iface_val = r["dev"]
                        break
                except Exception:
                    pass

        # 3. 同一 dev 内の近隣エントリから MAC を補完 (Modified EUI-64 優先)
        if hwaddr == "-" and iface_val != "-":
            try:
                ce_net = ipaddress.IPv6Network(f"{ce_ip6}/64", strict=False)
            except Exception:
                ce_net = None
            fallback_dev_mac = None
            for (nip, ndev), ninfo in neigh_cache.items():
                if ndev != iface_val or not ninfo.get("mac"):
                    continue
                if not fallback_dev_mac:
                    fallback_dev_mac = ninfo["mac"]
                if ce_net:
                    try:
                        n_addr = ipaddress.IPv6Address(nip)
                        if n_addr not in ce_net:
                            continue
                        exp_n = n_addr.exploded.split(":")
                        iid_n = "".join(exp_n[4:8])
                        if iid_n[6:10] == "fffe":
                            hwaddr = ninfo["mac"]
                            break
                    except Exception:
                        pass
            if hwaddr == "-" and fallback_dev_mac:
                hwaddr = fallback_dev_mac

        # 4. gateway_ipv6 で neigh_cache 検索
        if hwaddr == "-" and gw_ip6 != "-":
            for (nip, _ndev), ninfo in neigh_cache.items():
                if nip == gw_ip6 and ninfo.get("mac"):
                    hwaddr = ninfo["mac"]
                    break

        if vlan_val == "-" and iface_val and "." in iface_val:
            vlan_val = iface_val.split(".")[-1]

        return hwaddr, iface_val, vlan_val

    @staticmethod
    def _extract_psid(tunnel, ce_ip6):
        """トンネル情報または CE IPv6 末尾ヘクステットから PSID を抽出する"""
        psid_val = tunnel.get("psid", 0)
        if not psid_val:
            try:
                exp_v6 = ipaddress.IPv6Address(ce_ip6).exploded.split(":")
                last_hextet = exp_v6[7]
                if last_hextet != "0000":
                    psid_val = int(last_hextet[:2], 16)
            except Exception:
                psid_val = 0
        return psid_val

    @staticmethod
    def _resolve_client_note(vlan_val, v4, static_notes_mac, static_notes_ip):
        """VLAN 番号または IPv4 から登録済み備考を検索して返す"""
        client_note = ""
        if static_notes_mac:
            vlan_key = str(vlan_val).strip().lower()
            if vlan_key and vlan_key != "-" and vlan_key in static_notes_mac:
                client_note = static_notes_mac[vlan_key]
        if not client_note and static_notes_ip and v4 != "-":
            bare_v4 = v4.split("/")[0]
            if v4 in static_notes_ip:
                client_note = static_notes_ip[v4]
            elif bare_v4 in static_notes_ip:
                client_note = static_notes_ip[bare_v4]
        return client_note

    @classmethod
    def _enrich_tunnel(
        cls,
        tunnel,
        subnet_map,
        tunnel_events,
        kea_leases_by_pfx,
        neigh_cache,
        v6_routes,
        v6_routes_all,
        static_notes_mac=None,
        static_notes_ip=None,
        ddns_map=None,
    ):
        v4 = tunnel["ipv4"]
        ce_ip6 = tunnel["ce_ipv6"]

        prefix_str, iface_val, gw_ip6 = cls._match_v6_route(ce_ip6, v6_routes, v6_routes_all, neigh_cache)

        matched_lease = None
        try:
            p_net_obj = ipaddress.IPv6Network(prefix_str, strict=False)
            matched_lease = kea_leases_by_pfx.get(p_net_obj)
        except Exception:
            pass

        (
            duid,
            hwaddr,
            initial_lease_start_dt,
            lease_start_dt,
            lease_expire_dt,
            valid_lft_str,
            vlan_val,
            iface_val,
        ) = cls._extract_lease_metadata(matched_lease, subnet_map, iface_val)

        hwaddr, iface_val, vlan_val = cls._resolve_hwaddr_and_vlan(
            ce_ip6, gw_ip6, hwaddr, iface_val, vlan_val, neigh_cache, v6_routes_all
        )

        hostname = f"ce-{v4}.map.ocn.ad.jp"
        # ddns.conf の登録ホスト名があれば優先連動
        try:
            resolved_ddns = ddns_map if ddns_map is not None else parse_ddns_conf(ConfigManager.DDNS_CONF_PATH)
            ddns_ent = resolved_ddns.get(str(vlan_val)) if (vlan_val and vlan_val != "-") else None
            if ddns_ent:
                hostname = ddns_ent.get("v4") or ddns_ent.get("v6") or hostname
        except Exception:
            pass

        # IPv6 近隣探索 (NDP) 判定: Firewall等でPingが遮断されていてもNDPが健全なら接続中
        ndp_ok, ndp_state, ndp_mac = check_ndp_status(ce_ip6, gw_ip6, iface_val, neigh_cache, hwaddr=hwaddr)
        if hwaddr == "-" and ndp_mac:
            hwaddr = ndp_mac

        mode_display = classify_mape_mode(prefix_str, vlan_val, ce_ip6)
        psid_val = cls._extract_psid(tunnel, ce_ip6)

        tev = tunnel_events.get(v4) or tunnel_events.get(f"{v4}/32") or tunnel_events.get(v4.split("/")[0]) or {}
        tunnel_created = normalize_datetime(tev.get("tunnel_created", "-"))
        last_provisioned = normalize_datetime(tev.get("last_provisioned", "-"))

        start_candidates = []
        if initial_lease_start_dt != "-":
            start_candidates.append(normalize_datetime(initial_lease_start_dt))
        if tunnel_created != "-":
            start_candidates.append(tunnel_created)

        if start_candidates:
            connect_start = min(start_candidates)
        elif lease_start_dt != "-":
            connect_start = normalize_datetime(lease_start_dt)
        else:
            connect_start = "-"

        if tunnel_created == "-" and connect_start != "-":
            tunnel_created = connect_start

        client_note = cls._resolve_client_note(vlan_val, v4, static_notes_mac, static_notes_ip)
        has_active_lease = bool(matched_lease and int(matched_lease.get("expire", 0) or 0) > time.time())

        return {
            "prefix": prefix_str,
            "duid": duid,
            "hwaddr": hwaddr,
            "vlan": vlan_val,
            "interface": iface_val,
            "gateway_ipv6": gw_ip6,
            "ipv4": v4,
            "psid": psid_val,
            "ce_ipv6": ce_ip6,
            "hostname": hostname,
            "note": client_note,
            "connect_start": connect_start,
            "lease_start": connect_start,
            "initial_lease_start": normalize_datetime(initial_lease_start_dt),
            "raw_lease_start": normalize_datetime(lease_start_dt),
            "last_renewed": normalize_datetime(lease_start_dt),
            "lease_expire": normalize_datetime(lease_expire_dt),
            "valid_lifetime": valid_lft_str,
            "mode_display": mode_display,
            "tunnel_created": tunnel_created,
            "last_provisioned": last_provisioned,
            "preseed": bool(tunnel.get("preseed")),
            "has_active_lease": has_active_lease,
            "ndp_ok": ndp_ok,
            "ndp_state": ndp_state,
            "is_online": ndp_ok,
            "status": "active" if ndp_ok else "unreachable",
        }

    @staticmethod
    def _ping_enrich(clients):
        for c in clients:
            ce_ip6 = c.get("ce_ipv6")
            ok, rtt, target = get_cached_ping(ce_ip6)
            c["ping_target"] = target
            c["ping_ok"] = ok
            c["ping_rtt"] = rtt
            # MAP-E トンネルの開通状態はトンネル IPv4 への Ping 到達性を基準にする
            c["is_online"] = ok
            c["status"] = "active" if ok else "unreachable"
        return clients
