# web-dashboard/collectors.py
"""
データコレクターモジュール (下位互換ファサード)。

分割後の各モジュールから公開シンボルを再エクスポートする:
  - pppoe_collector : PPPoECollector
  - mape_collector  : MAPECollector
  - ping_worker     : 死活監視ヘルパー
"""

from pppoe_collector import PPPoECollector
from mape_collector import MAPECollector
from ping_worker import (
    get_cached_ping,
    get_mape_ping_ipv4,
    sync_active_ping_targets,
    check_ndp_status,
    start_background_ping_worker,
)

__all__ = [
    "PPPoECollector",
    "MAPECollector",
    "get_cached_ping",
    "get_mape_ping_ipv4",
    "sync_active_ping_targets",
    "check_ndp_status",
    "start_background_ping_worker",
]
