# web-dashboard/config_generators.py
"""
設定ファイル文字列生成ヘルパー群。
ステージング設定辞書から map-e.conf / pppoe.conf / map-e-static-ip.conf / ddns.conf を生成する。
"""

import ipaddress
import re
from typing import Any, Dict, List

from config_validators import is_valid_ddns_hostname


def generate_map_e_conf_content(staging_data: Dict[str, Any], original_content: str = "") -> str:
    """staging_data に基づき map-e.conf の内容を構築する"""
    pppoe_vlans_str = staging_data.get("low_layer", {}).get("PPPOE_VLANS", "").strip()

    flat_vars: Dict[str, Any] = {}
    for section in ["low_layer", "ipoe_common", "slaac", "dhcp_pd", "hgw"]:
        for k, v in staging_data.get(section, {}).items():
            if k != "static_ips" and not isinstance(v, (list, dict)):
                flat_vars[k] = v

    server_instances = staging_data.get("pppoe", {}).get("server_instances")
    all_srv_names: List[str] = []
    vrf_enabled_vars: Dict[str, str] = {}

    if isinstance(server_instances, list):
        for inst in server_instances:
            s_name = re.sub(r"\s+", "_", (inst.get("name") or "").strip())
            if not s_name:
                continue
            if s_name not in all_srv_names:
                all_srv_names.append(s_name)
            safe_var_name = re.sub(r"[^A-Za-z0-9_]", "_", s_name)
            vrf_enabled_vars[safe_var_name] = "1" if inst.get("vrf_enabled") else "0"

    def g(key: str, default: str = "") -> str:
        return str(flat_vars.get(key, default))

    pppoe_services = " ".join(all_srv_names) if all_srv_names else g("PPPOE_SERVICES")

    out = [
        "# =============================================================================\n",
        "# Management Network Configuration (管理用ネットワーク)\n",
        "# =============================================================================\n",
        f'MGT_IF="{g("MGT_IF", "ens18")}"\n',
        f'MGT_IP="{g("MGT_IP")}"\n',
        f'MGT_GW="{g("MGT_GW")}"\n\n',
        f'SYSTEM_DNS="{g("SYSTEM_DNS")}"\n',
        f'SYSTEM_NTP="{g("SYSTEM_NTP")}"\n',
        f'DOMAIN="{g("DOMAIN")}"\n\n',
        "# IPv6 アドレスの省略記法 :: は変数の後ろには置かない\n",
        "# PREFIX では省略記法を使わず :0: とする\n",
        "# =============================================================================\n",
        "# Access Network & MAP-E Configuration (アクセス網側インターフェース・VLAN設定)\n",
        "# =============================================================================\n",
        f'ACCESS_IF="{g("ACCESS_IF", "ens19")}"\n',
        "# それぞれの方式で接続するVLAN番号（接続宣言VLAN）\n",
        "# ①SLAAC動的 / ②PD動的 / ③SLAAC固定 / ④PD固定 / ⑤HGW動的 / ⑥HGW固定 / PPPoE\n",
        f'SLAAC_DYN_VLANS="{g("SLAAC_DYN_VLANS")}"\n',
        f'PD_DYN_VLANS="{g("PD_DYN_VLANS")}"\n',
        f'SLAAC_FIX_VLANS="{g("SLAAC_FIX_VLANS")}"\n',
        f'PD_FIX_VLANS="{g("PD_FIX_VLANS")}"\n',
        f'HGW_DYN_VLANS="{g("HGW_DYN_VLANS")}"\n',
        f'HGW_FIX_VLANS="{g("HGW_FIX_VLANS")}"\n',
        f'PPPOE_VLANS="{pppoe_vlans_str}"\n',
        "# PPPoE Untag (タグなし物理IF直接待受: 1: 有効, 0: 無効 / タグ付きVLANと併用可)\n",
        f'PPPOE_UNTAG="{g("PPPOE_UNTAG", "0")}"\n\n',
        "# PPPoE Server Local IP Base\n",
        f'PPPOE_SERVER_BASE_IP="{g("PPPOE_SERVER_BASE_IP", "203.0.113.0")}"\n\n',
        "# Web Dashboard Port\n",
        f'WEB_DASHBOARD_PORT="{g("WEB_DASHBOARD_PORT", "1600")}"\n\n',
        "# 外部接続 NAT (1: 有効, 0: 無効)\n",
        f'NAT4_ENABLED="{g("NAT4_ENABLED", "0")}"\n',
        "# 外部接続 IPv6 NAT / NAT66 (1: 有効 [MGT_IF で RA 自動取得], 0: 無効)\n",
        f'NAT6_ENABLED="{g("NAT6_ENABLED", "0")}"\n\n',
        f'BR_IF="{g("BR_IF", "dummy0")}"\n',
        f'PROV_IF="{g("PROV_IF", "dummy1")}"\n\n',
        "# 基幹IPv6プレフィックス (末尾にコロンは含めない)\n",
        f'BASE_SUBNET="{g("BASE_SUBNET", "2400:4150")}"\n\n',
        "# =============================================================================\n",
        "# 6. MAP-E (OCN Virtual Connect) Parameters\n",
        "# =============================================================================\n",
        f'BR_PREFIX="{g("BR_PREFIX", "${BASE_SUBNET}:3620")}"\n',
        f'BR_IPV4_ADDR="{g("BR_IPV4_ADDR", "100.127.255.255")}"\n',
        "# BR_IPV6 : 自動生成\n",
        f'BR_GW_SUFFIX="{g("BR_GW_SUFFIX", "::ff0a")}"\n\n',
        "# 動的 IPv4 クライアント(CE)へ払い出すIPv4プールセグメント\n",
        f'MAPE_DYN_IPV4_POOL="{g("MAPE_DYN_IPV4_POOL", "10.218.0.0/16")}"\n\n',
        "# プロビジョニング用ネットワーク (DNS, NTP, provisioning server)\n",
        f'MAPE_PROV_PREFIX="{g("MAPE_PROV_PREFIX", "${BASE_SUBNET}:99")}"\n',
        f'MAPE_DNS_IP="{g("MAPE_DNS_IP", "${MAPE_PROV_PREFIX}::53")}"\n',
        f'MAPE_NTP_IP="{g("MAPE_NTP_IP", "${MAPE_PROV_PREFIX}::123")}"\n',
        f'MAPE_PROV_IP="{g("MAPE_PROV_IP", "${MAPE_PROV_PREFIX}::ff")}"\n',
        f'MAPE_DOMAIN_SEARCH="{g("MAPE_DOMAIN_SEARCH", "map.ocn.ad.jp")}"\n\n',
        "# OCN 商用 IPv6 DNS 模擬アドレス (dummy1 に /128 付与し既存 BIND9 で応答; 空欄で無効化)\n",
        f'OCN_IPV6_DNS_IPS="{g("OCN_IPV6_DNS_IPS", "2001:380:0:104::8 2001:380:0:4::8")}"\n\n',
        "# --- 1. ひかり電話無し動的 IPv4 SLAAC WAN ---\n",
        f'SLAAC_DYN_PREFIX_BASE="{g("SLAAC_DYN_PREFIX_BASE", "1000")}"\n\n',
        "# --- 2. ひかり電話あり動的 IPv4 DHCPv6-PD ---\n",
        f'PD_DYN_PREFIX_BASE="{g("PD_DYN_PREFIX_BASE", "2000")}"\n\n',
        "# --- 3. ひかり電話なし固定IP SLAAC ---\n",
        f'SLAAC_FIX_PREFIX_BASE="{g("SLAAC_FIX_PREFIX_BASE", "3000")}"\n\n',
        "# --- 4. ひかり電話あり・固定 IPv4 (DHCPv6-PD固定) ---\n",
        f'PD_FIX_PREFIX_BASE="{g("PD_FIX_PREFIX_BASE", "4000")}"\n\n',
        "# --- 5. HGW配下模擬 動的 (RA /64 + DHCPv6-PD /60 併用) ---\n",
        f'HGW_DYN_PREFIX_BASE="{g("HGW_DYN_PREFIX_BASE", "5000")}"\n',
        f'HGW_PD_DELEGATED_LEN="{g("HGW_PD_DELEGATED_LEN", "60")}"\n\n',
        "# --- 6. HGW配下模擬 固定IPv4 (RA /64 + DHCPv6-PD /60 + 固定IPv4) ---\n",
        f'HGW_FIX_PREFIX_BASE="{g("HGW_FIX_PREFIX_BASE", "6000")}"\n\n',
        "# =============================================================================\n",
        "# PPPoE Multi-Service Configuration\n",
        "# =============================================================================\n",
        f'PPPOE_SERVICES="{pppoe_services}"\n\n',
        "# PPPoE Dynamic IP Pool (固定IPを指定しないユーザーへ払い出す範囲)\n",
        "# CIDR形式 (例: 10.9.0.0/24)  空欄時はプール払い出しなし (固定IP必須)\n",
        f'PPPOE_IP_POOL="{g("PPPOE_IP_POOL")}"\n\n',
    ]

    if vrf_enabled_vars:
        out.append("# --- Services VRF Settings ---\n")
        for srv_key, val in vrf_enabled_vars.items():
            out.append(f'PPPOE_VRF_ENABLED_{srv_key}="{val}"\n')
        out.append("\n")

    return "".join(out)


