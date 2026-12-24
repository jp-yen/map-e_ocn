#!/usr/bin/env python3
"""
MAP-E (RFC 7597 / 商用OCN仕様) パラメータ算出・統合ファサードモジュール。
純粋計算ロジックに加え、mape_env / mape_config / mape_net の公開シンボルを再エクスポートする。
"""

import ipaddress
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from mape_env import (  # noqa: F401
    BASE_SUBNET,
    BR_GW_SUFFIX,
    BR_IPV4_ADDR,
    BR_IPV4_MASK,
    MAPE_DYN_IPV4_POOL,
    BR_IPV6,
    CFG,
    HGW_DYN_PREFIX_BASE,
    HGW_FIX_PREFIX_BASE,
    HGW_FIX_VLANS,
    HGW_PD_DELEGATED_LEN,
    HGW_DYN_VLANS,
    MAPE_HGW_FIX_PREFIX,
    MAPE_HGW_PREFIX,
    ACCESS_IF,
    MAPE_PD_FIX_PREFIX,
    MAPE_PD_PREFIX,
    PD_DYN_VLANS,
    PD_FIX_PREFIX_BASE,
    PD_FIX_VLANS,
    PD_DYN_PREFIX_BASE,
    SLAAC_DYN_PREFIX_BASE,
    SLAAC_DYN_VLANS,
    SLAAC_FIX_PREFIX_BASE,
    SLAAC_FIX_VLANS,
    _CFG,
)
from mape_config import (  # noqa: F401
    DDNS_CONF_PATH,
    KEA_LEASE_FILE,
    STATIC_IP_CONF_PATH,
    _expand_ipv6_prefix,
    _get_ipv4_pool_network,
    _iter_active_kea_leases,
    _lookup_ddns_fqdns,
    _normalize_mac,
    extract_mac_from_eui64,
    get_ddns_hostname,
    get_mac_from_pd_prefix,
    get_pd_prefix_from_lease,
    load_ddns_map,
    load_static_map,
    resolve_conf_path,
    update_ddns,
    update_ddns_record,
)
from mape_net import (  # noqa: F401
    MAPE_FWMARK_BASE,
    MAPE_PBR_TABLE_BASE,
    TUNNEL_EVENT_LOG,
    _iter_ndp_entries,
    _write_tunnel_event,
    cleanup_stale_neighbor_and_routes,
    cleanup_stale_neighbor_entries,
    ensure_mape_pbr_and_nft,
    ensure_tunnel_dev,
    get_mac_from_ndp,
    get_tunnel_dev_name,
    setup_tunnel_route,
)

# 6接続方式の定義テーブル: (segment, base_key, vlans_key, prefix_key, is_dyn)
_MODE_SPECS = (
    ("slaac_dyn", "SLAAC_DYN_PREFIX_BASE",       "SLAAC_DYN_VLANS", None,                  True),
    ("pd_dyn",    "PD_DYN_PREFIX_BASE",             "PD_DYN_VLANS",    "MAPE_PD_PREFIX",      True),
    ("slaac_fix", "SLAAC_FIX_PREFIX_BASE", "SLAAC_FIX_VLANS", None,                  False),
    ("pd_fix",    "PD_FIX_PREFIX_BASE",         "PD_FIX_VLANS",    "MAPE_PD_FIX_PREFIX",  False),
    ("hgw_dyn",   "HGW_DYN_PREFIX_BASE",         "HGW_DYN_VLANS",       "MAPE_HGW_PREFIX",     True),
    ("hgw_fix",   "HGW_FIX_PREFIX_BASE",     "HGW_FIX_VLANS",   "MAPE_HGW_FIX_PREFIX", False),
)
_MODE_BY_NAME = {m[0]: m for m in _MODE_SPECS}


def calc_psid_from_vlan(vlan_id):
    """商用 OCN 1,008 ポート仕様の PSID (1..63) を VLAN ID から決定論的に算出する"""
    return ((int(vlan_id) - 1) % 63) + 1


def calc_bmr_rule_v4_net(vlan_id):
    """MAPE_DYN_IPV4_POOL (/16) から VLAN ID 向けの BMR Rule IPv4 /20 ネットワークを算出する"""
    pool_octets = _get_ipv4_pool_network().network_address.exploded.split(".")
    v4_sub_idx = (int(vlan_id) - 1) % 16
    octet2 = (v4_sub_idx * 16) & 0xf0
    return ipaddress.IPv4Network(f"{pool_octets[0]}.{pool_octets[1]}.{octet2}.0/20")


