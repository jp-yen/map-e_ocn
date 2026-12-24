# web-dashboard/config_validators.py
"""
ステージング設定の入力値バリデーションヘルパー群。
"""

import re
from typing import Any, Dict, List

_DDNS_LABEL_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
_PPPOE_IP_RE = re.compile(r"^(\d{1,3}\.){3}\d{1,3}(/([0-9]|[12]\d|3[012]))?$")
_SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")

_MAPE_VLAN_CATEGORIES = [
    ("SLAAC_DYN_VLANS", "SLAAC (動的)"),
    ("PD_DYN_VLANS", "DHCP-PD (動的)"),
    ("SLAAC_FIX_VLANS", "SLAAC (固定)"),
    ("PD_FIX_VLANS", "DHCP-PD (固定)"),
    ("HGW_DYN_VLANS", "HGW配下模擬 (動的)"),
    ("HGW_FIX_VLANS", "HGW配下模擬 (固定)"),
]


def is_valid_ddns_hostname(val: Any) -> bool:
    """DDNS ホスト名が RFC 準拠の FQDN 形式であるか判定する"""
    if not val or not isinstance(val, str):
        return False
    val = val.strip().rstrip(".")
    if len(val) < 3 or len(val) > 253 or any(c in val for c in ("@", "_", " ")):
        return False
    parts = val.split(".")
    if len(parts) < 2:
        return False
    return all(bool(_DDNS_LABEL_RE.match(p)) for p in parts)


def _validate_pppoe_services(server_instances: Any, errors: List[str]) -> None:
    """PPPoE サービス定義 (Service-Name) の長さと文字種・重複を検証する"""
    if not isinstance(server_instances, list):
        return
    seen_svcs = set()
    for idx, s in enumerate(server_instances):
        name = re.sub(r"\s+", "_", s.get("name", "").strip())
        s["name"] = name
        row_num = idx + 1
        if not name:
            errors.append(f"PPPoE サービス定義: {row_num}行目の Service-Name が未入力です。")
        elif len(name) > 11:
            errors.append(
                f"PPPoE サービス定義: Service-Name「{name}」が {len(name)} 文字です。"
                f"最大 11 文字以下にしてください（Linux VRF デバイス名 'vrf-<Service-Name>' の 15 文字制限のため）。"
            )
        elif not _SERVICE_NAME_RE.match(name):
            errors.append(
                f"PPPoE サービス定義: Service-Name「{name}」に使用できない不正な文字が含まれています。"
                f"半角英数字、アンダースコア（_）、ハイフン（-）を使用してください（例: VPN_Group1）。"
            )
        elif name.lower() in seen_svcs:
            errors.append(f"PPPoE サービス定義: Service-Name「{name}」が重複しています。")
        else:
            seen_svcs.add(name.lower())


def _validate_pppoe_users(users: Any, errors: List[str]) -> None:
    """PPPoE ユーザー認証情報の必須項目・IP 形式・重複・Service-Name 長さを検証する"""
    if not isinstance(users, list):
        return
    seen_unames = set()
    prefix = "PPPoE 認証情報"
    for idx, u in enumerate(users):
        uname = u.get("username", "").strip()
        pwd = u.get("password", "").strip()
        ip = u.get("ip", "").strip()
        norm_srv = re.sub(r"\s+", "_", u.get("service_name", u.get("ac_name", "*")).strip() or "*")
        u["service_name"] = norm_srv
        u["ac_name"] = norm_srv
        note = u.get("note", "").strip()
        ddns = u.get("ddns_v4", "").strip()
        row_num = idx + 1

        if not uname and not pwd and not ip and not note and not ddns:
            continue

        is_pool_user = ip in ("*", "")
        missing = []
        if not uname:
            missing.append("ユーザー名")
        if not pwd:
            missing.append("パスワード")
        if not ip and not is_pool_user:
            missing.append("クライアントIP")

        if missing:
            target = f"ユーザー「{uname}」" if uname else f"{row_num}行目"
            errors.append(f"{prefix}: {target} の必須項目（{', '.join(missing)}）が未入力です。")
            continue

        if uname:
            if uname in seen_unames:
                errors.append(f"{prefix}: ユーザー名「{uname}」が重複しています。")
            seen_unames.add(uname)
            if not is_pool_user and ip:
                ip_ok = False
                subnet_err_added = False
                if _PPPOE_IP_RE.match(ip):
                    parts_ip = ip.split("/")[0].split(".")
                    if all(0 <= int(o) <= 255 for o in parts_ip):
                        if "/" in ip:
                            plen = int(ip.split("/")[1])
                            if 24 <= plen <= 32:
                                ip_ok = True
                            else:
                                errors.append(
                                    f"{prefix}: ユーザー「{uname}」のクライアントIPのサブネットは"
                                    f" /24 〜 /32 の範囲で指定してください（入力値: /{plen}）。"
                                )
                                subnet_err_added = True
                        else:
                            ip_ok = True
                if not ip_ok and not subnet_err_added:
                    errors.append(
                        f"{prefix}: ユーザー「{uname}」のクライアントIPの形式が正しくありません"
                        f"（例: 192.168.1.1 または 192.168.1.0/29）。"
                    )
            if norm_srv and norm_srv != "*" and len(norm_srv) > 11:
                errors.append(
                    f"{prefix}: ユーザー「{uname}」の Service-Name「{norm_srv}」が {len(norm_srv)} 文字です。"
                    f"最大 11 文字以下にしてください（Linux VRF デバイス名制限のため）。"
                )


