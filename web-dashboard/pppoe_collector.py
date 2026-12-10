# web-dashboard/pppoe_collector.py
"""
PPPoECollector : PPPoE セッション情報の収集・整形・死活監視コレクター
"""

import json
import os
import re
import sys
import time

from constants import LOG_DIR, DATA_DIR, PPPOE_SESSION_CACHE
from config_app import APP_CONFIG
from utils import (
    run_cmd,
    format_duration,
    normalize_datetime,
    load_pppoe_conf_notes,
)
from ping_worker import get_cached_ping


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
