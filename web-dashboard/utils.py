# web-dashboard/utils.py
"""
Section 2: System & Network Utilities
  - ファイル読み込みヘルパー群 (load_pppoe_conf_notes 等)
  - classify_mape_mode : MAP-E 接続方式の判定
  - run_cmd            : サブプロセス安全実行
  - format_duration / normalize_datetime : データ整形
  - get_fping_path / ping_target : 死活監視
  - KeaClient          : Kea DHCPv6 制御ソケット通信
  - get_container_statuses : Docker コンテナ稼働状況取得
"""

import datetime
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys

from constants import (
    WORKSPACE_DIR, KEA_LEASE_CSV, KEA_CTRL_SOCK, TUNNEL_EVENT_LOG,
)
from config_app import APP_CONFIG, calc_br_ipv6
from config_parsers import (
    resolve_config_path,
    parse_pppoe_users,
    parse_static_ips,
)


def load_pppoe_conf_notes():
    """
    pppoe.conf を解析し、ユーザー名ごとの設定情報（サービス名・備考・割当IP）を辞書で返す。
    形式: Username Password Client_IP_or_Subnet [Service_Name] [Note...]
    """
    notes = {}
    conf_path = resolve_config_path(
        "pppoe.conf",
        fallback_paths=("/app/workspace/pppoe.conf", "/app/pppoe.conf", "./pppoe.conf"),
    )
    if conf_path:
        try:
            for u in parse_pppoe_users(conf_path):
                notes[u["username"]] = {
                    "service_name": u["service_name"],
                    "ac_name": u["ac_name"],
                    "note": u["note"],
                    "configured_ip": u["ip"],
                }
        except Exception as e:
            print(f"[Config] Error reading {conf_path}: {e}", file=sys.stderr)
    return notes


def load_static_ip_notes():
    """
    map-e-static-ip.conf を解析し、VLAN番号および割当IPごとの備考情報を辞書で返す。
    形式: VLAN番号, IP, [Note...]
    """
    notes_by_key = {}
    notes_by_ip = {}
    target_path = resolve_config_path(
        "map-e-static-ip.conf",
        fallback_paths=(
            "/etc/map-e-static-ip.conf",
            "/app/workspace/map-e-static-ip.conf",
            "./map-e-static-ip.conf",
        ),
        env_var="STATIC_IP_CONF",
    )
    if target_path:
        dyn_vlans = set()
        try:
            for k in ("SLAAC_DYN_VLANS", "PD_DYN_VLANS", "HGW_DYN_VLANS"):
                dyn_vlans.update(str(v) for v in APP_CONFIG.get_vlan_list(k, []))
        except Exception:
            pass
        try:
            for entry in parse_static_ips(target_path):
                key = entry["vlan"].lower()
                ip_raw = entry["ip"]
                ip_clean = ip_raw.split("/")[0] if "/" in ip_raw else ip_raw
                note = entry["note"]
                if note:
                    notes_by_key[key] = note
                    if ip_clean and ip_clean != "-" and key not in dyn_vlans:
                        notes_by_ip[ip_clean] = note
        except Exception as e:
            print(f"[Config] Error reading {target_path}: {e}", file=sys.stderr)

    return notes_by_key, notes_by_ip


