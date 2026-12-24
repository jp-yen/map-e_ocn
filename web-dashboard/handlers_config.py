# web-dashboard/handlers_config.py
"""
設定エディタ・MAP-E 変数・コンテナ操作 API (/api/config/*, /api/mape-conf-vars, /api/containers/restart) Mixin。
"""

from config_app import APP_CONFIG, calc_br_ipv6
from config_manager import ConfigManager
from config_parsers import parse_static_ips, resolve_config_path


class ConfigApiMixin:
    """設定エディタ・MAP-E 設定変数取得・コンテナ再起動 API ハンドラ群"""

    def handle_get_config(self, query):
        self.send_json(ConfigManager.get_config_bundle())

    def handle_get_config_template(self, query):
        """テンプレートから初期設定を返す (管理LAN設定は現在値を維持)"""
        tmpl = ConfigManager.get_template_config()
        self.send_json({"template": tmpl})

    def handle_get_mape_conf_vars(self, query):
        """map-e.conf から MAP-E 計算に必要な変数をJSONで返す"""
        live = ConfigManager.get_live_config()
        sections = [
            live.get(sec, {})
            for sec in ("low_layer", "ipoe_common", "slaac", "dhcp_pd", "hgw")
        ]

        def _g(key, default=""):
            for d in sections:
                if key in d and str(d[key]).strip():
                    return str(d[key]).strip()
            return default

        base_subnet = _g("BASE_SUBNET", "2400:4150")
        br_prefix_raw = _g("BR_PREFIX", f"{base_subnet}:3620")
        br_prefix = br_prefix_raw.replace("${BASE_SUBNET}", base_subnet)
        br_ipv4_addr = _g("BR_IPV4_ADDR", "100.127.255.255")
        slaac_dyn_vlans = _g("SLAAC_DYN_VLANS", "")
        pd_dyn_vlans = _g("PD_DYN_VLANS", "")
        hgw_dyn_vlans = _g("HGW_DYN_VLANS", "")

        br_ipv6 = calc_br_ipv6(br_prefix, br_ipv4_addr)

        dyn_vlans = set(slaac_dyn_vlans.split() + pd_dyn_vlans.split() + hgw_dyn_vlans.split())
        static_entries = []
        static_path = resolve_config_path(
            "map-e-static-ip.conf",
            fallback_paths=("/etc/map-e-static-ip.conf",),
            env_var="STATIC_IP_CONF",
        )
        if static_path:
            try:
                for entry in parse_static_ips(static_path):
                    vlan_key = entry["vlan"]
                    ipv4_val = "" if vlan_key in dyn_vlans else entry["ip"]
                    static_entries.append({
                        "key": vlan_key,
                        "ipv4": ipv4_val,
                        "note": entry["note"],
                    })
            except Exception:
                pass

        self.send_json({
            "BASE_SUBNET": base_subnet,
            "BR_PREFIX": br_prefix,
            "BR_IPV4_ADDR": br_ipv4_addr,
            "MAPE_DYN_IPV4_POOL": _g("MAPE_DYN_IPV4_POOL", APP_CONFIG.get("MAPE_DYN_IPV4_POOL", "100.99.0.0/16")),
            "BR_IPV6": br_ipv6,
            "SLAAC_DYN_PREFIX_BASE": _g("SLAAC_DYN_PREFIX_BASE", "1000"),
            "SLAAC_FIX_PREFIX_BASE": _g("SLAAC_FIX_PREFIX_BASE", "3000"),
            "PD_DYN_PREFIX_BASE": _g("PD_DYN_PREFIX_BASE", "2000"),
            "PD_FIX_PREFIX_BASE": _g("PD_FIX_PREFIX_BASE", "4000"),
            "HGW_DYN_PREFIX_BASE": _g("HGW_DYN_PREFIX_BASE", "5000"),
            "HGW_FIX_PREFIX_BASE": _g("HGW_FIX_PREFIX_BASE", "6000"),
            "SLAAC_DYN_VLANS": slaac_dyn_vlans,
            "PD_DYN_VLANS": pd_dyn_vlans,
            "SLAAC_FIX_VLANS": _g("SLAAC_FIX_VLANS", ""),
            "PD_FIX_VLANS": _g("PD_FIX_VLANS", ""),
            "HGW_DYN_VLANS": hgw_dyn_vlans,
            "HGW_FIX_VLANS": _g("HGW_FIX_VLANS", ""),
            "static_entries": static_entries,
        })

    def handle_post_config_stage(self, body):
        success = ConfigManager.save_staging(body)
        errors = ConfigManager.validate_staging_config(body)
        self.send_json({
            "success": success,
            "has_pending_changes": ConfigManager.has_pending_changes(staging=body),
            "errors": errors,
        })

    def handle_post_config_discard(self, body):
        success = ConfigManager.discard_staging()
        live = ConfigManager.get_live_config()
        self.send_json({
            "success": success,
            "has_pending_changes": False,
            "config": live,
        })

    def handle_post_config_apply(self, body):
        if body and isinstance(body, dict) and any(k in body for k in ["low_layer", "pppoe", "ipoe_common", "slaac", "dhcp_pd"]):
            ConfigManager.save_staging(body)
        result = ConfigManager.apply_staging()
        self.send_json(result)

    def handle_post_containers_restart(self, body):
        self.send_json(ConfigManager.restart_containers())
