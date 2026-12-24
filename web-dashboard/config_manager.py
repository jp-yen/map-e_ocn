# web-dashboard/config_manager.py
"""
ConfigManager クラス。
map-e.conf、pppoe.conf、map-e-static-ip.conf、ddns.conf の読み込み、
ステージング管理、ファイル書き出し、およびホスト・コンテナ反映を統括する。
"""

import copy
import datetime
import glob
import json
import os
import re
import shutil
import traceback
from typing import Any, Dict, List, Optional, Tuple

from constants import WORKSPACE_DIR, PORT, get_host_workspace_dir, is_valid_host_workspace_dir
from config_app import APP_CONFIG
from config_parsers import (
    parse_env_file,
    parse_pppoe_users,
    parse_static_ips,
    parse_ddns_conf,
)
from config_validators import is_valid_ddns_hostname, validate_staging_config
from config_generators import (
    generate_map_e_conf_content,
    generate_pppoe_conf_content,
    generate_static_ip_content,
    generate_ddns_conf_content,
)
from host_syncer import (
    sync_host_vlan_interfaces,
    run_mape_tunnel_sync,
    install_system_configs,
)
from utils import run_cmd


class ConfigManager:
    """
    map-e.conf、pppoe.conf、map-e-static-ip.conf、ddns.conf の読み込み、
    ステージング管理、ファイル書き出し、および設定反映を統括する。
    """
    MAP_E_CONF_PATH = os.path.join(WORKSPACE_DIR, "map-e.conf")
    STATIC_IP_CONF_PATH = os.path.join(WORKSPACE_DIR, "map-e-static-ip.conf")
    DDNS_CONF_PATH = os.path.join(WORKSPACE_DIR, "ddns.conf")
    STAGING_CONF_PATH = os.path.join(WORKSPACE_DIR, ".config_staging.json")

    _MGT_KEYS = {
        "MGT_IF", "MGT_IP", "MGT_GW",
        "SYSTEM_DNS", "SYSTEM_NTP", "DOMAIN", "WEB_DASHBOARD_PORT",
    }

    _parse_env_file = staticmethod(parse_env_file)
    _is_valid_ddns_hostname = staticmethod(is_valid_ddns_hostname)
    validate_staging_config = staticmethod(validate_staging_config)
    _generate_map_e_conf_content = staticmethod(generate_map_e_conf_content)
    _generate_pppoe_conf_content = staticmethod(generate_pppoe_conf_content)
    _generate_static_ip_content = staticmethod(generate_static_ip_content)
    _sync_host_vlan_interfaces = staticmethod(sync_host_vlan_interfaces)

    @classmethod
    def _parse_pppoe_users(cls) -> List[Dict[str, Any]]:
        return parse_pppoe_users(os.path.join(WORKSPACE_DIR, "pppoe.conf"))

    @classmethod
    def _parse_static_ips(cls) -> List[Dict[str, str]]:
        return parse_static_ips(cls.STATIC_IP_CONF_PATH)

    @classmethod
    def _parse_ddns_conf(cls) -> Dict[str, Dict[str, str]]:
        return parse_ddns_conf(cls.DDNS_CONF_PATH)

    @classmethod
    def _generate_ddns_conf_content(cls, staging_data: Dict[str, Any]) -> str:
        return generate_ddns_conf_content(staging_data, cls.DDNS_CONF_PATH)

    @classmethod
    def _build_config_dict(
        cls,
        raw: Dict[str, str],
        common_users: List[Dict[str, Any]],
        all_static: List[Dict[str, str]],
        ddns_map: Dict[str, Dict[str, str]],
        default_srv_fallback: bool = False,
    ) -> Dict[str, Any]:
        """パース済みの辞書・リストから Web UI 用の設定データ構造を組み立てる共通ヘルパー"""
        low_layer = {
            "PPPOE_VLANS": raw.get("PPPOE_VLANS", ""),
            "PPPOE_UNTAG": raw.get("PPPOE_UNTAG", "0"),
            "SLAAC_DYN_VLANS": raw.get("SLAAC_DYN_VLANS", ""),
            "PD_DYN_VLANS": raw.get("PD_DYN_VLANS", ""),
            "SLAAC_FIX_VLANS": raw.get("SLAAC_FIX_VLANS", ""),
            "PD_FIX_VLANS": raw.get("PD_FIX_VLANS", ""),
            "HGW_DYN_VLANS": raw.get("HGW_DYN_VLANS", ""),
            "HGW_FIX_VLANS": raw.get("HGW_FIX_VLANS", ""),
            "ACCESS_IF": raw.get("ACCESS_IF", "eth1"),
            "MGT_IF": raw.get("MGT_IF", "eth0"),
            "MGT_IP": raw.get("MGT_IP", ""),
            "MGT_GW": raw.get("MGT_GW", ""),
            "SYSTEM_DNS": raw.get("SYSTEM_DNS", ""),
            "SYSTEM_NTP": raw.get("SYSTEM_NTP", ""),
            "DOMAIN": raw.get("DOMAIN", ""),
            "PPPOE_SERVER_BASE_IP": raw.get("PPPOE_SERVER_BASE_IP", "203.0.113.0"),
            "PPPOE_IP_POOL": raw.get("PPPOE_IP_POOL", ""),
            "WEB_DASHBOARD_PORT": raw.get("WEB_DASHBOARD_PORT", "1600"),
            "NAT4_ENABLED": raw.get("NAT4_ENABLED", "0"),
            "NAT6_ENABLED": raw.get("NAT6_ENABLED", "0"),
        }

        for u in common_users:
            uname = u.get("username", "").strip().lower()
            u["ddns_v4"] = ddns_map.get(uname, {}).get("v4", "")

        server_instances: List[Dict[str, Any]] = []
        srv_inst_map: Dict[str, Dict[str, Any]] = {}
        for s_name in raw.get("PPPOE_SERVICES", "").split():
            s_name = s_name.strip()
            if not s_name:
                continue
            safe_s = re.sub(r"[^A-Za-z0-9_]", "_", s_name)
            vrf_en = (raw.get(f"PPPOE_VRF_ENABLED_{safe_s}") or raw.get(f"PPPOE_VRF_ENABLED_{s_name}", "0")) == "1"
            inst = {"name": s_name, "vrf_enabled": vrf_en}
            srv_inst_map[s_name] = inst
            server_instances.append(inst)

        for u in common_users:
            stag = (u.get("service_name") or u.get("ac_name") or "").strip()
            if stag and stag != "*" and stag not in srv_inst_map:
                inst = {"name": stag, "vrf_enabled": False}
                srv_inst_map[stag] = inst
                server_instances.append(inst)

        if default_srv_fallback and not server_instances:
            server_instances = [{"name": "OCN", "vrf_enabled": False}]

        matched_ddns_keys = set()
        for s in all_static:
            vlan_raw = s.get("vlan", "").strip()
            vlan_key = str(int(vlan_raw)) if vlan_raw.isdigit() else vlan_raw.lower()
            ddns_info = ddns_map.get(vlan_key) or ddns_map.get(vlan_raw.lower()) or {}
            if vlan_key in ddns_map:
                matched_ddns_keys.add(vlan_key)
            if vlan_raw.lower() in ddns_map:
                matched_ddns_keys.add(vlan_raw.lower())
            s["ddns_v6"] = ddns_info.get("v6", "")
            s["ddns_v4"] = ddns_info.get("v4", "")

        seen_pppoe_users = {u.get("username", "").strip().lower() for u in common_users}
        for k, v in ddns_map.items():
            if k in matched_ddns_keys or k in seen_pppoe_users or not k.isdigit():
                continue
            all_static.append({
                "vlan": k,
                "ip": "",
                "note": f"VLAN {k} DDNS",
                "ddns_v6": v.get("v6", ""),
                "ddns_v4": v.get("v4", ""),
            })

        return {
            "low_layer": low_layer,
            "pppoe": {
                "server_instances": server_instances,
                "users": common_users,
            },
            "ipoe_common": {
                "MAPE_DYN_IPV4_POOL": raw.get("MAPE_DYN_IPV4_POOL", "10.218.0.0/16"),
                "BASE_SUBNET": raw.get("BASE_SUBNET", "2400:4150"),
                "BR_PREFIX": raw.get("BR_PREFIX", "${BASE_SUBNET}:3620"),
                "BR_IPV4_ADDR": raw.get("BR_IPV4_ADDR", "100.127.255.255"),
                "BR_GW_SUFFIX": raw.get("BR_GW_SUFFIX", "::ff0a"),
                "BR_IF": raw.get("BR_IF", "dummy0"),
                "PROV_IF": raw.get("PROV_IF", "dummy1"),
                "MAPE_PROV_PREFIX": raw.get("MAPE_PROV_PREFIX", "${BASE_SUBNET}:99"),
                "MAPE_DNS_IP": raw.get("MAPE_DNS_IP", "${MAPE_PROV_PREFIX}::53"),
                "MAPE_NTP_IP": raw.get("MAPE_NTP_IP", "${MAPE_PROV_PREFIX}::123"),
                "MAPE_PROV_IP": raw.get("MAPE_PROV_IP", "${MAPE_PROV_PREFIX}::ff"),
                "MAPE_DOMAIN_SEARCH": raw.get("MAPE_DOMAIN_SEARCH", "map.ocn.ad.jp"),
                "OCN_IPV6_DNS_IPS": raw.get("OCN_IPV6_DNS_IPS", "2001:380:0:104::8 2001:380:0:4::8"),
                "static_ips": all_static,
            },
            "slaac": {
                "SLAAC_DYN_PREFIX_BASE": raw.get("SLAAC_DYN_PREFIX_BASE", "1000"),
                "SLAAC_FIX_PREFIX_BASE": raw.get("SLAAC_FIX_PREFIX_BASE", "3000"),
            },
            "dhcp_pd": {
                "PD_DYN_PREFIX_BASE": raw.get("PD_DYN_PREFIX_BASE", "2000"),
                "PD_FIX_PREFIX_BASE": raw.get("PD_FIX_PREFIX_BASE", "4000"),
            },
            "hgw": {
                "HGW_DYN_PREFIX_BASE": raw.get("HGW_DYN_PREFIX_BASE", "5000"),
                "HGW_FIX_PREFIX_BASE": raw.get("HGW_FIX_PREFIX_BASE", "6000"),
                "HGW_PD_DELEGATED_LEN": raw.get("HGW_PD_DELEGATED_LEN", "60"),
            },
        }

    @classmethod
    def get_live_config(cls) -> Dict[str, Any]:
        """現在のファイル群から稼働中（Live）設定を読み取って辞書形式で返す"""
        raw = parse_env_file(cls.MAP_E_CONF_PATH)
        return cls._build_config_dict(
            raw=raw,
            common_users=cls._parse_pppoe_users(),
            all_static=cls._parse_static_ips(),
            ddns_map=cls._parse_ddns_conf(),
        )

    @classmethod
    def get_template_config(cls) -> Dict[str, Any]:
        """テンプレートファイル (*.tmpl) から初期設定を読み込み、管理 LAN 設定を保護して返す"""
        map_e_tmpl = os.path.join(WORKSPACE_DIR, "map-e.conf.tmpl")
        static_tmpl = os.path.join(WORKSPACE_DIR, "map-e-static-ip.conf.tmpl")
        pppoe_tmpl = os.path.join(WORKSPACE_DIR, "pppoe.conf.tmpl")

        tmpl_vars = parse_env_file(map_e_tmpl if os.path.exists(map_e_tmpl) else cls.MAP_E_CONF_PATH)
        live_vars = parse_env_file(cls.MAP_E_CONF_PATH)
        for key in cls._MGT_KEYS:
            if key in live_vars:
                tmpl_vars[key] = live_vars[key]

        return cls._build_config_dict(
            raw=tmpl_vars,
            common_users=parse_pppoe_users(pppoe_tmpl),
            all_static=parse_static_ips(static_tmpl),
            ddns_map={},
            default_srv_fallback=True,
        )

    @classmethod
    def get_staging_config(cls, live_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """ステージングファイルがあれば読み込み、なければライブ設定を返す"""
        if os.path.exists(cls.STAGING_CONF_PATH):
            try:
                with open(cls.STAGING_CONF_PATH, "r", encoding="utf-8") as f:
                    stg = json.load(f)
                    if "NAT4_ENABLED" not in stg.get("low_layer", {}):
                        live = live_config if live_config is not None else cls.get_live_config()
                        stg.setdefault("low_layer", {})["NAT4_ENABLED"] = live.get("low_layer", {}).get("NAT4_ENABLED", "0")
                    if "NAT6_ENABLED" not in stg.get("low_layer", {}):
                        live = live_config if live_config is not None else cls.get_live_config()
                        stg.setdefault("low_layer", {})["NAT6_ENABLED"] = live.get("low_layer", {}).get("NAT6_ENABLED", "0")
                    if "PPPOE_UNTAG" not in stg.get("low_layer", {}):
                        live = live_config if live_config is not None else cls.get_live_config()
                        stg.setdefault("low_layer", {})["PPPOE_UNTAG"] = live.get("low_layer", {}).get("PPPOE_UNTAG", "0")
                    if "ACCESS_IF" not in stg.get("low_layer", {}):
                        live = live_config if live_config is not None else cls.get_live_config()
                        stg.setdefault("low_layer", {})["ACCESS_IF"] = live.get("low_layer", {}).get("ACCESS_IF", "eth1")
                    return stg
            except Exception:
                pass
        return copy.deepcopy(live_config) if live_config is not None else cls.get_live_config()

    @classmethod
    def has_pending_changes(
        cls,
        live: Optional[Dict[str, Any]] = None,
        staging: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """未反映の変更（ステージングとライブの差分）が存在するか判定する"""
        if staging is None and not os.path.exists(cls.STAGING_CONF_PATH):
            return False
        live_data = live if live is not None else cls.get_live_config()
        staging_data = staging if staging is not None else cls.get_staging_config(live_config=live_data)
        return json.dumps(live_data, sort_keys=True) != json.dumps(staging_data, sort_keys=True)

    @classmethod
    def get_config_bundle(cls) -> Dict[str, Any]:
        """live / staging / has_pending_changes を二重パースせずに一括取得する"""
        live = cls.get_live_config()
        if not os.path.exists(cls.STAGING_CONF_PATH):
            return {
                "live": live,
                "staging": live,
                "has_pending_changes": False,
            }
        staging = cls.get_staging_config(live_config=live)
        has_pending = cls.has_pending_changes(live=live, staging=staging)
        return {
            "live": live,
            "staging": staging,
            "has_pending_changes": has_pending,
        }

    @classmethod
    def save_staging(cls, data: Dict[str, Any]) -> bool:
        """ステージング設定を一時ファイルに保存する"""
        with open(cls.STAGING_CONF_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True

    @classmethod
    def discard_staging(cls) -> bool:
        """ステージング設定ファイルを破棄する"""
        if os.path.exists(cls.STAGING_CONF_PATH):
            os.remove(cls.STAGING_CONF_PATH)
        return True

    @classmethod
    def _create_backup(cls, filepath: str, max_keep: int = 1) -> Optional[str]:
        """指定ファイルのバックアップを作成し、最新 max_keep 世代のみを維持する"""
        if not os.path.exists(filepath):
            return None
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        bak_path = f"{filepath}.bak.{ts}"
        shutil.copy2(filepath, bak_path)

        existing = sorted(glob.glob(f"{filepath}.bak.*"), key=os.path.getmtime, reverse=True)
        for old_bak in existing[max_keep:]:
            try:
                os.remove(old_bak)
            except OSError:
                pass
        return os.path.basename(bak_path)

    @classmethod
    def _write_config_files(cls, staging: Dict[str, Any], logs: List[str]) -> None:
        """バックアップ作成後に map-e.conf / pppoe.conf / map-e-static-ip.conf / ddns.conf を書き出す"""
        for path in (cls.MAP_E_CONF_PATH, cls.STATIC_IP_CONF_PATH, cls.DDNS_CONF_PATH):
            bak = cls._create_backup(path, max_keep=1)
            if bak:
                logs.append(f"Backup created: {bak}")

        with open(cls.MAP_E_CONF_PATH, "w", encoding="utf-8") as f:
            f.write(generate_map_e_conf_content(staging))
        logs.append("Saved: map-e.conf")

        raw_pppoe_users = staging.get("pppoe", {}).get("users") or []
        common_users = raw_pppoe_users if isinstance(raw_pppoe_users, list) else []

        common_pppoe_path = os.path.join(WORKSPACE_DIR, "pppoe.conf")
        bak_common = cls._create_backup(common_pppoe_path, max_keep=1)
        if bak_common:
            logs.append(f"Backup created: {bak_common}")
        with open(common_pppoe_path, "w", encoding="utf-8") as f:
            f.write(generate_pppoe_conf_content(common_users))
        logs.append(f"Saved: pppoe.conf ({len(common_users)} users)")

        static_ips = staging.get("ipoe_common", {}).get("static_ips") or []
        with open(cls.STATIC_IP_CONF_PATH, "w", encoding="utf-8") as f:
            f.write(generate_static_ip_content(static_ips))
        logs.append(f"Saved: map-e-static-ip.conf ({len(static_ips)} entries)")

        with open(cls.DDNS_CONF_PATH, "w", encoding="utf-8") as f:
            f.write(generate_ddns_conf_content(staging, cls.DDNS_CONF_PATH))
        logs.append("Saved: ddns.conf")

    @classmethod
    def _resolve_compose_context(
        cls, logs: List[str]
    ) -> Tuple[Optional[List[str]], Optional[List[str]], Optional[str]]:
        """ホスト側ワークスペースパス検証と web-dashboard を除いた Compose サービス一覧を取得する"""
        host_dir = get_host_workspace_dir()
        if not is_valid_host_workspace_dir(host_dir):
            err_msg = f"ホスト側のプロジェクトパスを解決できませんでした（取得値: {host_dir}）。コンテナ更新を安全のため中断しました。"
            logs.append(f"✕ {err_msg}")
            return None, None, err_msg

        compose_file = os.path.join(WORKSPACE_DIR, "docker-compose.yml")
        base_compose = ["docker", "compose", "--project-directory", host_dir, "-f", compose_file, "-p", "map-e_ocn"]

        # web-dashboard 自身をコンテナ内から再作成すると docker compose 自体が道連れ停止するため除外する
        ret_cfg, out_cfg, err_cfg = run_cmd(base_compose + ["config", "--services"], timeout=20, cwd=WORKSPACE_DIR)
        if ret_cfg != 0:
            err_msg = "Compose サービス一覧の取得に失敗しました。"
            logs.append(f"✕ {err_msg}\n{(out_cfg + '\n' + err_cfg).strip()}")
            return None, None, err_msg

        target_services = [s.strip() for s in out_cfg.splitlines() if s.strip() and s.strip() != "web-dashboard"]
        return base_compose, target_services, None

    @classmethod
    def apply_staging(cls) -> Dict[str, Any]:
        """ステージング設定をファイルに書き出し、make generate とホスト適用を実行する"""
        staging = cls.get_staging_config()
        logs: List[str] = []

        val_errors = validate_staging_config(staging)
        if val_errors:
            error_details = "\n".join(f"・{e}" for e in val_errors)
            logs.append("✕ 設定検証エラー:\n" + error_details)
            logs.append("⚠ 入力内容に不備があるため、安全のため反映処理を中断しました。")
            return {
                "success": False,
                "message": f"設定内容に不備があります。入力内容を確認してください:\n{error_details}",
                "logs": "\n".join(logs),
            }

        try:
            cls._write_config_files(staging, logs)

            ret_g, out_g, err_g = run_cmd(["make", "-o", "check-user", "generate"], timeout=40, cwd=WORKSPACE_DIR)
            if ret_g == 0:
                logs.append("✔ 関連設定ファイルを生成しました")
            else:
                logs.append(f"✕ 設定ファイル生成に失敗しました (code {ret_g})")
                if out_g:
                    logs.append("--- make generate output ---\n" + out_g.strip())
                if err_g:
                    logs.append("--- make generate stderr ---\n" + err_g.strip())
                return {
                    "success": False,
                    "message": "設定ファイル生成に失敗しました。map-e.conf の未定義パラメータ等を確認してください。",
                    "logs": "\n".join(logs),
                }

            install_system_configs(WORKSPACE_DIR, logs)
            sync_host_vlan_interfaces(staging, logs)
            run_mape_tunnel_sync(WORKSPACE_DIR, logs)

            base_compose, target_services, ctx_err = cls._resolve_compose_context(logs)
            if ctx_err or base_compose is None or target_services is None:
                return {
                    "success": False,
                    "message": ctx_err or "Compose コンテキスト解決に失敗しました。",
                    "logs": "\n".join(logs),
                }

            ret_u, out_u, err_u = run_cmd(
                base_compose + ["up", "-d", "--remove-orphans"] + target_services,
                timeout=90,
                cwd=WORKSPACE_DIR,
            )
            if ret_u == 0:
                logs.append("✔ サービスを更新しました")
                run_cmd(["docker", "exec", "axosyslog", "syslog-ng-ctl", "reload"], timeout=10)
                run_cmd(["docker", "exec", "bind9", "rndc", "reload"], timeout=10)
                run_cmd(["docker", "exec", "chrony", "chronyc", "reload", "sources"], timeout=10)
                mape_restart_targets = [
                    s for s in ("kea-dhcp6", "radvd", "mape-provisioning-server") if s in target_services
                ]
                if mape_restart_targets:
                    ret_r, _, _ = run_cmd(base_compose + ["restart"] + mape_restart_targets, timeout=30)
                    if ret_r == 0:
                        logs.append("✔ DHCPv6 (Kea) / RA (radvd) / Provisioning Server を再起動して設定を反映しました")
                else:
                    logs.append("ℹ MAP-E VLAN 未設定（PPPoE専用）のため radvd / kea-dhcp6 / mape-provisioning-server は停止状態です")
                new_port = str(staging.get("low_layer", {}).get("WEB_DASHBOARD_PORT", "")).strip()
                if new_port.isdigit() and int(new_port) != PORT:
                    logs.append(f"ℹ Web ダッシュボードのポート変更 ({PORT} → {new_port}) を有効にするには、ホスト側で `docker compose up -d web-dashboard` を実行してください。")
            else:
                logs.append(f"✕ サービス更新に失敗しました (code {ret_u})")
                compose_err = (out_u + "\n" + err_u).strip()
                if compose_err:
                    logs.append(compose_err)

            ret_ps, out_ps, _ = run_cmd(base_compose + ["ps", "--format", "table {{.Service}}\t{{.Status}}"], timeout=10, cwd=WORKSPACE_DIR)
            if ret_ps == 0 and out_ps:
                logs.append("\n【サービス稼働ステータス】\n" + out_ps.strip())

            cls.discard_staging()
            APP_CONFIG.reload()

            success = (ret_g == 0 and ret_u == 0)
            return {
                "success": success,
                "message": "設定の反映が完了しました" if success else "設定の反映中にエラーが発生しました",
                "logs": "\n".join(logs),
            }
        except Exception as e:
            err_details = f"反映例外: {str(e)}"
            logs.append(f"\n✕ {err_details}\n{traceback.format_exc()}")
            return {"success": False, "message": err_details, "logs": "\n".join(logs)}

    @classmethod
    def restart_containers(cls) -> Dict[str, Any]:
        """ネットワーク設定を再適用してから Web 以外の Compose コンテナを再作成する"""
        logs: List[str] = []
        ret_gen, out_gen, err_gen = run_cmd(["make", "-o", "check-user", "generate"], timeout=40, cwd=WORKSPACE_DIR)
        if ret_gen != 0:
            return {
                "success": False,
                "message": "設定ファイルの再生成に失敗しました",
                "logs": (out_gen + "\n" + err_gen).strip(),
            }
        logs.append("設定ファイルを再生成しました")

        install_system_configs(WORKSPACE_DIR, logs)
        sync_host_vlan_interfaces(cls.get_live_config(), logs)
        run_mape_tunnel_sync(WORKSPACE_DIR, logs)

        base_cmd, services, ctx_err = cls._resolve_compose_context(logs)
        if ctx_err or base_cmd is None or services is None:
            return {
                "success": False,
                "message": ctx_err or "Compose コンテキスト解決に失敗しました。",
                "logs": "\n".join(logs),
            }
        if not services:
            return {"success": False, "message": "再起動対象のコンテナがありません。", "logs": ""}

        ret, out, err = run_cmd(base_cmd + ["up", "-d", "--force-recreate", "--remove-orphans"] + services, timeout=120)
        compose_logs = (out + "\n" + err).strip()
        if compose_logs:
            logs.append(compose_logs)
        return {
            "success": ret == 0,
            "message": "ネットワークを再設定し、コンテナを再起動しました" if ret == 0 else "ネットワーク再設定後のコンテナ再起動に失敗しました",
            "logs": "\n".join(logs),
        }