def extract_vlan_id(clean_ip, dev=None, mac=None):
    """接続インターフェース (dev)、IPv6 アドレス (clean_ip)、Kea リース、または NDP テーブルから VLAN ID を取得する"""
    if dev and "." in dev:
        vlan_str = dev.split(".", 1)[1]
        if vlan_str.isdigit():
            return int(vlan_str)

    clean_ip_str = clean_ip.split("%")[0]

    # 1. 各接続方式のプレフィックス第3ヘクステット (${BASE_SUBNET}:<BASE+VLAN>:...) から逆算
    try:
        cand = _expand_ipv6_prefix(clean_ip_str)
        exploded = ipaddress.IPv6Address(cand).exploded.split(":")
        base_len = len(CFG["BASE_SUBNET"].split(":"))
        if len(exploded) > base_len:
            seg_hextet = exploded[base_len]
            for _, base_key, _, _, _ in _MODE_SPECS:
                base_val = str(CFG.get(base_key, ""))
                if base_val.isdigit() and seg_hextet.startswith(base_val[0]) and seg_hextet.isdigit():
                    vlan = int(seg_hextet) - int(base_val)
                    if vlan > 0:
                        return vlan
    except Exception:
        pass

    # 2. Kea リースファイルから subnet_id -> VLAN を逆引き
    try:
        target_clean = clean_ip_str.lower()
        target_net = None
        try:
            target_net = ipaddress.IPv6Network(target_clean if "/" in target_clean else f"{target_clean}/56", strict=False)
        except Exception:
            pass
        target_mac = _normalize_mac(mac) if mac and mac != "00:00:00:00:00:00" else None

        sorted_vlans = sorted({
            int(v)
            for _, _, vlans_key, _, _ in _MODE_SPECS
            for v in CFG.get(vlans_key, [])
        })

        for row in _iter_active_kea_leases():
            matched = False
            if target_net and row.get("address"):
                try:
                    l_net = ipaddress.IPv6Network(f"{row['address']}/56", strict=False)
                    matched = (l_net.network_address == target_net.network_address)
                except Exception:
                    pass
            if not matched and target_mac and row.get("hwaddr_norm") == target_mac:
                matched = True
            if matched and row.get("subnet_id", "").isdigit():
                sid = int(row["subnet_id"])
                if 1 <= sid <= len(sorted_vlans):
                    return sorted_vlans[sid - 1]
    except Exception:
        pass

    # 3. NDP テーブル (ip -6 neighbor) からインターフェースを検索
    try:
        target_mac = _normalize_mac(mac) if mac and mac != "00:00:00:00:00:00" else None
        for entry_ip, idev, entry_mac in _iter_ndp_entries():
            if "." not in idev:
                continue
            vlan_cand = idev.split(".")[-1]
            if not vlan_cand.isdigit():
                continue
            nip = entry_ip.split("%")[0].lower()
            if nip == clean_ip_str.lower():
                return int(vlan_cand)
            if target_mac and entry_mac == target_mac:
                return int(vlan_cand)
    except Exception:
        pass

    return None


def get_ddns_hostname_for_ip(clean_ip, target_v4=None, dev=None):
    """接続元 IP / プレフィックスから MAC および VLAN を復元し、FQDN を決定する"""
    clean_ip_str = clean_ip.split("%")[0]
    mac = extract_mac_from_eui64(clean_ip_str) or get_mac_from_pd_prefix(clean_ip_str)
    vlan_id = extract_vlan_id(clean_ip_str, dev=dev, mac=mac)
    return get_ddns_hostname(mac_str=mac, target_v4=target_v4, vlan=vlan_id)


def classify_segment(prefix_str, cfg, dev=None):
    """
    受信したIPv6プレフィックス(アドレス)またはデバイス名から接続方式 (①〜⑥) を判定する:
      slaac_dyn / pd_dyn / slaac_fix / pd_fix / hgw_dyn / hgw_fix
    """
    clean = prefix_str.split("%")[0]

    if (clean.lower().startswith("fe80") or clean == "::") and dev:
        parts = dev.split(".")
        if len(parts) == 2 and parts[1].isdigit():
            vlan = int(parts[1])
            for seg, _, vlans_key, _, _ in _MODE_SPECS:
                if vlan in cfg.get(vlans_key, []):
                    return seg
        return None

    try:
        exploded = ipaddress.IPv6Address(clean).exploded.split(":")
    except ValueError:
        return None

    base_len = len(cfg["BASE_SUBNET"].split(":"))
    if len(exploded) <= base_len:
        return None
    seg_hextet = exploded[base_len]

    # 1. MAPE_*_PREFIX との完全一致チェック
    for seg, _, _, prefix_key, _ in _MODE_SPECS:
        if prefix_key and cfg.get(prefix_key):
            pfx_hextet = ipaddress.IPv6Address(f"{cfg[prefix_key].rstrip(':')}::").exploded.split(":")[base_len]
            if seg_hextet == pfx_hextet:
                return seg

    # 2. 各方式のベース値先頭桁 (1xxx..6xxx) によるチェック
    for seg, base_key, _, _, _ in _MODE_SPECS:
        if cfg.get(base_key):
            lead = ipaddress.IPv6Address(f"{cfg['BASE_SUBNET']}:{cfg[base_key]}::").exploded.split(":")[base_len][0]
            if seg_hextet[0] == lead:
                return seg

    return None