def load_kea_subnet_vlan_map():
    """Kea の subnet_id を VLAN 番号およびインターフェース名に対応付ける"""
    subnets = {}
    kea_conf = resolve_config_path(
        os.path.join("kea-dhcp6", "kea-dhcp6.conf"),
        fallback_paths=(
            os.path.join("/app", "workspace", "kea-dhcp6", "kea-dhcp6.conf"),
            "/app/kea-dhcp6.conf",
        ),
    )
    if kea_conf:
        try:
            with open(kea_conf, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            pattern = r'\{\s*"id":\s*(\d+).*?"interface":\s*"([^"]+)"'
            for m in re.finditer(pattern, text, re.DOTALL):
                sid = m.group(1)
                iface = m.group(2)
                vm = re.search(r"\.(\d+)$", iface)
                vlan = vm.group(1) if vm else iface
                subnets[sid] = {
                    "interface": iface,
                    "vlan": vlan,
                }
        except Exception as e:
            print(f"[Config] Error loading {kea_conf}: {e}", file=sys.stderr)
    return subnets


def load_tunnel_events():
    """
    /var/log/mape-tunnel-events.log を解析し、IPv4 をキーとする
    トンネル作成・プロビジョニング時刻の辞書を返す。
    フォーマット: EVENT_TYPE \t TIMESTAMP \t IPv4 \t CE_IPv6
    """
    events = {}
    event_lines = []
    if os.path.exists(TUNNEL_EVENT_LOG):
        try:
            with open(TUNNEL_EVENT_LOG, "r", encoding="utf-8", errors="ignore") as f:
                event_lines = f.readlines()
        except OSError:
            event_lines = []
    if not event_lines:
        # Compose 更新前のイベントは provisioning コンテナ内に残っているため、
        # ホスト側の共有ログが空の場合だけ読み出す。
        ret, out, _ = run_cmd([
            "docker", "exec", "mape-provisioning-server",
            "cat", "/var/log/mape-tunnel-events.log",
        ])
        if ret == 0:
            event_lines = out.splitlines()
    try:
        for line in event_lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            evt_type, evt_time, evt_ipv4 = parts[0], parts[1], parts[2]
            norm_time = normalize_datetime(evt_time)
            # /32 あり・なしの両方のキーで登録して検索漏れを防ぐ
            keys = [evt_ipv4]
            bare_ip = evt_ipv4.split("/")[0]
            if bare_ip != evt_ipv4:
                keys.append(bare_ip)
            else:
                keys.append(f"{evt_ipv4}/32")

            for k in keys:
                if k not in events:
                    events[k] = {
                        "tunnel_created": norm_time,
                        "last_provisioned": norm_time,
                    }
                else:
                    events[k]["last_provisioned"] = norm_time
                    if evt_type == "TUNNEL_CREATE":
                        events[k]["tunnel_created"] = norm_time
    except Exception as e:
        print(f"[Events] Error reading {TUNNEL_EVENT_LOG}: {e}", file=sys.stderr)
    return events


_VLAN_MODE_TABLE = (
    ("SLAAC_DYN_VLANS", [60, 61], "SLAAC (動的)"),
    ("PD_DYN_VLANS",    [62, 63], "DHCP-PD (動的)"),
    ("SLAAC_FIX_VLANS", [64, 65], "SLAAC (固定IP)"),
    ("PD_FIX_VLANS",    [66, 67], "DHCP-PD (固定IP)"),
)

_SEG_MODE_TABLE = {
    "1": "SLAAC (動的)",
    "2": "DHCP-PD (動的)",
    "3": "SLAAC (固定IP)",
    "4": "DHCP-PD (固定IP)",
}


def _format_hgw_mode(is_fixed: bool, is_pd: bool) -> str:
    proto = "DHCP-PD" if is_pd else "SLAAC"
    ip_type = "固定IP" if is_fixed else "動的"
    return f"HGW・{proto} ({ip_type})"


def classify_mape_mode(prefix_str, vlan_str, ce_ip6, config=None):
    """
    MAP-E の接続方式 (SLAAC動的/固定, DHCP-PD動的/固定, HGW・SLAAC動的/固定, HGW・DHCP-PD動的/固定) を判定して返す。
    返り値: 'SLAAC (動的)', 'SLAAC (固定IP)', 'DHCP-PD (動的)', 'DHCP-PD (固定IP)',
            'HGW・SLAAC (動的)', 'HGW・DHCP-PD (動的)', 'HGW・SLAAC (固定IP)', 'HGW・DHCP-PD (固定IP)'
    """
    cfg = config if config is not None else APP_CONFIG

    vlan = None
    if vlan_str and vlan_str != "-":
        m = re.search(r"(\d+)", str(vlan_str))
        if m:
            try:
                vlan = int(m.group(1))
            except ValueError:
                pass

    target_ip = prefix_str if (prefix_str and prefix_str != "-") else ce_ip6
    seg = ""
    fourth_hextet = ""
    is_pd_prefix = False
    if target_ip and target_ip != "-":
        try:
            if "/" in target_ip:
                clean_ip, pfx_len = target_ip.split("/", 1)
                if int(pfx_len.split("%")[0]) < 64:
                    is_pd_prefix = True
            else:
                clean_ip = target_ip.split("%")[0]
            exp = ipaddress.IPv6Address(clean_ip).exploded.split(":")
            if len(exp) >= 3:
                seg = exp[2].lower()
            if len(exp) >= 4:
                fourth_hextet = exp[3].lower()
        except Exception:
            pass

    # 第4ヘクステット下位バイトが 10 番台以上（HGW配下 /60 委譲: 動的 XX10 / 固定 0010）か判定
    is_hgw_pd_addr = False
    try:
        if fourth_hextet and (int(fourth_hextet, 16) & 0x00FF) >= 0x0010:
            is_hgw_pd_addr = True
    except Exception:
        pass
    is_hgw_pd = is_pd_prefix or is_hgw_pd_addr

    if vlan is not None:
        for key, defaults, mode_label in _VLAN_MODE_TABLE:
            if vlan in cfg.get_vlan_list(key, defaults):
                return mode_label
        if vlan in cfg.get_vlan_list("HGW_DYN_VLANS", []):
            return _format_hgw_mode(is_fixed=False, is_pd=is_hgw_pd)
        if vlan in cfg.get_vlan_list("HGW_FIX_VLANS", []):
            return _format_hgw_mode(is_fixed=True, is_pd=is_hgw_pd)

    # VLAN で判定できない場合はプレフィックスの第3ヘクステットから判定
    if seg:
        lead = seg[0]
        if lead in _SEG_MODE_TABLE:
            return _SEG_MODE_TABLE[lead]
        if lead == "5":
            return _format_hgw_mode(is_fixed=False, is_pd=is_hgw_pd)
        if lead == "6":
            return _format_hgw_mode(is_fixed=True, is_pd=is_hgw_pd)

    return "DHCP-PD (動的)"


def run_cmd(args, timeout=5, cwd=None, privileged=False):
    """コマンドを安全に実行し (returncode, stdout, stderr) を返す"""
    try:
        cmd = list(args)
        if privileged and os.geteuid() != 0:
            cmd = ["sudo"] + cmd
        res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, cwd=cwd)
        return res.returncode, res.stdout, res.stderr
    except Exception as e:
        return -1, "", str(e)