def generate_pppoe_conf_content(users: List[Dict[str, Any]]) -> str:
    """pppoe.conf の内容を生成する"""
    lines = [
        "# PPPoE User Configuration\n",
        "# Format: Username Password Client_IP_or_Subnet Service_Name Note\n",
    ]
    for idx, u in enumerate(users):
        uname = u.get("username", "").strip()
        pwd = u.get("password", "").strip()
        ip = u.get("ip", "").strip()
        note = u.get("note", "").strip()
        ddns = u.get("ddns_v4", "").strip()
        row_num = idx + 1

        if not uname and not pwd and not ip and not note and not ddns:
            continue

        if not uname or not pwd:
            missing = []
            if not uname:
                missing.append("ユーザー名")
            if not pwd:
                missing.append("パスワード")
            target = f"ユーザー「{uname}」" if uname else f"{row_num}行目"
            raise ValueError(f"PPPoE: {target} の必須項目（{', '.join(missing)}）が未入力です。")

        srv = re.sub(r"\s+", "_", u.get("service_name", u.get("ac_name", "*")).strip() or "*")
        ip_out = ip if (ip and ip != "*") else "*"
        lines.append(f"{uname:<30} {pwd:<14} {ip_out:<20} {srv:<12} {note}\n")
    return "".join(lines)


