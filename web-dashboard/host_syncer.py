# web-dashboard/host_syncer.py
"""
ホスト側ネットワーク・VRF・システム設定同期モジュール。
system/interfaces の解析、ホスト VLAN / dummy デバイス同期、
mape-tunnel-sync 実行、/etc 配下への永続設定反映を担当する。
"""

import ipaddress
import os
import re
from typing import Any, Dict, List, Optional

from constants import WORKSPACE_DIR
from utils import run_cmd


def parse_system_interfaces(interfaces_path: str) -> Dict[str, Any]:
    """gen_system_mod.pl が生成した system/interfaces から VLAN / dummy 定義を抽出する"""
    vlans: Dict[str, Dict[str, Any]] = {}
    dummies: Dict[str, Dict[str, Any]] = {}
    stanza_v6_addrs: Dict[str, List[str]] = {}
    if not os.path.isfile(interfaces_path):
        return {"vlans": vlans, "dummies": dummies}

    cur_iface: Optional[str] = None
    with open(interfaces_path, "r", encoding="utf-8", errors="ignore") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            m_iface = re.match(r"^iface\s+(\S+)\s+\S+\s+\S+", line)
            if m_iface:
                cur_iface = m_iface.group(1)
                continue

            if cur_iface:
                m_addr = re.match(r"^address\s+(\S+)", line)
                if m_addr and ":" in m_addr.group(1):
                    addr = m_addr.group(1)
                    addrs = stanza_v6_addrs.setdefault(cur_iface, [])
                    if addr not in addrs:
                        addrs.append(addr)
                    continue

            m_vlan = re.match(
                r"^pre-up\s+ip\s+link\s+add\s+link\s+(\S+)\s+name\s+(\S+)\s+type\s+vlan\s+id\s+(\d+)",
                line,
            )
            if m_vlan:
                parent, vif, vid = m_vlan.group(1), m_vlan.group(2), int(m_vlan.group(3))
                vlans.setdefault(vif, {"parent": parent, "vid": vid, "ipv6_addrs": []})
                continue

            m_dummy = re.match(r"^pre-up\s+ip\s+link\s+add\s+(\S+)\s+type\s+dummy", line)
            if m_dummy:
                dname = m_dummy.group(1)
                dummies.setdefault(dname, {"ipv4_addrs": [], "ipv6_addrs": [], "sysctls": []})
                continue

            m_v6_add = re.match(r"^post-up\s+ip\s+-6\s+addr\s+add\s+(\S+)\s+dev\s+(\S+)", line)
            if m_v6_add:
                addr, dname = m_v6_add.group(1), m_v6_add.group(2)
                entry = dummies.setdefault(dname, {"ipv4_addrs": [], "ipv6_addrs": [], "sysctls": []})
                if addr not in entry["ipv6_addrs"]:
                    entry["ipv6_addrs"].append(addr)
                continue

            m_v4_add = re.match(r"^post-up\s+ip(?:\s+-4)?\s+addr\s+add\s+(\S+)\s+dev\s+(\S+)", line)
            if m_v4_add:
                addr, dname = m_v4_add.group(1), m_v4_add.group(2)
                entry = dummies.setdefault(dname, {"ipv4_addrs": [], "ipv6_addrs": [], "sysctls": []})
                if addr not in entry["ipv4_addrs"]:
                    entry["ipv4_addrs"].append(addr)
                continue

            m_sysctl = re.match(r"^post-up\s+sysctl\s+-w\s+(\S+)", line)
            if m_sysctl and cur_iface in dummies:
                kv = m_sysctl.group(1)
                if kv not in dummies[cur_iface]["sysctls"]:
                    dummies[cur_iface]["sysctls"].append(kv)

    for vif, info in vlans.items():
        info["ipv6_addrs"] = stanza_v6_addrs.get(vif, [])

    return {"vlans": vlans, "dummies": dummies}


