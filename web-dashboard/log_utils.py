# web-dashboard/log_utils.py
"""
ログ解析・取得ユーティリティ群。
日時抽出、ログレベル判定、ローテーション考慮 tail 読み込み、ログ種別ごとの取得を提供する。
"""

import datetime
import gzip
import os
import re
from typing import List, Optional, Tuple

from constants import LOG_DIR
from utils import MONTH_MAP, run_cmd

_LOG_LEVEL_RE = re.compile(
    r"(?<![-+A-Za-z0-9_])(DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERR|FATAL|CRIT|ALERT|EMERG)(?![-+A-Za-z0-9_])",
    re.IGNORECASE,
)
_MESSAGES_EXCLUDE_RE = re.compile(
    r"\b(pppd|pppoe-server|kea-dhcp6|kea-map-e-hook|named|bind9|radvd|chrony|chronyd|web-dashboard)\b"
)
_DOCKER_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)Z\s+(.*)$")
_DOCKER_INNER_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+(.*)$")
_ISO_DT_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(?:[+-]\d{2}:\d{2})?")
_SYSLOG_DT_RE = re.compile(r"([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})")
_NAMED_DT_PATTERNS = (
    # HTTP / Provisioning server 形式: [04/Sep/2026 23:24:32]
    re.compile(r"\[?(\d{2})/([A-Za-z]{3})/(\d{4})[:\s](\d{2}):(\d{2}):(\d{2})"),
    # BIND 形式: 04-Sep-2026 23:24:00.123
    re.compile(r"(\d{2})-([A-Za-z]{3})-(\d{4})\s+(\d{2}):(\d{2}):(\d{2})"),
)


def parse_line_datetime(line: str) -> Tuple[Optional[float], Optional[str], str]:
    """ログ行から日時（エポック秒, YYYY-MM-DD HH:MM:SS, 本文）を抽出する"""
    cur_year = datetime.datetime.now().year

    # 1. Docker --timestamps (UTC ISO 形式): 2026-09-04T14:24:25.789342740Z <rest>
    m_docker = _DOCKER_TS_RE.match(line)
    if m_docker:
        utc_str, rest = m_docker.groups()
        try:
            dt_utc = datetime.datetime.fromisoformat(utc_str.split(".")[0])
            dt_jst = dt_utc + datetime.timedelta(hours=9)
            ts = dt_jst.timestamp()
            m_inner = _DOCKER_INNER_TS_RE.match(rest)
            if m_inner:
                inner_dt_str, inner_rest = m_inner.groups()
                dt_inner = datetime.datetime.fromisoformat(inner_dt_str.split(".")[0])
                return dt_inner.timestamp(), dt_inner.strftime("%Y-%m-%d %H:%M:%S"), inner_rest
            return ts, dt_jst.strftime("%Y-%m-%d %H:%M:%S"), rest
        except Exception:
            pass

    # 2. ISO 形式: 2026-09-04T22:44:38+09:00 or 2026-09-04 23:24:13
    m_iso = _ISO_DT_RE.search(line)
    if m_iso:
        y, m, d, hh, mm, ss = map(int, m_iso.groups()[:6])
        try:
            dt = datetime.datetime(y, m, d, hh, mm, ss)
            return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S"), line
        except Exception:
            pass

    # 3. Syslog 形式: Sep  4 23:24:04 or Sep 04 23:24:04
    m_syslog = _SYSLOG_DT_RE.search(line)
    if m_syslog:
        mon_str, d, hh, mm, ss = m_syslog.groups()
        mon = MONTH_MAP.get(mon_str.lower())
        if mon:
            try:
                dt = datetime.datetime(cur_year, mon, int(d), int(hh), int(mm), int(ss))
                return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S"), line
            except Exception:
                pass

    # 4 & 5. HTTP / Provisioning server 形式 / BIND 形式
    for pat in _NAMED_DT_PATTERNS:
        m_dt = pat.search(line)
        if m_dt:
            d, mon_str, y, hh, mm, ss = m_dt.groups()
            mon = MONTH_MAP.get(mon_str.lower())
            if mon:
                try:
                    dt = datetime.datetime(int(y), mon, int(d), int(hh), int(mm), int(ss))
                    return dt.timestamp(), dt.strftime("%Y-%m-%d %H:%M:%S"), line
                except Exception:
                    pass

    return None, None, line


def detect_log_level(line: str) -> str:
    """ログ行から重要度レベル (DEBUG, INFO, WARN, ERROR) を抽出する"""
    # ただし -DEBUG や +DEBUG などのコンパイルオプション文字列は除外
    m = _LOG_LEVEL_RE.search(line)
    if m:
        w = m.group(1).upper()
        if w == "NOTICE":
            return "INFO"
        if w == "WARNING":
            return "WARN"
        if w in ("ERR", "FATAL", "CRIT", "ALERT", "EMERG"):
            return "ERROR"
        return w
    return "INFO"