def generate_static_ip_content(static_ips: List[Dict[str, str]]) -> str:
    """map-e-static-ip.conf の内容を生成する"""
    lines = ["# VLAN番号, 固定IPv4プレフィックス, 備考\n"]
    seen = set()
    for idx, entry in enumerate(static_ips):
        vlan_key = entry.get("vlan", "").strip()
        ip = entry.get("ip", "").strip()
        ddns_v6 = entry.get("ddns_v6", "").strip()
        ddns_v4 = entry.get("ddns_v4", "").strip()
        note = entry.get("note", "").strip()
        row_num = idx + 1

        if not vlan_key and not ip and not ddns_v6 and not ddns_v4 and not note:
            continue
        if not vlan_key:
            raise ValueError(f"固定IP設定: {row_num}行目のVLAN番号が未入力です。")
        if not vlan_key.isdigit() or not (1 <= int(vlan_key) <= 4094):
            raise ValueError(f"固定IP設定: {row_num}行目のVLAN番号「{vlan_key}」が不正です（1〜4094の半角数字で指定してください）。")
        vlan_num = int(vlan_key)
        if vlan_num in seen:
            raise ValueError(f"固定IP設定: VLAN番号「{vlan_num}」が重複しています。")
        seen.add(vlan_num)

        ip_val = ip if (ip and ip != "-") else "-"
        if ip_val != "-":
            try:
                net = ipaddress.IPv4Network(ip_val, strict=False)
                ip_val = f"{net.network_address}/{net.prefixlen}"
            except Exception:
                pass

        lines.append(f"{vlan_num}, {ip_val}, {note}\n" if note else f"{vlan_num}, {ip_val}\n")
    return "".join(lines)