def convert_to_data_ipv6(base_prefix_str, target_v4_str, target_psid=0, is_slaac=False):
    """
    RFC 7597 Section 6.2 に準拠した CE IPv6 アドレスの自動合成
    Interface ID 構造: 00 + IPv4(32bit) + PSID(16bit) + 0000(16bit)
    """
    try:
        clean_prefix = base_prefix_str.split("%")[0]
        if is_slaac:
            prefix_part = ipaddress.IPv6Address(clean_prefix).exploded.split(":")[:4]
        else:
            if not clean_prefix.endswith("::") and ":" in clean_prefix and len(clean_prefix.split(":")) <= 4:
                clean_prefix += "::"
            net6 = ipaddress.IPv6Network(f"{clean_prefix}/56", strict=False)
            prefix_part = net6.network_address.exploded.split(":")[:4]

        v4_octets = [int(x) for x in target_v4_str.split(".")]
        psid_val = int(target_psid) if target_psid else 0
        psid_high = (psid_val >> 8) & 0xff
        psid_low = psid_val & 0xff

        block4 = f"00{v4_octets[0]:02x}"
        block5 = f"{v4_octets[1]:02x}{v4_octets[2]:02x}"
        block6 = f"{v4_octets[3]:02x}{psid_high:02x}"
        block7 = f"{psid_low:02x}00"

        data_ipv6 = f"{':'.join(prefix_part)}:{block4}:{block5}:{block6}:{block7}"
        return ipaddress.IPv6Address(data_ipv6).compressed
    except Exception as e:
        raise ValueError(f"Failed to calculate data IPv6: {e}")


def _extract_mac_and_segment(clean_ip, dev):
    """
    入力 IPv6 アドレス/プレフィックスから MAC アドレス（可能な場合）を復元し、
    接続方式 (segment) とグローバルプレフィックス (clean_ip) を確定する。
    """
    mac = extract_mac_from_eui64(clean_ip) or get_mac_from_ndp(clean_ip, dev) or "00:00:00:00:00:00"

    if clean_ip.lower().startswith("fe80") or clean_ip == "::":
        segment = classify_segment(clean_ip, CFG, dev)
        if segment is None:
            raise ValueError(f"Cannot classify segment for link-local prefix: {clean_ip} (dev: {dev})")

        _, base_key, _, _, is_dyn = _MODE_BY_NAME[segment]
        pd_prefix = get_pd_prefix_from_lease(mac) if (segment not in ("slaac_dyn", "slaac_fix") and mac != "00:00:00:00:00:00") else None
        if pd_prefix:
            clean_ip = pd_prefix
        elif dev and "." in dev:
            vlan = int(dev.split(".")[1])
            prefix_hextet = int(CFG[base_key]) + vlan
            if is_dyn:
                psid = calc_psid_from_vlan(vlan)
                clean_ip = f"{CFG['BASE_SUBNET']}:{prefix_hextet}:{psid:02x}00::"
            else:
                clean_ip = f"{CFG['BASE_SUBNET']}:{prefix_hextet}::"
        else:
            raise ValueError(f"Device name or DHCPv6-PD lease required for link-local setup ({segment})")
    else:
        segment = classify_segment(clean_ip, CFG, dev)
        if segment is None:
            raise ValueError(f"Cannot classify segment for prefix: {clean_ip}")

    return mac, clean_ip, segment


def _is_slaac_mode(clean_ip, segment):
    """対象セグメントおよびプレフィックスが SLAAC (RA /64) 方式か判定する"""
    if segment in ("slaac_dyn", "slaac_fix"):
        return True
    if segment in ("hgw_dyn", "hgw_fix"):
        try:
            if "/" in clean_ip:
                return int(clean_ip.split("/")[1]) >= 64
            cand = _expand_ipv6_prefix(clean_ip)
            exploded = ipaddress.IPv6Address(cand).exploded.split(":")
            base_len = len(CFG["BASE_SUBNET"].split(":"))
            fourth_hextet = exploded[base_len + 1] if len(exploded) > base_len + 1 else "0000"
            return (int(fourth_hextet, 16) & 0x00ff) < 0x0010
        except Exception:
            return True
    return False


