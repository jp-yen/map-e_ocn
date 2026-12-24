# web-dashboard/config_app.py
"""
AppConfig クラスと BR IPv6 算出ヘルパー。
map-e.conf を読み込み、動的な環境パラメータを提供する。
"""

import ipaddress
import os
import sys
from typing import Any, Dict, List, Optional

from constants import WORKSPACE_DIR
from config_parsers import resolve_config_path


def calc_br_ipv6(br_prefix: str, br_ipv4_addr: str) -> str:
    """MapeCommon.pm 準拠で BR_PREFIX (96bit) と BR_IPV4_ADDR から BR_IPV6 を合成する"""
    clean_pfx = (br_prefix or "").strip().rstrip(":")
    clean_v4 = (br_ipv4_addr or "").strip()
    if not clean_pfx or not clean_v4:
        return ""
    try:
        packed = ipaddress.IPv4Address(clean_v4).packed.hex()
        return f"{clean_pfx}::{packed[:4]}:{packed[4:]}"
    except ValueError:
        return ""


class AppConfig:
    """map-e.conf を読み込み、動的な環境パラメータを提供する管理クラス"""

    def __init__(self):
        self._raw_conf: Dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        """map-e.conf を探索して再読み込みを行う"""
        path = resolve_config_path(
            "map-e.conf",
            fallback_paths=("/app/workspace/map-e.conf", "/app/map-e.conf", "./map-e.conf", "../map-e.conf"),
        )
        self._raw_conf = self._parse_shell_conf(path) if path else {}

    @staticmethod
    def _parse_shell_conf(filepath: str) -> Dict[str, str]:
        """Shell スタイルの KEY=VALUE 設定ファイルを解析し、${VAR} 変数展開を行う"""
        conf: Dict[str, str] = {}
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    for vk, vv in list(conf.items()):
                        v = v.replace(f"${{{vk}}}", vv)
                    conf[k] = v
        except Exception as e:
            print(f"[Config] Error reading {filepath}: {e}", file=sys.stderr)
        return conf

    def get(self, key: str, default: str = "") -> str:
        return self._raw_conf.get(key, default)

    def get_vlan_list(self, key: str, default_list: Optional[List[int]] = None) -> List[int]:
        """空白区切りの VLAN 文字列を整数のリストとして返す"""
        val = self._raw_conf.get(key, "")
        if not val:
            return default_list or []
        vlans = [int(item) for item in val.split() if item.isdigit()]
        return vlans if vlans else (default_list or [])

    @property
    def br_info(self) -> Dict[str, str]:
        """BR の IPv6 アドレスと IPv4 アドレスを取得または合成して返す"""
        br_ipv4 = self.get("BR_IPV4_ADDR", "")
        br_prefix = self.get("BR_PREFIX", "")
        if not br_prefix:
            base_subnet = self.get("BASE_SUBNET", "")
            if base_subnet:
                br_prefix = f"{base_subnet}:3620"
        return {"br_ipv6": calc_br_ipv6(br_prefix, br_ipv4), "br_ipv4": br_ipv4}

    @property
    def pppoe_untag(self) -> bool:
        """PPPoE Untag（物理 IF 直接待受）が有効かどうかを返す"""
        return self.get("PPPOE_UNTAG", "0") == "1"

    @property
    def pppoe_vlans(self) -> List[str]:
        """アクティブな PPPoE VLAN ID のリストを返す（MAP-E VLAN を合算）"""
        vlan_set = {v.strip() for v in self.get("PPPOE_VLANS", "").split() if v.strip()}
        for k in ["SLAAC_DYN_VLANS", "PD_DYN_VLANS", "SLAAC_FIX_VLANS", "PD_FIX_VLANS", "HGW_DYN_VLANS", "HGW_FIX_VLANS"]:
            for v in self.get(k, "").split():
                if v.strip().isdigit():
                    vlan_set.add(v.strip())
        return sorted(vlan_set, key=lambda x: int(x) if x.isdigit() else x)

    @property
    def ipoe_vlans(self) -> Dict[str, List[str]]:
        """IPoE の各接続方式に割り当てられた VLAN 一覧を返す"""
        return {
            "slaac_dyn": [v.strip() for v in self.get("SLAAC_DYN_VLANS", "").split() if v.strip()],
            "pd_dyn":    [v.strip() for v in self.get("PD_DYN_VLANS", "").split() if v.strip()],
            "slaac_fix": [v.strip() for v in self.get("SLAAC_FIX_VLANS", "").split() if v.strip()],
            "pd_fix":    [v.strip() for v in self.get("PD_FIX_VLANS", "").split() if v.strip()],
            "hgw_dyn":   [v.strip() for v in self.get("HGW_DYN_VLANS", "").split() if v.strip()],
            "hgw_fix":   [v.strip() for v in self.get("HGW_FIX_VLANS", "").split() if v.strip()],
        }

    @property
    def pppoe_servers(self) -> List[Dict[str, Any]]:
        """map-e.conf に定義された PPPoE サーバー（サービス単位）のメタデータを返す"""
        servers = []
        for s_name in self.get("PPPOE_SERVICES", "").split():
            s_name = s_name.strip()
            if not s_name:
                continue
            servers.append({
                "ac_name": s_name,
                "service_name": s_name,
                "vrf_enabled": self.get(f"PPPOE_VRF_ENABLED_{s_name}", "0") == "1",
            })
        return servers


APP_CONFIG = AppConfig()
