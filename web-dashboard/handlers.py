# web-dashboard/handlers.py
"""
Section 4: HTTP Request Handling & Dispatch
  - DashboardHandler : 全 API エンドポイントのルーティングと処理
"""

import datetime
import gzip
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from constants import WORKSPACE_DIR, STATIC_DIR
from config_app import APP_CONFIG, calc_br_ipv6
from config_parsers import parse_static_ips
from config_manager import ConfigManager
from host_syncer import run_mape_tunnel_sync
from log_utils import parse_line_datetime, detect_log_level, fetch_logs_by_type
from ping_worker import sync_active_ping_targets
from collectors import PPPoECollector, MAPECollector
from utils import (
    run_cmd,
    KeaClient,
    delete_dynamic_mape_routes,
    get_container_statuses,
)

_VRF_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")
_ANSI_ESCAPE_RE = re.compile(r"(?:\x1B[@-Z\\-_]|[\x80-\x9A\x9C-\x9F]|(?:\x1B\[|\x9B)[0-?]*[ -/]*[@-~])")

_LOG_TYPE_ALIASES = {
    "kea_hook": "kea",
    "tunnel": "mape",
}
_LOG_LEVEL_ORDER = {
    "DEBUG": 1,
    "INFO": 2,
    "WARN": 3,
    "ERROR": 4,
}
_LOG_TYPE_LABELS = {
    "pppoe": "PPPoE",
    "mape": "MAP-E",
    "kea": "Kea",
    "bind": "DNS",
    "radvd": "RADVD",
    "chrony": "Chrony",
    "messages": "System",
}


def _parse_vrf_param(query) -> str:
    """クエリ辞書から安全な VRF デバイス名を抽出する"""
    vrf = query.get("vrf", [""])[0].strip()
    if vrf and not _VRF_NAME_RE.match(vrf):
        return ""
    return vrf


def _parse_int_param(query, key: str, default: int, min_val: int, max_val: int) -> int:
    """クエリ辞書から整数パラメータを安全に抽出し、指定範囲にクランプする"""
    raw = query.get(key, [str(default)])[0]
    try:
        val = int(raw)
    except (ValueError, TypeError):
        val = default
    return min(max(val, min_val), max_val)


def _normalize_log_types(types_param: str):
    """ログ種別クエリを正規化・重複排除したリストへ変換する"""
    requested_types = [t.strip().lower() for t in types_param.split(",") if t.strip()]
    if not requested_types:
        return ["pppoe"]

    normalized_types = []
    for t in requested_types:
        mapped = _LOG_TYPE_ALIASES.get(t, t)
        if mapped not in normalized_types:
            normalized_types.append(mapped)
    return normalized_types


def _collect_and_merge_log_entries(normalized_types, lines_cnt: int, level_filter: str):
    """複数種別のログを並列取得し、日時・レベル付与のうえ時系列ソートして結合する"""
    min_level_val = _LOG_LEVEL_ORDER.get(level_filter, 2) if level_filter != "ALL" else 0

    results = {}
    if normalized_types:
        with ThreadPoolExecutor(max_workers=min(len(normalized_types), 6)) as executor:
            futures = [
                executor.submit(lambda lt: (lt, *fetch_logs_by_type(lt, lines_cnt, level_filter)), t)
                for t in normalized_types
            ]
            for f in futures:
                t, raw_lines, sdesc = f.result()
                results[t] = (raw_lines, sdesc)

    all_entries = []
    sources = {}
    for t in normalized_types:
        raw_lines, sdesc = results.get(t, ([], "-"))
        sources[t] = sdesc
        last_ts = datetime.datetime.now().timestamp() - 86400

        for line in raw_lines:
            if not line.strip():
                continue
            ts, time_str, cleaned_line = parse_line_datetime(line)
            if ts is not None:
                last_ts = ts
            else:
                last_ts += 0.0001
                ts = last_ts
                time_str = datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")

            detected_level = detect_log_level(cleaned_line)
            entry_level_val = _LOG_LEVEL_ORDER.get(detected_level, 2)
            if level_filter != "ALL" and entry_level_val < min_level_val:
                continue

            all_entries.append({
                "type": t,
                "label": _LOG_TYPE_LABELS.get(t, t.upper()),
                "level": detected_level,
                "ts": ts,
                "time": time_str,
                "text": cleaned_line,
            })

    all_entries.sort(key=lambda x: x["ts"])
    return all_entries[-lines_cnt:], sources