def _compute_target_v4(mac, clean_ip, segment, dev=None):
    """
    接続方式に応じて割り当て IPv4 アドレスを決定する。
    - 固定セグメント(slaac_fix, pd_fix, hgw_fix): VLAN ID に紐づく静的マップを参照（未登録は PermissionError）。
    - 動的セグメント(slaac_dyn, pd_dyn, hgw_dyn): BMR Rule IPv4 /20 + EA-bits 上位12bit から算出。
    """
    is_slaac = _is_slaac_mode(clean_ip, segment)
    vlan_id = extract_vlan_id(clean_ip, dev=dev, mac=mac)

    if segment in ("slaac_fix", "pd_fix", "hgw_fix"):
        if vlan_id is not None:
            static_iface = load_static_map(STATIC_IP_CONF_PATH, vlan_id)
            if static_iface:
                net = static_iface.network
                return net.network_address, net.prefixlen, is_slaac, net.network_address
        raise PermissionError(f"Unregistered VLAN ({vlan_id}) cannot connect on fixed segment ({segment})")

    vlan_id = vlan_id or 1

    # BMR Rule IPv4 /20 (gen_kea_configs / validate_option94 と同一)
    rule_v4_net = calc_bmr_rule_v4_net(vlan_id)

    # CE IPv6 から EA-bits (18bit: ビット 38〜55) を抽出
    cand = _expand_ipv6_prefix(clean_ip)
    v6_net = ipaddress.IPv6Network(f"{cand}/64" if is_slaac else f"{cand}/56", strict=False)
    ea_bits = (int(v6_net.network_address) >> 72) & 0x3ffff
    v4_suffix = (ea_bits >> 6) & 0xfff

    target_v4 = ipaddress.IPv4Address(int(rule_v4_net.network_address) | v4_suffix)
    return target_v4, 32, is_slaac


def _compute_psid(mac, clean_ip, segment, dev=None):
    """動的接続は EA-bits 下位6bit または VLAN ID から PSID (1..63) を算出し、固定接続は 0 を返す"""
    if segment in ("slaac_dyn", "pd_dyn", "hgw_dyn"):
        cand = _expand_ipv6_prefix(clean_ip)
        try:
            v6_net = ipaddress.IPv6Network(f"{cand}/64" if "slaac" in segment else f"{cand}/56", strict=False)
            derived_psid = (int(v6_net.network_address) >> 72) & 0x3f
            if 1 <= derived_psid <= 63:
                return derived_psid
        except Exception:
            pass
        vlan = extract_vlan_id(clean_ip, dev=dev, mac=mac)
        if vlan and int(vlan) > 0:
            return calc_psid_from_vlan(vlan)
        return 1
    return 0


class MapEParams(tuple):
    """4要素タプル (v4, ce_v6, seg, psid) 互換で v4_prefixlen, mac 属性を保持する戻り値クラス"""

    def __new__(cls, v4, ce_v6, seg, psid, v4_len=32, mac=None):
        return super().__new__(cls, (v4, ce_v6, seg, psid))

    def __init__(self, v4, ce_v6, seg, psid, v4_len=32, mac=None):
        self.v4_prefixlen = v4_len
        self.mac = mac


def calc_map_e_params(prefix_str, dev=None):
    """
    ①〜⑥ いずれの接続方式かを判定し、対応するIPv4アドレス・CEデータ通信IPv6アドレス・PSIDを算出する。
    戻り値: MapEParams(target_ipv4_str, ce_ipv6_str, segment_str, target_psid_int)
    """
    clean_ip = prefix_str.split("%")[0]
    mac, clean_ip, segment = _extract_mac_and_segment(clean_ip, dev)
    if (not mac or mac == "00:00:00:00:00:00") and segment in ("pd_dyn", "pd_fix", "hgw_dyn", "hgw_fix"):
        mac = get_mac_from_pd_prefix(clean_ip) or mac

    res_v4 = _compute_target_v4(mac, clean_ip, segment, dev=dev)
    target_v4, v4_prefixlen, is_slaac = res_v4[0], res_v4[1], res_v4[2]
    ce_host_ip = res_v4[3] if len(res_v4) > 3 else target_v4

    target_psid = _compute_psid(mac, clean_ip, segment, dev=dev)
    ce_ipv6 = convert_to_data_ipv6(clean_ip, str(ce_host_ip), target_psid=target_psid, is_slaac=is_slaac)

    vlan_id = extract_vlan_id(clean_ip, dev=dev, mac=mac)
    update_ddns(mac_str=mac, target_v4=str(target_v4), ce_ipv6=ce_ipv6, vlan=vlan_id)

    return MapEParams(str(target_v4), ce_ipv6, segment, target_psid, v4_prefixlen, mac=mac)
