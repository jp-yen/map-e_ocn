# web-dashboard/handlers.py
"""
Section 4: HTTP Request Handling & Dispatch
  - DashboardHandler : ルーティングおよびクライアント管理 API エンドポイント
    (共通HTTP応答: handlers_http / ツールAPI: handlers_tools / 設定API: handlers_config)
"""

import datetime
import json
import os
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from constants import WORKSPACE_DIR, STATIC_DIR
from config_app import APP_CONFIG
from host_syncer import run_mape_tunnel_sync
from ping_worker import sync_active_ping_targets
from collectors import PPPoECollector, MAPECollector
from utils import (
    run_cmd,
    KeaClient,
    delete_dynamic_mape_routes,
    get_container_statuses,
)
from handlers_http import HttpResponseMixin
from handlers_tools import ToolsApiMixin, get_system_vrfs  # noqa: F401
from handlers_config import ConfigApiMixin


class DashboardHandler(HttpResponseMixin, ToolsApiMixin, ConfigApiMixin, BaseHTTPRequestHandler):
    """Web ダッシュボードの HTTP リクエスト処理およびルーティングディスパッチャ"""

    protocol_version = "HTTP/1.1"
    timeout = 30

    _GET_ROUTES = {
        "/api/clients": "handle_get_clients",
        "/api/vrfs": "handle_get_vrfs",
        "/api/ping": "handle_get_ping",
        "/api/ping/stream": "handle_get_ping_stream",
        "/api/rustscan/stream": "handle_get_rustscan_stream",
        "/api/routes": "handle_get_routes",
        "/api/interfaces": "handle_get_interfaces",
        "/api/cert/fortigate": "handle_get_cert_fortigate",
        "/api/logs": "handle_get_logs",
        "/api/ntp/status": "handle_get_ntp_status",
        "/api/config": "handle_get_config",
        "/api/config/template": "handle_get_config_template",
        "/api/mape-conf-vars": "handle_get_mape_conf_vars",
    }

    _POST_ROUTES = {
        "/api/disconnect/pppoe": "handle_post_disconnect_pppoe",
        "/api/disconnect/mape": "handle_post_disconnect_mape",
        "/api/reset/mape": "handle_post_reset_mape",
        "/api/config/stage": "handle_post_config_stage",
        "/api/config/discard": "handle_post_config_discard",
        "/api/config/apply": "handle_post_config_apply",
        "/api/containers/restart": "handle_post_containers_restart",
    }

    _PAGE_ROUTES = {
        "/": "index.html",
        "/index.html": "index.html",
        "/config": "config.html",
        "/tools/ping": "tool_ping.html",
        "/tools/routes": "tool_routes.html",
        "/tools/interfaces": "tool_interfaces.html",
        "/tools/logs": "tool_logs.html",
        "/tools/mape-calc": "tool_mape_calc.html",
        "/tools/cidr": "tool_cidr.html",
    }

    _MIME_TYPES = {
        ".css": "text/css",
        ".js": "application/javascript",
        ".html": "text/html",
    }

    # --- Client & Route Dispatch Handlers ---

    def handle_get_clients(self, query):
        APP_CONFIG.reload()
        pppoe_list = PPPoECollector.collect()
        mape_list = MAPECollector.collect()
        sync_active_ping_targets(pppoe_list, mape_list)
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        self.send_json({
            "timestamp": now_str,
            "summary": {
                "pppoe_count": len(pppoe_list),
                "mape_count": len(mape_list),
                "total_count": len(pppoe_list) + len(mape_list),
            },
            "pppoe_servers": APP_CONFIG.pppoe_servers,
            "pppoe_untag": APP_CONFIG.pppoe_untag,
            "pppoe_vlans": APP_CONFIG.pppoe_vlans,
            "access_if": APP_CONFIG.get("ACCESS_IF", "eth1"),
            "br_info": APP_CONFIG.br_info,
            "ipoe_vlans": APP_CONFIG.ipoe_vlans,
            "pppoe_clients": pppoe_list,
            "mape_clients": mape_list,
            "containers": get_container_statuses(),
        })

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        handler_name = self._GET_ROUTES.get(path)
        if handler_name:
            getattr(self, handler_name)(query)
            return

        if path in self._PAGE_ROUTES:
            self.send_file(os.path.join(STATIC_DIR, self._PAGE_ROUTES[path]))
            return

        # 静的アセット配信
        static_root = os.path.abspath(STATIC_DIR)
        static_target = os.path.abspath(os.path.normpath(os.path.join(static_root, path.lstrip("/"))))
        try:
            in_static_dir = os.path.commonpath([static_root, static_target]) == static_root
        except ValueError:
            in_static_dir = False

        if in_static_dir and os.path.isfile(static_target):
            _, ext = os.path.splitext(static_target)
            mime = self._MIME_TYPES.get(ext, "text/plain")
            if ext in (".css", ".js"):
                mime = f"{mime}; charset=utf-8"
            has_version = bool(query.get("v", [""])[0].strip())
            self.send_file(
                static_target,
                mime,
                cache_immutable=(has_version and ext in (".css", ".js")),
            )
            return

        self.send_error(404, "Not Found")

    # --- POST Client Action Handlers ---

    def handle_post_disconnect_pppoe(self, body):
        pid = body.get("pid")
        ifname = body.get("interface", "")
        if not pid:
            self.send_json({"error": "PID is required for PPPoE disconnect"}, 400)
            return

        try:
            run_cmd(["kill", "-TERM", str(pid)], privileged=True)
            time.sleep(0.5)
            ret, _, _ = run_cmd(["kill", "-0", str(pid)], privileged=True)
            if ret == 0:
                run_cmd(["kill", "-KILL", str(pid)], privileged=True)

            self.send_json({
                "success": True,
                "message": f"PPPoE session {ifname} (PID {pid}) disconnected.",
            })
        except Exception as e:
            self.send_json({"error": str(e)}, 500)

    def handle_post_disconnect_mape(self, body):
        prefix = body.get("prefix", "").strip()
        ipv4 = body.get("ipv4", "").strip()
        ce_ipv6 = body.get("ce_ipv6", "").strip()

        results = []

        # 1. Kea DHCPv6 リース削除 & PD 静的ルート削除
        if prefix and prefix != "-":
            pd_res = KeaClient.delete_pd_lease(prefix)
            results.extend(pd_res)
            run_cmd(["ip", "-6", "route", "del", prefix, "proto", "static"], privileged=True)

        # 2. Linux カーネルトンネル経路 (mpe-common) 削除 (proto 250 事前登録ルートは維持・再同期)
        if ipv4 and ipv4 != "-":
            del_count = delete_dynamic_mape_routes(ipv4)
            results.append(f"Route del {ipv4}: deleted {del_count} dynamic entries")

        # 3. NDP キャッシュ削除 & 事前登録ルート整合
        if ce_ipv6 and ce_ipv6 != "-":
            ret, _, _ = run_cmd(["ip", "-6", "neigh", "flush", "to", ce_ipv6], privileged=True)
            results.append(f"NDP flush {ce_ipv6}: code {ret}")
        run_mape_tunnel_sync(WORKSPACE_DIR)

        self.send_json({
            "success": True,
            "message": f"MAP-E client disconnected: {', '.join(results)}",
        })

    def handle_post_reset_mape(self, body):
        """機器入れ替え等のトラブル復旧用: 全 Kea リース・PD静的ルート・動的トンネルルート・NDPキャッシュを一括リセットする"""
        del_leases = 0
        del_pd_routes = 0
        del_neigh = 0

        # 1. Kea DHCPv6 の全アクティブリースを削除
        resp = KeaClient.send_cmd({"command": "lease6-get-all"})
        if resp.get("result") == 0:
            for row in resp.get("arguments", {}).get("leases", []):
                addr = (row.get("ip-address") or "").strip()
                ltype = row.get("type", "IA_PD")
                if not addr:
                    continue
                d_resp = KeaClient.send_cmd({
                    "command": "lease6-del",
                    "arguments": {"ip-address": addr, "type": ltype},
                })
                if d_resp.get("result") == 0:
                    del_leases += 1

        # 2. MAP-E VLAN 上の DHCPv6-PD 動的静的ルートを削除
        ret_r6, out_r6, _ = run_cmd(["ip", "-6", "route", "show", "proto", "static"])
        if ret_r6 == 0 and out_r6:
            for line in out_r6.splitlines():
                parts = line.split()
                if not parts or "dev" not in parts:
                    continue
                pfx = parts[0]
                dev = parts[parts.index("dev") + 1]
                if "." in dev and not pfx.startswith("fe80"):
                    if run_cmd(["ip", "-6", "route", "del", pfx, "dev", dev, "proto", "static"], privileged=True)[0] == 0:
                        del_pd_routes += 1

        # 3. mpe-common 上の動的トンネルルート (proto 250 以外) を削除
        del_tun_routes = delete_dynamic_mape_routes()

        # 4. MAP-E VLAN 上の PERMANENT / グローバル NDP キャッシュを一掃 (旧 MAC 残存防止)
        ret_nb, out_nb, _ = run_cmd(["ip", "-6", "neigh", "show"])
        if ret_nb == 0 and out_nb:
            for line in out_nb.splitlines():
                parts = line.split()
                if len(parts) < 3 or "dev" not in parts:
                    continue
                addr = parts[0]
                dev = parts[parts.index("dev") + 1]
                if "." not in dev:
                    continue
                if "PERMANENT" in parts or not addr.lower().startswith("fe80"):
                    if run_cmd(["ip", "-6", "neigh", "del", addr, "dev", dev], privileged=True)[0] == 0:
                        del_neigh += 1

        # 5. 事前登録ルート (proto 250) を再同期
        run_mape_tunnel_sync(WORKSPACE_DIR)

        self.send_json({
            "success": True,
            "message": (
                f"MAP-E 状態をリセットしました "
                f"(リース削除: {del_leases}, PD経路: {del_pd_routes}, "
                f"動的トンネル: {del_tun_routes}, NDP: {del_neigh})"
            ),
        })

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        post_data = self.rfile.read(length) if length > 0 else b"{}"

        try:
            body = json.loads(post_data.decode("utf-8"))
        except Exception:
            body = {}

        handler_name = self._POST_ROUTES.get(path)
        if handler_name:
            getattr(self, handler_name)(body)
            return

        self.send_error(404, "Action Not Found")