def delete_dynamic_mape_routes(ipv4_or_cidr=None):
    """
    mpe-common 上の動的トンネル経路を削除し、削除件数を返す。
    mape-tunnel-sync による事前登録ルート (proto 250) は常に保護する。
    ipv4_or_cidr を省略した場合は全宛先の動的トンネル経路を対象とする。
    """
    show_cmd = ["ip", "route", "show", "table", "all"]
    if ipv4_or_cidr and ipv4_or_cidr != "-":
        clean = ipv4_or_cidr.strip()
        dst_filter = clean if "/" in clean else f"{clean}/32"
        show_cmd.append(dst_filter)
    show_cmd.extend(["dev", "mpe-common"])

    ret_rt, out_rt, _ = run_cmd(show_cmd)
    if ret_rt != 0 or not out_rt.strip():
        return 0

    deleted = 0
    for r_line in out_rt.splitlines():
        if re.search(r"\bproto\s+250\b", r_line):
            continue
        m_dst = re.match(r"^(\S+)\s+encap\s+ip6\b", r_line.strip())
        if not m_dst:
            continue
        dst = m_dst.group(1)
        m_tbl = re.search(r"\btable\s+(\d+)\b", r_line)
        tbl_arg = ["table", m_tbl.group(1)] if m_tbl and m_tbl.group(1) != "254" else []
        if run_cmd(["ip", "route", "del", dst, "dev", "mpe-common", *tbl_arg], privileged=True)[0] == 0:
            deleted += 1
    return deleted