def _sync_interface_addrs(dev: str, expected_addrs: List[str], family: int) -> None:
    """指定デバイスのグローバル IPv4/IPv6 アドレスを差分ベースで同期する (flush による経路巻き添え削除を防止)"""
    if family == 4:
        flag = "-4"
        pattern = r"\binet\s+(\S+)"
        iface_cls = ipaddress.IPv4Interface
    else:
        flag = "-6"
        pattern = r"\binet6\s+(\S+)"
        iface_cls = ipaddress.IPv6Interface

    expected = {iface_cls(a) for a in expected_addrs}
    ret, out, _ = run_cmd(["ip", flag, "-o", "addr", "show", "dev", dev, "scope", "global"], privileged=True)
    current = set()
    if ret == 0:
        for ln in out.splitlines():
            m = re.search(pattern, ln)
            if m:
                try:
                    current.add(iface_cls(m.group(1)))
                except ValueError:
                    pass
    for stale in current - expected:
        run_cmd(["ip", flag, "addr", "del", str(stale), "dev", dev], privileged=True)
    for addr in expected - current:
        run_cmd(["ip", flag, "addr", "replace", str(addr), "dev", dev], privileged=True)


def sync_host_vlan_interfaces(staging: Dict[str, Any], logs: List[str]) -> None:
    """生成済みの system/interfaces を正としてホスト上の VLAN サブIF・dummy デバイスを同期する"""
    lowlayer = staging.get("low_layer", {})
    access_if = lowlayer.get("ACCESS_IF", "eth1").strip() or "eth1"
    interfaces_path = os.path.join(WORKSPACE_DIR, "system", "interfaces")
    parsed = parse_system_interfaces(interfaces_path)
    vlans = parsed["vlans"]
    dummies = parsed["dummies"]

    ret, _, _ = run_cmd(["ip", "link", "show", access_if], privileged=True)
    if ret == 0:
        run_cmd(["ip", "link", "set", "dev", access_if, "up"], privileged=True)
        run_cmd(["ethtool", "-K", access_if, "rxvlan", "off"], privileged=True)
        active_vlan_set = {info["vid"] for info in vlans.values() if info["parent"] == access_if}

        # 1. 不要な既存 VLAN インターフェースの自動削除
        ret_links, out_links, _ = run_cmd(["ip", "-o", "link", "show"], privileged=True)
        if ret_links == 0:
            pattern = re.compile(r"^[0-9]+:\s+(" + re.escape(access_if) + r"\.(\d+))(@\S+)?:")
            for line in out_links.splitlines():
                m = pattern.match(line.strip())
                if m and int(m.group(2)) not in active_vlan_set:
                    dev_name = m.group(1)
                    del_ret, _, del_err = run_cmd(["ip", "link", "del", "dev", dev_name], privileged=True)
                    if del_ret == 0:
                        logs.append(f"不要なホストVLANを削除しました: {dev_name}")
                    else:
                        logs.append(f"[WARN] 不要VLAN {dev_name} 削除失敗: {del_err.strip()}")

        # 2. system/interfaces に定義された VLAN インターフェースの作成・設定
        for vif, info in sorted(vlans.items(), key=lambda kv: kv[1]["vid"]):
            vid = info["vid"]
            if run_cmd(["ip", "link", "show", vif], privileged=True)[0] != 0:
                ret_add, _, err_add = run_cmd(
                    ["ip", "link", "add", "link", info["parent"], "name", vif, "type", "vlan", "id", str(vid)],
                    privileged=True,
                )
                if ret_add == 0:
                    logs.append(f"ホストVLAN作成: {vif} (VLAN ID: {vid})")
                else:
                    logs.append(f"[WARN] {vif} 作成失敗: {err_add.strip()}")

            run_cmd(["ip", "link", "set", "dev", vif, "up"], privileged=True)
            sysctl_vif = vif.replace(".", "/")
            run_cmd(["sysctl", "-w", f"net.ipv6.conf.{sysctl_vif}.disable_ipv6=0"], privileged=True)
            run_cmd(["sysctl", "-w", f"net.ipv6.conf.{sysctl_vif}.accept_ra=0"], privileged=True)
            run_cmd(["sysctl", "-w", f"net.ipv6.conf.{sysctl_vif}.autoconf=0"], privileged=True)

            target_v6 = info["ipv6_addrs"]
            if target_v6:
                for addr in target_v6:
                    run_cmd(["ip", "-6", "addr", "replace", addr, "dev", vif], privileged=True)
            else:
                run_cmd(["ip", "-6", "addr", "flush", "dev", vif, "scope", "global"], privileged=True)
    else:
        logs.append(f"[WARN] 親インターフェース '{access_if}' が見つかりません。ホストVLAN同期をスキップします。")

    # 3. dummy デバイス (dummy0 / dummy1 等) の同期 (addr flush による src 付きトンネル経路の巻き添え削除を防止)
    for dname, dinfo in dummies.items():
        if run_cmd(["ip", "link", "show", dname], privileged=True)[0] != 0:
            run_cmd(["ip", "link", "add", dname, "type", "dummy"], privileged=True)
        run_cmd(["ip", "link", "set", "dev", dname, "up"], privileged=True)
        for kv in dinfo["sysctls"]:
            run_cmd(["sysctl", "-w", kv], privileged=True)

        _sync_interface_addrs(dname, dinfo["ipv4_addrs"], 4)
        _sync_interface_addrs(dname, dinfo["ipv6_addrs"], 6)