def generate_ddns_conf_content(staging_data: Dict[str, Any], ddns_conf_path: str = "") -> str:
    """staging_data (IPoE の static_ips、PPPoE の users) から ddns.conf の内容を構築する"""
    lines = [
        "# =============================================================================\n",
        "# DDNS (Dynamic DNS) Hostname Mapping Configuration (DDNS設定ファイル)\n",
        "# =============================================================================\n",
        "# フォーマット:\n",
        "# 識別キー (VLAN番号 または PPPoEユーザー名), IPv6用FQDN, IPv4用FQDN\n",
        "#\n",
        "# ・1列目: VLAN番号 (半角数字) または PPPoEユーザー名\n",
        "# ・2列目: IPv6用FQDN (AAAA レコード + TXT レコードが登録されます。PPPoE等は -)\n",
        "# ・3列目: IPv4用FQDN (A レコード + TXT レコードが登録されます)\n",
        "# ※ 未登録のクライアントは標準形式 (ce-<IPv4アドレス>.map.ocn.ad.jp) が自動適用されます。\n",
        "#\n",
        "# --- IPoE (MAP-E) クライアント (VLAN ID 指定) ---\n",
    ]

    static_ips = staging_data.get("ipoe_common", {}).get("static_ips") or []

    seen_vlans = set()
    vlan_entries = []
    for entry in static_ips:
        raw_key = entry.get("vlan", "").strip()
        if not raw_key or not raw_key.isdigit():
            continue
        raw_v6 = entry.get("ddns_v6", "").strip()
        raw_v4 = entry.get("ddns_v4", "").strip()
        v6_fqdn = raw_v6 if is_valid_ddns_hostname(raw_v6) else "-"
        v4_fqdn = raw_v4 if is_valid_ddns_hostname(raw_v4) else "-"
        if v6_fqdn == "-" and v4_fqdn == "-":
            continue
        vlan_id = str(int(raw_key))
        if vlan_id not in seen_vlans:
            seen_vlans.add(vlan_id)
            vlan_entries.append((vlan_id, v6_fqdn, v4_fqdn))

    if vlan_entries:
        for vl, v6, v4 in vlan_entries:
            lines.append(f"{vl}, {v6}, {v4}\n")
    else:
        lines.append("# (登録なし)\n")

    lines.append("\n# --- PPPoE クライアント (ユーザー名指定) ---\n")
    pppoe_users = staging_data.get("pppoe", {}).get("users") or []

    seen_users = set()
    pppoe_count = 0
    if isinstance(pppoe_users, list):
        for u in pppoe_users:
            uname = u.get("username", "").strip()
            if not uname or uname.lower() in seen_users:
                continue
            seen_users.add(uname.lower())
            raw_v4 = u.get("ddns_v4", "").strip()
            if is_valid_ddns_hostname(raw_v4):
                lines.append(f"{uname}, -, {raw_v4}\n")
                pppoe_count += 1
    if pppoe_count == 0:
        lines.append("# (登録なし)\n")

    return "".join(lines)
