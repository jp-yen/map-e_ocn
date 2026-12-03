# web-dashboard/config_parsers.py
"""
設定ファイル解析ヘルパー群。
map-e.conf / pppoe.conf / map-e-static-ip.conf / ddns.conf のパースを担当する。
"""

import os
import re
from typing import Any, Dict, Iterator, List


def _iter_conf_lines(path: str) -> Iterator[str]:
    """設定ファイルが存在する場合、空行および # コメント行を除いた各行を順次返す"""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            yield stripped


def parse_env_file(path: str) -> Dict[str, str]:
    """Shell スタイルの KEY=VALUE 設定ファイルを解析し、文字列の辞書を返す"""
    vars_dict: Dict[str, str] = {}
    for line in _iter_conf_lines(path):
        m = re.match(r"^([A-Za-z0-9_]+)=([\"']?)(.*?)\2$", line)
        if m:
            vars_dict[m.group(1)] = m.group(3)
    return vars_dict


def parse_pppoe_users(pppoe_conf_path: str) -> List[Dict[str, Any]]:
    """pppoe.conf を読み込み、ユーザー情報のリストを返す"""
    users: List[Dict[str, Any]] = []
    for line in _iter_conf_lines(pppoe_conf_path):
        parts = line.split(None, 4)
        if len(parts) >= 3:
            srv = parts[3].strip() if len(parts) >= 4 else "*"
            users.append({
                "username": parts[0].strip(),
                "password": parts[1].strip(),
                "ip": parts[2].strip(),
                "service_name": srv,
                "ac_name": srv,
                "note": parts[4].strip() if len(parts) >= 5 else "",
            })
    return users


def parse_static_ips(static_ip_conf_path: str) -> List[Dict[str, str]]:
    """map-e-static-ip.conf を読み込み、固定IP対応エントリのリストを返す"""
    entries: List[Dict[str, str]] = []
    for line in _iter_conf_lines(static_ip_conf_path):
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 2:
            raw_ip = parts[1]
            entries.append({
                "vlan": parts[0],
                "ip": "" if raw_ip == "-" else raw_ip,
                "note": parts[2] if len(parts) >= 3 else "",
            })
    return entries


def parse_ddns_conf(ddns_conf_path: str) -> Dict[str, Dict[str, str]]:
    """ddns.conf を読み込み、{識別キー(VLAN番号 or 小文字ユーザー名): {"v6": ..., "v4": ...}} を返す"""
    ddns_map: Dict[str, Dict[str, str]] = {}
    for line in _iter_conf_lines(ddns_conf_path):
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 2:
            raw_key = parts[0]
            v6 = parts[1] if len(parts) >= 2 else ""
            v4 = parts[2] if len(parts) >= 3 else ""
            key = str(int(raw_key)) if raw_key.isdigit() else raw_key.lower()
            ddns_map[key] = {
                "v6": "" if v6 == "-" else v6,
                "v4": "" if v4 == "-" else v4,
            }
    return ddns_map