def _validate_static_ips(static_ips: Any, errors: List[str]) -> None:
    """IPoE クライアント登録 (固定IP・DDNS) の VLAN 範囲・重複・FQDN 形式を検証する"""
    if not isinstance(static_ips, list):
        return
    seen_vlans_static = set()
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
            errors.append(f"IPoE クライアント登録: {row_num}行目のVLAN番号が未入力です。")
        elif not vlan_key.isdigit() or not (1 <= int(vlan_key) <= 4094):
            errors.append(
                f"IPoE クライアント登録: {row_num}行目のVLAN番号「{vlan_key}」が不正です。"
                f"1〜4094 の半角数字で指定してください（MACアドレス指定は廃止されました）。"
            )
        elif int(vlan_key) in seen_vlans_static:
            errors.append(f"IPoE クライアント登録: VLAN番号「{vlan_key}」が重複しています。")
        else:
            seen_vlans_static.add(int(vlan_key))
        if ddns_v6 and ddns_v6 != "-" and not is_valid_ddns_hostname(ddns_v6):
            errors.append(f"IPoE クライアント登録: {row_num}行目の IPv6 DDNS ホスト名「{ddns_v6}」の形式が不正です。")
        if ddns_v4 and ddns_v4 != "-" and not is_valid_ddns_hostname(ddns_v4):
            errors.append(f"IPoE クライアント登録: {row_num}行目の IPv4 DDNS ホスト名「{ddns_v4}」の形式が不正です。")


def _validate_mape_vlans(low_layer: Dict[str, Any], errors: List[str]) -> None:
    """MAP-E 各接続方式間での VLAN ID 重複および最低1IF有効チェックを検証する"""
    seen_vlans: Dict[str, str] = {}
    has_any_vlan = False
    for key, label in _MAPE_VLAN_CATEGORIES:
        vlan_val = low_layer.get(key, "")
        vlans = (
            [str(v).strip() for v in vlan_val if str(v).strip()]
            if isinstance(vlan_val, list)
            else [v.strip() for v in str(vlan_val).split() if v.strip()]
        )
        for v in vlans:
            if v.isdigit():
                has_any_vlan = True
            if v in seen_vlans:
                errors.append(
                    f"MAP-E VLAN重複: VLAN {v} が「{seen_vlans[v]}」と「{label} ({key})」で重複しています。"
                    f"MAP-E の各方式間で同一 VLAN ID を重複指定することはできません（Kea DHCPv6 および radvd が起動失敗します）。"
                )
            else:
                seen_vlans[v] = f"{label} ({key})"

    pppoe_val = low_layer.get("PPPOE_VLANS", "")
    pppoe_vlans = (
        [str(v).strip() for v in pppoe_val if str(v).strip()]
        if isinstance(pppoe_val, list)
        else [v.strip() for v in str(pppoe_val).split() if v.strip()]
    )
    if any(v.isdigit() for v in pppoe_vlans):
        has_any_vlan = True

    untag_val = low_layer.get("PPPOE_UNTAG", "0")
    pppoe_untag = untag_val in ("1", 1, True)
    if not has_any_vlan and not pppoe_untag:
        errors.append(
            "接続インターフェース未設定: MAP-E / PPPoE の収容 VLAN を 1 つ以上指定するか、"
            "「Untag で PPPoE を待ち受ける (PPPOE_UNTAG)」を有効にしてください。"
        )


def validate_staging_config(staging: Dict[str, Any]) -> List[str]:
    """ステージング設定全体のバリデーションを行い、エラーメッセージのリストを返す"""
    errors: List[str] = []
    if not staging or not isinstance(staging, dict):
        return ["ステージング設定データが存在しません。"]

    pppoe = staging.get("pppoe", {})
    _validate_pppoe_services(pppoe.get("server_instances"), errors)
    _validate_pppoe_users(pppoe.get("users") or [], errors)
    _validate_static_ips(staging.get("ipoe_common", {}).get("static_ips"), errors)
    _validate_mape_vlans(staging.get("low_layer", {}), errors)
    return errors