def get_system_vrfs():
    """ホスト上に存在する VRF デバイス名一覧を返す。"""
    ret, out, _ = run_cmd(["ip", "-o", "link", "show", "type", "vrf"])
    vrfs = []
    if ret == 0:
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 2:
                dev = parts[1].strip()
                if "@" in dev:
                    dev = dev.split("@")[0]
                if dev:
                    vrfs.append(dev)
    try:
        for srv in getattr(APP_CONFIG, "pppoe_servers", []):
            if srv.get("vrf_enabled"):
                name = srv.get("service_name") or srv.get("ac_name")
                if name:
                    v_name = f"vrf-{name.replace(' ', '_')[:11]}"
                    if v_name not in vrfs:
                        vrfs.append(v_name)
    except Exception:
        pass
    return sorted(list(set(vrfs)))


class DashboardHandler(BaseHTTPRequestHandler):
    """Web ダッシュボードの HTTP リクエスト処理およびルーティングディスパッチャ"""

    protocol_version = "HTTP/1.1"
    timeout = 30

    _STATIC_CACHE = {}
    _STATIC_CACHE_LOCK = threading.Lock()
    _GZIP_MIN_BYTES = 512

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
    }

    _MIME_TYPES = {
        ".css": "text/css",
        ".js": "application/javascript",
        ".html": "text/html",
    }

    def address_string(self):
        # リクエストごとの逆引きDNS (PTR) による遅延を防ぐため生のクライアントIPを返す
        return self.client_address[0]

    def log_message(self, format, *args):
        # アクセスログは stderr（WARN/ERR扱い）ではなく stdout（INFO扱い）に出力
        sys.stdout.write(
            "%s - - [%s] %s\n"
            % (self.address_string(), self.log_date_time_string(), format % args)
        )
        sys.stdout.flush()

    def _client_accepts_gzip(self) -> bool:
        ae = (self.headers.get("Accept-Encoding") or "").lower()
        return "gzip" in ae

    def _matches_if_none_match(self, etag: str) -> bool:
        inm = (self.headers.get("If-None-Match") or "").strip()
        if not inm:
            return False
        if inm == "*":
            return True
        norm_target = etag.removeprefix("W/").strip()
        for token in inm.split(","):
            if token.strip().removeprefix("W/").strip() == norm_target:
                return True
        return False

    def _write_body(self, body: bytes) -> None:
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_payload(
        self,
        status: int,
        content_type: str,
        raw_bytes: bytes,
        cache_control: str,
        etag: str = "",
        gz_bytes: bytes = b"",
    ) -> None:
        use_gzip = False
        payload = raw_bytes
        if self._client_accepts_gzip() and len(raw_bytes) >= self._GZIP_MIN_BYTES:
            compressed = gz_bytes if gz_bytes else gzip.compress(raw_bytes, compresslevel=5)
            if len(compressed) < len(raw_bytes):
                payload = compressed
                use_gzip = True

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Vary", "Accept-Encoding")
        if etag:
            self.send_header("ETag", etag)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self._write_body(payload)

    @classmethod
    def _get_cached_static(cls, filepath: str):
        st = os.stat(filepath)
        with cls._STATIC_CACHE_LOCK:
            cached = cls._STATIC_CACHE.get(filepath)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                return cached

        with open(filepath, "rb") as f:
            raw_bytes = f.read()
        etag = f'W/"{st.st_size:x}-{st.st_mtime_ns:x}"'
        gz_bytes = gzip.compress(raw_bytes, compresslevel=5) if len(raw_bytes) >= cls._GZIP_MIN_BYTES else b""
        if gz_bytes and len(gz_bytes) >= len(raw_bytes):
            gz_bytes = b""
        entry = (st.st_mtime_ns, st.st_size, etag, raw_bytes, gz_bytes)
        with cls._STATIC_CACHE_LOCK:
            cls._STATIC_CACHE[filepath] = entry
        return entry

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self._send_payload(
            status=status,
            content_type="application/json; charset=utf-8",
            raw_bytes=body,
            cache_control="no-cache, no-store, must-revalidate",
        )

    def send_file(self, filepath, content_type="text/html; charset=utf-8", cache_immutable=False):
        try:
            _, _, etag, raw_bytes, gz_bytes = self._get_cached_static(filepath)
        except OSError:
            self.send_error(404, "File Not Found")
            return

        cache_control = "public, max-age=86400" if cache_immutable else "no-cache"
        if self._matches_if_none_match(etag):
            self.send_response(304)
            self.send_header("Cache-Control", cache_control)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return

        self._send_payload(
            status=200,
            content_type=content_type,
            raw_bytes=raw_bytes,
            cache_control=cache_control,
            etag=etag,
            gz_bytes=gz_bytes,
        )

    def _begin_sse_response(self):
        self.close_connection = True
        try:
            self.connection.settimeout(None)
        except Exception:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _send_sse_event(self, data, event=None):
        prefix = f"event: {event}\n" if event else ""
        self.wfile.write(f"{prefix}data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _stream_subprocess_sse(self, cmd, line_transform=None):
        """サブプロセスの標準出力を行単位の SSE イベントとしてストリーミング配信する"""
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except Exception as e:
            self._send_sse_event(str(e), event="error")
            return

        assert proc.stdout is not None
        try:
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                out_line = line_transform(line) if line_transform else line.rstrip()
                self._send_sse_event(out_line)
        except (BrokenPipeError, ConnectionResetError):
            proc.kill()
            return
        finally:
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

        self._send_sse_event(proc.returncode, event="done")

    # --- GET Handlers ---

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
            "br_info": APP_CONFIG.br_info,
            "ipoe_vlans": APP_CONFIG.ipoe_vlans,
            "pppoe_clients": pppoe_list,
            "mape_clients": mape_list,
            "containers": get_container_statuses(),
        })

    def handle_get_vrfs(self, query):
        self.send_json({"vrfs": get_system_vrfs()})

    def handle_get_ping(self, query):
        target = query.get("host", [""])[0].strip()
        count = _parse_int_param(query, "count", 4, 1, 10)
        vrf = _parse_vrf_param(query)

        if not target:
            self.send_json({"error": "Host parameter is required"}, 400)
            return

        is_v6 = ":" in target
        cmd = ["ping"]
        if vrf:
            cmd.extend(["-I", vrf])
        cmd.extend(["-6" if is_v6 else "-4", "-c", str(count), "-W", "1", target])
        ret, out, err = run_cmd(cmd, timeout=count * 2 + 3)
        self.send_json({
            "host": target,
            "vrf": vrf or None,
            "returncode": ret,
            "success": ret == 0,
            "output": out if ret == 0 else (out + "\n" + err),
        })

    def handle_get_ping_stream(self, query):
        """Ping の出力を Server-Sent Events (SSE) でリアルタイムに返す。"""
        target = query.get("host", [""])[0].strip()
        count = _parse_int_param(query, "count", 4, 1, 10)
        vrf = _parse_vrf_param(query)

        self._begin_sse_response()
        if not target:
            self._send_sse_event("Host parameter is required", event="error")
            return

        is_v6 = ":" in target
        cmd = ["ping"]
        if vrf:
            cmd.extend(["-I", vrf])
        cmd.extend(["-6" if is_v6 else "-4", "-c", str(count), "-W", "1", target])
        self._stream_subprocess_sse(cmd)

    def handle_get_rustscan_stream(self, query):
        """RustScan による全ポートスキャン出力を Server-Sent Events (SSE) でリアルタイム配信する。"""
        target = query.get("host", [""])[0].strip()
        vrf = _parse_vrf_param(query)

        self._begin_sse_response()
        if not target:
            self._send_sse_event("Host parameter is required", event="error")
            return

        # セキュリティ検証: 有効な IPv4 アドレスのみ許可 (コマンドインジェクション防止)
        try:
            ipaddress.IPv4Address(target)
        except ValueError:
            self._send_sse_event("Invalid IPv4 address format", event="error")
            return

        cmd = ["sudo"]
        if vrf:
            cmd.extend(["ip", "vrf", "exec", vrf])
        cmd.extend([
            "rustscan",
            "--accessible",
            "--no-banner",
            "--ulimit", "5000",
            "-b", "2000",
            "-t", "1000",
            "-a", target,
            "-r", "1-65535",
            "--",
            "-sV",
            "-Pn",
        ])
        self._stream_subprocess_sse(cmd, line_transform=lambda l: _ANSI_ESCAPE_RE.sub("", l).rstrip())

    def handle_get_routes(self, query):
        vrf = _parse_vrf_param(query)
        vrfs = get_system_vrfs()

        if vrf:
            cmd4 = ["ip", "-4", "route", "show", "vrf", vrf]
            cmd6 = ["ip", "-6", "route", "show", "vrf", vrf]
        else:
            cmd4 = ["ip", "-4", "route", "show"]
            cmd6 = ["ip", "-6", "route", "show"]

        ret4, out4, _ = run_cmd(cmd4)
        ret6, out6, _ = run_cmd(cmd6)
        v6_lines = out6.strip().splitlines() if ret6 == 0 else []

        collapsed_v6 = []
        fe80_collapsed = False
        for line in v6_lines:
            if line.startswith("fe80::/64"):
                if not fe80_collapsed:
                    collapsed_v6.append("fe80::/64 (省略)")
                    fe80_collapsed = True
            else:
                collapsed_v6.append(line)

        self.send_json({
            "vrf": vrf or "default",
            "vrfs": vrfs,
            "ipv4_routes": out4.strip().splitlines() if ret4 == 0 else [],
            "ipv6_routes": collapsed_v6,
        })

    def handle_get_interfaces(self, query):
        ret, out, _ = run_cmd(["ip", "-j", "-d", "addr", "show"])
        interfaces = []
        if ret == 0 and out.strip():
            try:
                interfaces = json.loads(out)
            except Exception:
                pass
        self.send_json({"interfaces": interfaces})

    def handle_get_ntp_status(self, query):
        ret_s, out_s, err_s = run_cmd(["docker", "exec", "chrony", "chronyc", "-n", "sources", "-v"], timeout=5)
        ret_t, out_t, err_t = run_cmd(["docker", "exec", "chrony", "chronyc", "-n", "tracking"], timeout=5)
        ret_c, out_c, err_c = run_cmd(["docker", "exec", "chrony", "chronyc", "-n", "clients"], timeout=5)

        tracking_data = {}
        if ret_t == 0 and out_t:
            for line in out_t.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    tracking_data[k.strip()] = v.strip()

        sources_data = []
        if ret_s == 0 and out_s:
            in_table = False
            for line in out_s.splitlines():
                if line.startswith("======="):
                    in_table = True
                    continue
                if not in_table:
                    continue
                line = line.strip()
                if not line:
                    continue
                parts = line.split(None, 6)
                if len(parts) >= 7:
                    ms = parts[0]
                    sources_data.append({
                        "mode": ms[0] if len(ms) > 0 else "^",
                        "state": ms[1] if len(ms) > 1 else "?",
                        "name": parts[1],
                        "stratum": parts[2],
                        "poll": parts[3],
                        "reach": parts[4],
                        "last_rx": parts[5],
                        "last_sample": parts[6],
                    })

        self.send_json({
            "success": (ret_s == 0 or ret_t == 0),
            "tracking": tracking_data,
            "sources": sources_data,
            "raw_sources": out_s.strip() if ret_s == 0 else (err_s.strip() or "取得失敗"),
            "raw_tracking": out_t.strip() if ret_t == 0 else (err_t.strip() or "取得失敗"),
            "raw_clients": out_c.strip() if ret_c == 0 else (err_c.strip() or "なし"),
        })

    def handle_get_cert_fortigate(self, query):
        cert_paths = [
            os.path.join(WORKSPACE_DIR, "mape-provisioning-server", "server.crt"),
            "/usr/local/bin/server.crt",
            "./mape-provisioning-server/server.crt",
        ]
        cert_content = ""
        for cp in cert_paths:
            if os.path.exists(cp):
                try:
                    with open(cp, "r", encoding="utf-8") as f:
                        cert_content = f.read().strip()
                        if cert_content:
                            break
                except Exception:
                    pass

        fg_cmd = f"""config vpn certificate ca
    edit "test_OCN_MAP_E_CA"
        set ca "{cert_content}"
    next
end"""

        fg_refresh_cmd = """config system vne-interface
    edit "vne.wan1"
        unset bmr-hostname
    next
end
diagnose test application vned 99"""

        self.send_json({
            "cert_found": bool(cert_content),
            "cert_content": cert_content,
            "import_command": fg_cmd,
            "refresh_command": fg_refresh_cmd,
        })

    def handle_get_logs(self, query):
        types_param = query.get("types", query.get("type", ["pppoe"]))[0]
        normalized_types = _normalize_log_types(types_param)
        lines_cnt = _parse_int_param(query, "lines", 200, 10, 1000)

        level_filter = query.get("level", ["INFO"])[0].upper()
        if level_filter not in ("ALL", "DEBUG", "INFO", "WARN", "ERROR"):
            level_filter = "INFO"

        merged_entries, sources = _collect_and_merge_log_entries(normalized_types, lines_cnt, level_filter)
        plain_lines = [f"[{e['label']}] {e['time']} | {e['text']}" for e in merged_entries]
        source_desc_summary = " / ".join(f"{_LOG_TYPE_LABELS.get(k, k)}: {v}" for k, v in sources.items())

        self.send_json({
            "types": normalized_types,
            "type": normalized_types[0] if normalized_types else "pppoe",
            "file": source_desc_summary,
            "sources": sources,
            "entries": merged_entries,
            "lines": plain_lines,
        })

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
        hgw_vlans = _g("HGW_VLANS", "")

        br_ipv6 = calc_br_ipv6(br_prefix, br_ipv4_addr)

        dyn_vlans = set(slaac_dyn_vlans.split() + pd_dyn_vlans.split() + hgw_vlans.split())
        static_entries = []
        for try_path in (
            os.path.join(WORKSPACE_DIR, "map-e-static-ip.conf"),
            "/etc/map-e-static-ip.conf",
        ):
            if os.path.exists(try_path):
                try:
                    for entry in parse_static_ips(try_path):
                        vlan_key = entry["vlan"]
                        ipv4_val = "" if vlan_key in dyn_vlans else entry["ip"]
                        static_entries.append({
                            "key": vlan_key,
                            "ipv4": ipv4_val,
                            "note": entry["note"],
                        })
                    break
                except Exception:
                    pass

        self.send_json({
            "BASE_SUBNET": base_subnet,
            "BR_PREFIX": br_prefix,
            "BR_IPV4_ADDR": br_ipv4_addr,
            "BR_IPV4_POOL": _g("BR_IPV4_POOL", "10.218.0.0/16"),
            "BR_IPV6": br_ipv6,
            "SLAAC_BR_BASE": _g("SLAAC_BR_BASE", "1000"),
            "SLAAC_FIX_BR_PREFIX": _g("SLAAC_FIX_BR_PREFIX", "3000"),
            "PD_POOL": _g("PD_POOL", "2000"),
            "PD_FIX_POOL": _g("PD_FIX_POOL", "4000"),
            "HGW_BR_BASE": _g("HGW_BR_BASE", "5000"),
            "HGW_FIX_BR_BASE": _g("HGW_FIX_BR_BASE", "6000"),
            "SLAAC_DYN_VLANS": slaac_dyn_vlans,
            "PD_DYN_VLANS": pd_dyn_vlans,
            "SLAAC_FIX_VLANS": _g("SLAAC_FIX_VLANS", ""),
            "PD_FIX_VLANS": _g("PD_FIX_VLANS", ""),
            "HGW_VLANS": hgw_vlans,
            "HGW_FIX_VLANS": _g("HGW_FIX_VLANS", ""),
            "static_entries": static_entries,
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

    # --- POST Handlers ---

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