def format_duration(seconds):
    """秒数を読みやすい経過時間表記 (例: 1h 23m 45s) に変換する"""
    if seconds < 0:
        return "0s"
    days = int(seconds // 86400)
    hours = int((seconds % 86400) // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_MAP = MONTH_MAP


def normalize_datetime(val):
    """
    様々な形式の日時表現（Syslog形式 'Sep 4 20:27:30'、ISO8601形式 '2026-09-04T21:41:35+09:00'、
    UNIXエポック秒、等）を標準的な 'YYYY-MM-DD HH:MM:SS' 形式に統一する。
    """
    if not val or val == "-":
        return "-"
    if isinstance(val, (int, float)):
        try:
            return datetime.datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(val)

    val = str(val).strip()
    if not val or val == "-":
        return "-"

    # 1. 既に "YYYY-MM-DD HH:MM:SS" の場合
    if re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}$", val):
        return val

    # 2. ISO8601 "2026-09-04T21:41:35+09:00" または "2026-09-04T21:41:35"
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})", val)
    if m_iso:
        return f"{m_iso.group(1)} {m_iso.group(2)}"

    # 3. Syslog形式 "Sep  4 20:27:30" または "Sep 4 20:27:30"
    m_syslog = re.match(r"^([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2}:\d{2}:\d{2})", val)
    if m_syslog:
        mon_str, day_str, time_str = m_syslog.groups()
        mon = MONTH_MAP.get(mon_str.lower())
        if mon:
            year = datetime.datetime.now().year
            return f"{year:04d}-{mon:02d}-{int(day_str):02d} {time_str}"

    # 4. 数字のみ（エポック秒文字列）
    if re.match(r"^\d{9,10}(?:\.\d+)?$", val):
        try:
            return datetime.datetime.fromtimestamp(float(val)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass

    return val


_FPING_BIN = None


def get_fping_path():
    """fping バイナリの存在確認とパスキャッシュ"""
    global _FPING_BIN
    if _FPING_BIN is not None:
        return _FPING_BIN
    for p in ["/usr/bin/fping", "/usr/local/bin/fping"]:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            _FPING_BIN = p
            return _FPING_BIN
    ret, out, _ = run_cmd(["which", "fping"], timeout=1.0)
    if ret == 0 and out.strip():
        _FPING_BIN = out.strip()
        return _FPING_BIN
    _FPING_BIN = ""
    return _FPING_BIN


def ping_target(target_ip, timeout=0.5, vrf=None, iface=None):
    """IPv4 または IPv6 アドレスへ単発の高速 ICMP Echo 送信を行い死活を確認する。
    fping が利用可能な場合は優先使用し、L2環境を考慮して
    タイムアウトはデフォルト0.5秒（500ms）に設定。
    VRF デバイスやインターフェースが指定された場合は -I でバインドする。
    """
    if not target_ip or target_ip in ("0.0.0.0", "::", "-"):
        return False, None
    clean_ip = target_ip.split("/")[0].strip()
    is_v6 = ":" in clean_ip
    device = vrf or iface

    fping_bin = get_fping_path()
    if fping_bin:
        # fping: -e (elapsed RTT表示), -r 0 (リトライなし高速判定), -t <ms> (タイムアウトms)
        timeout_ms = int(timeout * 1000)
        cmd = [fping_bin, "-e", "-r", "0", "-t", str(timeout_ms)]
        if device:
            cmd.extend(["-I", str(device)])
        cmd.append(clean_ip)
        ret, out, err = run_cmd(cmd, timeout=timeout + 0.5)
        combined = (out + " " + err).strip()
        if ret == 0 and "is alive" in combined:
            m = re.search(r"\(([\d\.]+)\s*ms\)", combined)
            rtt = f"{m.group(1)} ms" if m else "OK"
            return True, rtt
        return False, None

    # フォールバック: 標準 ping コマンド
    cmd = ["ping"]
    if device:
        cmd.extend(["-I", str(device)])
    cmd.extend(["-6" if is_v6 else "-4", "-c", "1", "-W", str(max(1, int(timeout))), clean_ip])
    ret, out, _ = run_cmd(cmd, timeout=timeout + 0.5)
    if ret == 0:
        m = re.search(r"time=([\d\.]+)\s*ms", out)
        rtt = f"{m.group(1)} ms" if m else "OK"
        return True, rtt
    return False, None


class KeaClient:
    """Kea DHCPv6 UNIX ドメイン制御ソケット経由での制御コマンド送受信クラス"""

    @staticmethod
    def send_cmd(cmd_dict, timeout=3.0):
        sock_path = KEA_CTRL_SOCK
        payload = json.dumps(cmd_dict)

        def _recv_all(s):
            s.settimeout(timeout)
            s.connect(sock_path)
            s.sendall(payload.encode("utf-8"))
            resp_bytes = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp_bytes += chunk
                try:
                    return json.loads(resp_bytes.decode("utf-8"))
                except Exception:
                    continue
            if resp_bytes:
                return json.loads(resp_bytes.decode("utf-8"))
            return {"result": -1, "text": "No response"}

        if os.path.exists(sock_path):
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    return _recv_all(s)
            except PermissionError:
                pass
            except Exception as e:
                return {"result": -1, "text": str(e)}

        # /run/kea が root:root 750 のため、非 root 時は sudo 経由でソケット通信する
        py_helper = (
            "import socket,sys;"
            "s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);"
            f"s.settimeout({float(timeout)});"
            f"s.connect({sock_path!r});"
            "s.sendall(sys.stdin.buffer.read());"
            "buf=b'';\n"
            "while True:\n"
            " c=s.recv(4096)\n"
            " if not c: break\n"
            " buf+=c\n"
            " if buf.rstrip().endswith(b'}'): break\n"
            "sys.stdout.buffer.write(buf)"
        )
        try:
            proc = subprocess.run(
                ["sudo", "python3", "-c", py_helper],
                input=payload.encode("utf-8"),
                capture_output=True,
                timeout=timeout + 1.0,
            )
            if proc.returncode == 0 and proc.stdout:
                return json.loads(proc.stdout.decode("utf-8"))
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            return {"result": -1, "text": err_msg or f"Socket not found: {sock_path}"}
        except Exception as e:
            return {"result": -1, "text": str(e)}

    @classmethod
    def delete_pd_lease(cls, prefix_addr):
        """指定した IA_PD プレフィックスリースを Kea から削除し、CSV 側も直接クリーンアップする"""
        results = []
        addr = prefix_addr.split("/")[0].strip()

        deleted = False
        last_err = ""
        for ltype in ["IA_PD", "IA_NA"]:
            cmd = {
                "command": "lease6-del",
                "arguments": {
                    "ip-address": addr,
                    "type": ltype,
                },
            }
            resp = cls.send_cmd(cmd)
            res_code = resp.get("result", -1)
            res_text = resp.get("text", "")
            if res_code == 0:
                results.append(f"Kea lease6-del ({ltype}): success")
                deleted = True
                break
            elif ltype == "IA_PD":
                last_err = f"result {res_code} ({res_text})"

        if not deleted:
            results.append(f"Kea lease6-del: {last_err}")

        # CSV も即時更新 (書き込み可能な場合)
        if os.path.exists(KEA_LEASE_CSV) and os.access(KEA_LEASE_CSV, os.W_OK):
            try:
                with open(KEA_LEASE_CSV, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                if lines:
                    header = lines[0]
                    new_lines = [header] + [
                        l for l in lines[1:]
                        if not (l.strip().split(",") and l.strip().split(",")[0].strip() == addr)
                    ]
                    with open(KEA_LEASE_CSV, "w", encoding="utf-8") as f:
                        f.writelines(new_lines)
                    results.append(f"Cleaned CSV for {addr}")
            except Exception as e:
                results.append(f"CSV cleanup err: {e}")

        return results


# =============================================================================
# Section 4: Container Status Helpers
# =============================================================================

_CONTAINER_KEY_MAP = (
    ("radvd", "radvd"),
    ("bind9", "bind9"),
    ("kea_dhcp6", "kea-dhcp6"),
    ("axosyslog", "axosyslog"),
    ("chrony", "chrony"),
    ("provisioning_server", "mape-provisioning-server"),
)

_MAPE_ONLY_CONTAINER_KEYS = {"radvd", "kea_dhcp6", "provisioning_server"}


def get_container_statuses():
    """Docker コンテナの稼働状況を取得し、主要サービス別のステータス辞書を返す。"""
    ret, out, _ = run_cmd(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}"], timeout=3)
    raw = {}
    if ret == 0 and out:
        for line in out.splitlines():
            parts = line.strip().split("\t")
            if len(parts) >= 2:
                name = parts[0]
                state = parts[1].lower()
                status = parts[2] if len(parts) >= 3 else state
                level = "ok" if state == "running" else "down"
                if "unhealthy" in status.lower():
                    level = "warn"
                raw[name] = {
                    "name": name,
                    "state": state,
                    "status": status,
                    "level": level,
                }

    def _resolve(target_name):
        if target_name in raw:
            return raw[target_name]
        for k, v in raw.items():
            if target_name in k:
                return v
        return {"name": target_name, "state": "not_found", "status": "停止 / 未検出", "level": "down"}

    mape_enabled = any(APP_CONFIG.ipoe_vlans.values())
    result = {}
    for out_key, container_name in _CONTAINER_KEY_MAP:
        info = _resolve(container_name)
        if out_key in _MAPE_ONLY_CONTAINER_KEYS and not mape_enabled and info["state"] != "running":
            info = {
                "name": container_name,
                "state": "disabled",
                "status": "停止中 (PPPoE専用のため無効)",
                "level": "disabled",
            }
        result[out_key] = info
    result["pppoe"] = [_resolve("pppoe-server")]
    return result


# =============================================================================
# Section 5: 下位互換 re-export (log_utils へ分離した関数群の遅延解決)
# =============================================================================

_LOG_EXPORTS = {
    "parse_line_datetime",
    "detect_log_level",
    "read_tail_with_rotations",
    "fetch_logs_by_type",
}


def __getattr__(name: str):
    if name in _LOG_EXPORTS:
        import log_utils
        return getattr(log_utils, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
