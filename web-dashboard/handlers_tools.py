# web-dashboard/handlers_tools.py
"""
運用・診断ツール系 API (/api/vrfs, /api/ping, /api/rustscan, /api/routes,
/api/interfaces, /api/ntp/status, /api/cert/fortigate, /api/logs) Mixin。
"""

import datetime
import ipaddress
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

from config_app import APP_CONFIG
from config_parsers import resolve_config_path
from log_utils import parse_line_datetime, detect_log_level, fetch_logs_by_type
from utils import run_cmd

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


class ToolsApiMixin:
    """診断・ネットワーク・ログ・証明書ツール API ハンドラ群"""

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
        cert_path = resolve_config_path(
            os.path.join("mape-provisioning-server", "server.crt"),
            fallback_paths=("/usr/local/bin/server.crt", "./mape-provisioning-server/server.crt"),
        )
        cert_content = ""
        if cert_path:
            try:
                with open(cert_path, "r", encoding="utf-8") as f:
                    cert_content = f.read().strip()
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
