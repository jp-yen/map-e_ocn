#!/usr/bin/env python3
"""
MAP-E 設定ファイル・Kea リース・DDNS (BIND9 nsupdate) 連携・アドレス正規化ヘルパー。
"""

import datetime
import ipaddress
import os
import subprocess
import syslog

from mape_env import BR_IPV4_MASK, MAPE_DYN_IPV4_POOL


def resolve_conf_path(env_var, filename, default_etc_path):
    """
    設定ファイルパスを以下の優先順で解決する:
      1. 環境変数 env_var
      2. リポジトリルート (<this_dir>/../<filename>)
      3. カレントディレクトリ (./<filename>)
      4. システム既定パス (default_etc_path)
    """
    here = os.path.dirname(os.path.realpath(__file__))
    candidates = [
        os.environ.get(env_var, ""),
        os.path.join(here, "..", filename),
        os.path.join(".", filename),
        default_etc_path,
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return default_etc_path


STATIC_IP_CONF_PATH = resolve_conf_path("STATIC_IP_CONF", "map-e-static-ip.conf", "/etc/map-e-static-ip.conf")
DDNS_CONF_PATH = resolve_conf_path("DDNS_CONF", "ddns.conf", "/etc/ddns.conf")
KEA_LEASE_FILE = os.environ.get("KEA_LEASE_FILE", "/var/lib/kea/kea-leases6.csv")


def _normalize_mac(mac_str):
    """MACアドレス文字列を小文字コロン区切り (aa:bb:cc:dd:ee:ff) に正規化する"""
    if not mac_str:
        return None
    m = mac_str.strip().lower().replace("-", ":")
    if ":" not in m and len(m) == 12:
        m = ":".join(m[i:i + 2] for i in range(0, 12, 2))
    return m


def _get_ipv4_pool_network():
    """MAPE_DYN_IPV4_POOL / BR_IPV4_MASK から IPv4Network オブジェクトを返す"""
    if "/" in MAPE_DYN_IPV4_POOL:
        return ipaddress.IPv4Network(MAPE_DYN_IPV4_POOL, strict=False)
    mask = int(BR_IPV4_MASK) if BR_IPV4_MASK else 16
    return ipaddress.IPv4Network(f"{MAPE_DYN_IPV4_POOL}/{mask}", strict=False)


def _expand_ipv6_prefix(clean_ip):
    """短縮記法や末尾コロン欠落を含む IPv6 プレフィックスをパース可能な :: 終端形式へ整形する"""
    base = clean_ip.split("%")[0].split("/")[0]
    if "::" in base or base.count(":") >= 7:
        return base
    return f"{base.rstrip(':')}::"


def extract_mac_from_eui64(ipv6_addr_str):
    """IPv6アドレスの下位64bitが Modified EUI-64 形式 (ff:fe) であれば MAC アドレスを逆算して返す"""
    try:
        exploded = ipaddress.IPv6Address(ipv6_addr_str.split("%")[0]).exploded.split(":")
        iid_hex = "".join(exploded[4:8])
        if iid_hex[6:10] != "fffe":
            return None
        mac_hex = iid_hex[0:6] + iid_hex[10:16]
        first_byte = int(mac_hex[0:2], 16) ^ 0x02
        rest_bytes = [mac_hex[i:i + 2] for i in range(2, 12, 2)]
        return ":".join([f"{first_byte:02x}"] + rest_bytes)
    except Exception:
        return None


def load_static_map(config_path=None, vlan_id=None):
    """map-e-static-ip.conf から VLAN ID に紐づく固定IPv4インターフェース (IPv4Interface) を返す"""
    if vlan_id is None:
        return None
    try:
        target_vlan = int(vlan_id)
    except (ValueError, TypeError):
        return None

    target_path = config_path if (config_path and os.path.exists(config_path)) else None
    if not target_path:
        target_path = resolve_conf_path("STATIC_IP_CONF", "map-e-static-ip.conf", "/etc/map-e-static-ip.conf")
    if not target_path or not os.path.exists(target_path):
        return None

    with open(target_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(",")
            if len(parts) >= 2 and parts[0].strip().isdigit() and int(parts[0].strip()) == target_vlan:
                val = parts[1].strip()
                if not val or val in ("-", "none", "null", "dynamic"):
                    return None
                try:
                    return ipaddress.IPv4Interface(val)
                except Exception as e:
                    syslog.syslog(syslog.LOG_WARNING, f"[STATIC-MAP] Invalid IPv4 prefix '{val}' for VLAN {target_vlan}: {e}")
                    return None
    return None


def load_ddns_map(config_path=None):
    """ddns.conf から MAC -> (v6_fqdn, v4_fqdn) および VLAN -> (v6_fqdn, v4_fqdn) を読み込む"""
    target_path = config_path if (config_path and os.path.exists(config_path)) else None
    if not target_path:
        target_path = resolve_conf_path("DDNS_CONF", "ddns.conf", "/etc/ddns.conf")
    if not target_path or not os.path.exists(target_path):
        return {}, {}

    mac_map, vlan_map = {}, {}
    try:
        with open(target_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 3:
                    key, v6_fqdn, v4_fqdn = parts[0], parts[1], parts[2]
                    if key.isdigit():
                        vlan_map[int(key)] = (v6_fqdn, v4_fqdn)
                    else:
                        mac_map[_normalize_mac(key)] = (v6_fqdn, v4_fqdn)
    except Exception as e:
        syslog.syslog(syslog.LOG_ERR, f"[DDNS-LOAD] Error reading {target_path}: {e}")

    return mac_map, vlan_map


def _iter_active_kea_leases():
    """Kea リースファイル (kea-leases6.csv) の有効なリース行を新しい順に辞書で yield する"""
    if not os.path.exists(KEA_LEASE_FILE):
        return
    try:
        with open(KEA_LEASE_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        if not lines:
            return
        headers = [h.strip() for h in lines[0].split(",")]
        for line in reversed(lines[1:]):
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < len(headers):
                continue
            row = dict(zip(headers, parts))
            if row.get("state", "0") not in ("0", "active", ""):
                continue
            row["hwaddr_norm"] = _normalize_mac(row.get("hwaddr", ""))
            yield row
    except Exception as e:
        syslog.syslog(syslog.LOG_ERR, f"[LEASE-PARSE] Error parsing lease file: {e}")


def get_pd_prefix_from_lease(mac_str):
    """Kea リースファイルから指定 MAC アドレスに委譲された最新の IA_PD プレフィックスを取得"""
    target_mac = _normalize_mac(mac_str)
    if not target_mac:
        return None
    for row in _iter_active_kea_leases():
        if row.get("hwaddr_norm") == target_mac and row.get("lease_type", "2") in ("2", "IA_PD", ""):
            return row.get("address")
    return None


def get_mac_from_pd_prefix(prefix_str):
    """Kea リースファイルから指定プレフィックスに合致するクライアント MAC アドレスを逆引き取得"""
    try:
        clean_target = prefix_str.split("%")[0].lower()
        target_net = ipaddress.IPv6Network(clean_target if "/" in clean_target else f"{clean_target}/56", strict=False)
    except Exception:
        return None
    for row in _iter_active_kea_leases():
        addr = row.get("address")
        if not addr:
            continue
        try:
            l_net = ipaddress.IPv6Network(f"{addr}/56", strict=False)
            if l_net.network_address == target_net.network_address and row.get("hwaddr_norm"):
                return row["hwaddr_norm"]
        except Exception:
            pass
    return None


def update_ddns_record(hostname, ip_str):
    """
    指定された hostname (FQDN) と ip_str (IPv4 または IPv6) に対して
    nsupdate を実行し、BIND9 の動的ゾーンを更新する。
    戻り値: (success: bool, is_changed: bool)
    """
    if not hostname or hostname == "-" or not ip_str:
        return False, False

    clean_hostname = hostname.rstrip(".")
    clean_ip = ip_str.split("%")[0].strip()

    try:
        ip_obj = ipaddress.ip_address(clean_ip)
    except ValueError:
        return False, False

    record_type = "AAAA" if ip_obj.version == 6 else "A"
    now_iso = datetime.datetime.now().astimezone().isoformat()

    script = "\n".join([
        "server 127.0.0.1",
        f"update delete {clean_hostname}. {record_type}",
        f"update add {clean_hostname}. 300 {record_type} {clean_ip}",
        f"update delete {clean_hostname}. TXT",
        f"update add {clean_hostname}. 300 TXT \"updated={now_iso}\"",
        "send",
        "",
    ])

    try:
        res = subprocess.run(["nsupdate"], input=script, text=True, capture_output=True, timeout=5)
        if res.returncode == 0:
            syslog.syslog(syslog.LOG_INFO, f"[DDNS-UPDATE] Updated {clean_hostname} -> {clean_ip} ({record_type}, updated={now_iso})")
            return True, False
        syslog.syslog(syslog.LOG_ERR, f"[DDNS-UPDATE] nsupdate failed for {clean_hostname}: {res.stderr}")
    except Exception as e:
        syslog.syslog(syslog.LOG_ERR, f"[DDNS-UPDATE] Error executing nsupdate: {e}")
    return False, False


def _lookup_ddns_fqdns(mac_str=None, vlan=None):
    """ddns.conf から該当する (v6_fqdn, v4_fqdn) タプルを検索する"""
    mac_map, vlan_map = load_ddns_map()
    if mac_str:
        fqdns = mac_map.get(_normalize_mac(mac_str))
        if fqdns:
            return fqdns
    if vlan is not None:
        try:
            return vlan_map.get(int(vlan))
        except (ValueError, TypeError):
            pass
    return None


def update_ddns(mac_str=None, target_v4=None, ce_ipv6=None, vlan=None):
    """ddns.conf に登録された AAAA (IPv6), A (IPv4) および TXT レコードを BIND9 へ登録"""
    if not target_v4 or not ce_ipv6:
        return False
    fqdns = _lookup_ddns_fqdns(mac_str=mac_str, vlan=vlan)
    if not fqdns:
        return False
    v6_fqdn, v4_fqdn = fqdns
    ok_v6, _ = update_ddns_record(v6_fqdn, ce_ipv6) if v6_fqdn and v6_fqdn != "-" else (False, False)
    ok_v4, _ = update_ddns_record(v4_fqdn, target_v4) if v4_fqdn and v4_fqdn != "-" else (False, False)
    return ok_v6 or ok_v4


def get_ddns_hostname(mac_str=None, target_v4=None, vlan=None):
    """ddns.conf から該当するホスト名 (FQDN) を取得する（未登録なら 'ce-{target_v4}.map.ocn.ad.jp'）"""
    default_hostname = f"ce-{target_v4}.map.ocn.ad.jp" if target_v4 else "ce.map.ocn.ad.jp"
    try:
        fqdns = _lookup_ddns_fqdns(mac_str=mac_str, vlan=vlan)
        if fqdns:
            v6_fqdn, v4_fqdn = fqdns
            if v4_fqdn and v4_fqdn != "-":
                return v4_fqdn
            if v6_fqdn and v6_fqdn != "-":
                return v6_fqdn
    except Exception as e:
        syslog.syslog(syslog.LOG_ERR, f"[DDNS-HOSTNAME] Error resolving hostname: {e}")
    return default_hostname