def read_tail_with_rotations(primary_path: str, max_lines: int = 200) -> List[str]:
    """ログファイルとローテーションファイル (.1, .2.gz, ...) を結合して末尾 max_lines 行を返す"""
    lines: List[str] = []
    if os.path.exists(primary_path) and os.path.getsize(primary_path) > 0:
        ret, out, _ = run_cmd(["tail", "-n", str(max_lines), primary_path])
        if ret == 0 and out:
            lines = out.splitlines()

    rot_idx = 1
    while len(lines) < max_lines:
        plain_path = f"{primary_path}.{rot_idx}"
        gz_path = f"{primary_path}.{rot_idx}.gz"
        needed = max_lines - len(lines)
        found = False

        if os.path.exists(plain_path) and os.path.getsize(plain_path) > 0:
            ret, out, _ = run_cmd(["tail", "-n", str(needed), plain_path])
            if ret == 0 and out:
                lines = out.splitlines() + lines
            found = True
        elif os.path.exists(gz_path) and os.path.getsize(gz_path) > 0:
            try:
                with gzip.open(gz_path, "rt", encoding="utf-8", errors="replace") as gz:
                    gz_lines = gz.readlines()
                    lines = [l.rstrip("\r\n") for l in gz_lines[-needed:]] + lines
                found = True
            except Exception:
                pass

        if not found:
            break
        rot_idx += 1

    return lines[-max_lines:]


def _pick_first_nonempty(*paths: str) -> str:
    """存在する非空ファイルの先頭パスを返す。該当がなければ最後のパスを返す。"""
    for p in paths[:-1]:
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
    return paths[-1]


def _fetch_file_or_docker_logs(
    log_path: str,
    container_name: str,
    max_lines: int,
    docker_label: Optional[str] = None,
    empty_fallback_label: Optional[str] = None,
    require_rc_zero: bool = False,
) -> Tuple[List[str], str]:
    """ファイルログを優先取得し、空の場合は docker logs へフォールバックする"""
    file_lines = read_tail_with_rotations(log_path, max_lines)
    if file_lines:
        return file_lines, f"ファイル: {log_path}"

    ret, out, err = run_cmd(["docker", "logs", "--timestamps", "--tail", str(max_lines), container_name])
    combined = (out + "\n" + err).strip()
    if require_rc_zero:
        lines = combined.splitlines() if (ret == 0 and combined) else []
    else:
        lines = combined.splitlines() if combined else []

    if lines:
        return lines[-max_lines:], (docker_label or f"コンテナ: {container_name}")
    return [], (empty_fallback_label or docker_label or f"コンテナ: {container_name}")


def fetch_logs_by_type(log_type: str, max_lines: int = 200, level_filter: str = "INFO") -> Tuple[List[str], str]:
    """
    ログ種別 (pppoe / mape / kea / bind / radvd / chrony / messages / dashboard) に応じた
    ログ行リストとソース説明文字列を返す。
    """
    lines: List[str] = []
    source_desc = ""

    if log_type == "pppoe":
        p = os.path.join(LOG_DIR, "pppoe-server.log")
        return _fetch_file_or_docker_logs(p, "pppoe-server", max_lines, require_rc_zero=True)

    if log_type == "mape":
        p_tun = os.path.join(LOG_DIR, "mape-tunnel-events.log")
        p_prov = os.path.join(LOG_DIR, "mape-provisioning-server.log")
        accum: List[str] = []
        for p in (p_tun, p_prov):
            file_lines = read_tail_with_rotations(p, max_lines)
            if file_lines:
                accum.extend(file_lines)
        _, out, err = run_cmd(["docker", "logs", "--timestamps", "--tail", str(max_lines), "mape-provisioning-server"])
        d_lines = (out + "\n" + err).strip().splitlines()
        accum.extend([l for l in d_lines if l.strip()])
        return (accum[-max_lines:] if accum else []), "MAP-E トンネル & プロビジョニングログ"

    if log_type == "kea":
        lvl = level_filter.upper()
        default_kea = os.path.join(LOG_DIR, "kea", "kea-dhcp6.log")
        if lvl == "DEBUG":
            p = _pick_first_nonempty(os.path.join(LOG_DIR, "kea", "kea-dhcp6-debug.log"), default_kea)
        elif lvl in ("WARN", "ERROR"):
            p = _pick_first_nonempty(os.path.join(LOG_DIR, "kea", "kea-dhcp6-warn.log"), default_kea)
        else:
            p = default_kea
        return _fetch_file_or_docker_logs(
            p,
            "kea-dhcp6",
            max_lines,
            docker_label="コンテナ: kea-dhcp6 (STDOUT)",
            empty_fallback_label="kea-dhcp6",
        )

    if log_type == "bind":
        p = os.path.join(LOG_DIR, "bind.log")
        return _fetch_file_or_docker_logs(p, "bind9", max_lines)

    if log_type in ("radvd", "chrony", "dashboard"):
        filename = "web-dashboard-access.log" if log_type == "dashboard" else f"{log_type}.log"
        p = os.path.join(LOG_DIR, filename)
        lines = read_tail_with_rotations(p, max_lines)
        return lines, f"ファイル: {p}"

    if log_type == "messages":
        default_msg = os.path.join(LOG_DIR, "messages")
        if level_filter.upper() in ("WARN", "ERROR"):
            p = _pick_first_nonempty(os.path.join(LOG_DIR, "errors.log"), default_msg)
        else:
            p = default_msg
        file_lines = read_tail_with_rotations(p, max_lines * 5)
        # ダッシュボード自身のアクセスログおよび個別サービスログを messages から除外
        filtered = [l for l in file_lines if not _MESSAGES_EXCLUDE_RE.search(l)]
        return filtered[-max_lines:], f"ファイル: {p}"

    return lines, source_desc