def run_mape_tunnel_sync(workspace_dir: str, logs: Optional[List[str]] = None) -> bool:
    """mape_env.py / mape_tunnel_sync.py を用いて MAP-E 事前登録トンネル経路 (proto 250) を同期する"""
    mape_dir = os.path.join(workspace_dir, "mape-provisioning-server")
    mape_env_src = os.path.join(mape_dir, "mape_env.py")
    tunnel_sync_src = os.path.join(mape_dir, "mape_tunnel_sync.py")
    static_ip_conf = os.path.join(workspace_dir, "map-e-static-ip.conf")
    if not (os.path.isfile(mape_env_src) and os.path.isfile(tunnel_sync_src)):
        return False
    ret_t, out_t, err_t = run_cmd(
        [
            "env",
            f"MAPE_CALC_DIR={mape_dir}",
            f"STATIC_IP_CONF={static_ip_conf}",
            "PYTHONDONTWRITEBYTECODE=1",
            "python3",
            tunnel_sync_src,
        ],
        timeout=20,
        cwd=workspace_dir,
        privileged=True,
    )
    if logs is not None:
        if ret_t == 0:
            logs.append("✔ MAP-E トンネル経路を同期しました (mape_tunnel_sync)")
        else:
            logs.append(f"[WARN] mape_tunnel_sync の実行に失敗しました: {(err_t or out_t).strip()}")
    return ret_t == 0


def install_system_configs(workspace_dir: str, logs: List[str]) -> bool:
    """生成された system/* 設定ファイルをホストの /etc へ反映し、sysctl / VRF 同期を実行する"""
    all_ok = True
    for source, target in (
        (os.path.join(workspace_dir, "system", "interfaces"), "/etc/network/interfaces"),
        (os.path.join(workspace_dir, "system", "99-network-routing.conf"), "/etc/sysctl.d/99-network-routing.conf"),
        (os.path.join(workspace_dir, "system", "kea-tmpfiles.conf"), "/etc/tmpfiles.d/kea.conf"),
    ):
        ret_i, _, err_i = run_cmd(
            ["install", "-D", "-o", "root", "-g", "root", "-m", "644", source, target],
            privileged=True,
        )
        if ret_i == 0:
            logs.append(f"✔ 永続設定を更新しました: {target}")
        else:
            logs.append(f"✕ 永続設定の更新に失敗しました: {target}: {err_i.strip()}")
            all_ok = False

    run_cmd(["sysctl", "-p", "/etc/sysctl.d/99-network-routing.conf"], privileged=True)
    run_cmd(["mkdir", "-p", "/run/kea"], privileged=True)
    run_cmd(["chmod", "750", "/run/kea"], privileged=True)

    vrf_script = os.path.join(workspace_dir, "system", "vrf-setup.sh")
    if os.path.isfile(vrf_script):
        run_cmd(["modprobe", "vrf"], privileged=True)
        ret_v, out_v, err_v = run_cmd(["sh", vrf_script], privileged=True)
        if ret_v == 0:
            logs.append("✔ VRF デバイスを同期しました (system/vrf-setup.sh)")
            if out_v.strip():
                logs.append(out_v.strip())
        else:
            logs.append(f"[WARN] vrf-setup.sh の実行に失敗しました: {err_v.strip()}")

    return all_ok
