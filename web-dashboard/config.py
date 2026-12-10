# web-dashboard/config.py
"""
設定・環境管理モジュール (下位互換ファサード)。

分割後の各モジュールから公開シンボルを再エクスポートする:
  - config_parsers    : parse_env_file / parse_pppoe_users / parse_static_ips / parse_ddns_conf
  - config_validators : is_valid_ddns_hostname / validate_staging_config
  - config_generators : generate_map_e_conf_content / generate_pppoe_conf_content /
                        generate_static_ip_content / generate_ddns_conf_content
  - config_app        : AppConfig / APP_CONFIG
  - host_syncer       : parse_system_interfaces / sync_host_vlan_interfaces /
                        run_mape_tunnel_sync / install_system_configs
  - config_manager    : ConfigManager
"""

from config_parsers import (
    resolve_config_path,
    parse_env_file,
    parse_pppoe_users,
    parse_static_ips,
    parse_ddns_conf,
)
from config_validators import (
    is_valid_ddns_hostname,
    validate_staging_config,
)
from config_generators import (
    generate_map_e_conf_content,
    generate_pppoe_conf_content,
    generate_static_ip_content,
    generate_ddns_conf_content,
)
from config_app import (
    AppConfig,
    APP_CONFIG,
)
from host_syncer import (
    parse_system_interfaces,
    sync_host_vlan_interfaces,
    run_mape_tunnel_sync,
    install_system_configs,
)
from config_manager import ConfigManager

__all__ = [
    "resolve_config_path",
    "parse_env_file",
    "parse_pppoe_users",
    "parse_static_ips",
    "parse_ddns_conf",
    "is_valid_ddns_hostname",
    "validate_staging_config",
    "generate_map_e_conf_content",
    "generate_pppoe_conf_content",
    "generate_static_ip_content",
    "generate_ddns_conf_content",
    "parse_system_interfaces",
    "sync_host_vlan_interfaces",
    "run_mape_tunnel_sync",
    "install_system_configs",
    "AppConfig",
    "APP_CONFIG",
    "ConfigManager",
]
