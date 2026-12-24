#!/usr/bin/env python3
# =============================================================================
# mape_tunnel_sync.py : MAP-E トンネル経路の事前一括登録 / 不要経路の自動削除
#   (mape-provisioning-server/mape_tunnel_sync.py -> /usr/local/sbin/mape-tunnel-sync)
#
# ■ 目的
#   YAMAHA RTX 等の「プロビジョニングサーバーへアクセスせず、内蔵ルールで自律的に
#   MAP-E トンネルを張る CE」は、mape-provisioning-server 経由の自動ルート注入
#   (mape_calc.setup_tunnel_route) が発火しない。そこで map-e.conf の VLAN 定義から
#   CE が使用する IPv4 / CE IPv6 を決定論的に算出し、BR カーネルへ事前登録する。
#
# ■ 使い方
#   mape_tunnel_sync.py              : 同期実行
#   mape_tunnel_sync.py --dry-run    : 実行予定のコマンドを表示するのみ
#   mape_tunnel_sync.py --flush      : mpe-common の全経路とデバイスを削除
# =============================================================================
import argparse
import ipaddress
import os
import re
import subprocess
import sys
import syslog

TUNNEL_DEV = "mpe-common"
# 事前登録経路の識別子 (ip route の proto 番号)。web-dashboard の自動削除対象外判定にも使用。
PRESEED_PROTO = "250"
INTERFACES_FILE_DEFAULT = "/etc/network/interfaces"

DRY_RUN = False
QUIET = False


def log(msg, level=syslog.LOG_INFO):
    if not QUIET:
        print(f"[mape-tunnel-sync] {msg}")
    if not DRY_RUN:
        syslog.syslog(level, msg)


def run(cmd):
    """読み取り系コマンドを実行して (rc, stdout) を返す"""
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode, r.stdout


def apply(cmd, desc=None):
    """変更系コマンドを実行する (--dry-run 時は表示のみ)"""
    line = " ".join(cmd)
    if DRY_RUN:
        print(f"[dry-run] {line}")
        return True
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log(f"FAILED: {line}: {r.stderr.strip()}", syslog.LOG_WARNING)
        return False
    if desc:
        log(desc)
    return True


def load_mape_calc():
    """設定値・計算ロジックの実装である mape_calc を読み込む"""
    here = os.path.dirname(os.path.realpath(__file__))
    calc_dir_env = os.environ.get("MAPE_CALC_DIR", "")
    calc_file_env = os.environ.get("MAPE_CALC", "")
    search_dirs = [
        calc_dir_env,
        os.path.dirname(calc_file_env) if calc_file_env else "",
        here,
        os.path.join(here, "..", "mape-provisioning-server"),
        "/usr/local/lib/mape-e",
    ]
    for d in search_dirs:
        if not d:
            continue
        calc_py = os.path.join(d, "mape_calc.py")
        env_py = os.path.join(d, "mape_env.py")
        if os.path.isfile(calc_py) and os.path.isfile(env_py):
            if d not in sys.path:
                sys.path.insert(0, d)
            import mape_calc as mc
            import mape_config
            static_path = mape_config.resolve_conf_path(
                "STATIC_IP_CONF", "map-e-static-ip.conf", "/etc/map-e-static-ip.conf"
            )
            mc.STATIC_IP_CONF_PATH = static_path
            mape_config.STATIC_IP_CONF_PATH = static_path
            return mc
    sys.exit("[mape-tunnel-sync] ERROR: mape_calc.py / mape_env.py not found (set MAPE_CALC_DIR)")


def psid_of(vlan, mc=None):
    """商用 OCN 1,008 ポート仕様の PSID (1..63)。mape_calc.calc_psid_from_vlan と同一式"""
    if mc is not None and hasattr(mc, "calc_psid_from_vlan"):
        return mc.calc_psid_from_vlan(vlan)
    return ((int(vlan) - 1) % 63) + 1


def mape_vlans(cfg):
    keys = (
        "SLAAC_DYN_VLANS", "PD_DYN_VLANS", "SLAAC_FIX_VLANS",
        "PD_FIX_VLANS", "HGW_DYN_VLANS", "HGW_FIX_VLANS",
    )
    vlans = set()
    for k in keys:
        vlans.update(int(v) for v in cfg.get(k, []))
    return vlans


# -----------------------------------------------------------------------------
# 1. VLAN インターフェースの IPv6 アドレス整合
# -----------------------------------------------------------------------------
def parse_interfaces_file(path):
    """/etc/network/interfaces から iface 名 -> {IPv6Interface} を取得する"""
    result = {}
    if not os.path.isfile(path):
        return None
    cur = None
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            m = re.match(r"^iface\s+(\S+)\s+inet6\s+(\S+)", line)
            if m:
                cur = m.group(1)
                result.setdefault(cur, set())
                continue
            if re.match(r"^(iface|auto|allow-|source|mapping)\b", line):
                cur = None
                continue
            m = re.match(r"^address\s+(\S+)", line)
            if m and cur:
                try:
                    result[cur].add(ipaddress.IPv6Interface(m.group(1)))
                except ValueError:
                    pass
    return result


def current_global_addrs(dev):
    rc, out = run(["ip", "-6", "-o", "addr", "show", "dev", dev, "scope", "global"])
    addrs = set()
    if rc == 0:
        for line in out.splitlines():
            m = re.search(r"\binet6\s+(\S+)", line)
            if m:
                try:
                    addrs.add(ipaddress.IPv6Interface(m.group(1)))
                except ValueError:
                    pass
    return addrs


def sync_vlan_addresses(active_vifs, interfaces_file):
    expected_map = parse_interfaces_file(interfaces_file)
    if expected_map is None:
        log(f"{interfaces_file} not found; skip address reconciliation", syslog.LOG_WARNING)
        return
    for vif in sorted(active_vifs):
        if run(["ip", "link", "show", vif])[0] != 0:
            log(f"{vif} does not exist (not yet brought up?)", syslog.LOG_WARNING)
            continue
        expected = expected_map.get(vif, set())
        current = current_global_addrs(vif)
        for a in sorted(current - expected, key=str):
            apply(
                ["ip", "-6", "addr", "del", str(a), "dev", vif],
                f"[ADDR-CLEANUP] removed stale address {a} from {vif}",
            )
        for a in sorted(expected - current, key=str):
            apply(
                ["ip", "-6", "addr", "add", str(a), "dev", vif],
                f"[ADDR-ADD] added address {a} to {vif}",
            )
        for a in sorted(expected, key=str):
            rc_r, out_r = run(["ip", "-6", "route", "show", str(a.network), "dev", vif])
            lines_r = [ln.strip() for ln in out_r.splitlines() if ln.strip()] if rc_r == 0 else []
            has_kernel_route = any("proto kernel" in ln for ln in lines_r)
            if not has_kernel_route:
                apply(
                    ["ip", "-6", "addr", "replace", str(a), "dev", vif],
                    f"[ROUTE-ENSURE] restored kernel subnet route {a.network} on {vif}",
                )
                rc_r, out_r = run(["ip", "-6", "route", "show", str(a.network), "dev", vif])
                lines_r = [ln.strip() for ln in out_r.splitlines() if ln.strip()] if rc_r == 0 else []
            for ln in lines_r:
                if "proto kernel" not in ln and "via " not in ln:
                    m_met = re.search(r"\bmetric\s+(\d+)\b", ln)
                    met_args = ["metric", m_met.group(1)] if m_met else []
                    apply(
                        ["ip", "-6", "route", "del", str(a.network), "dev", vif, *met_args],
                        f"[ROUTE-CLEANUP] removed duplicate subnet route {a.network} on {vif}",
                    )


# -----------------------------------------------------------------------------
# 2-3. 事前登録するトンネルの算出
# -----------------------------------------------------------------------------
def desired_tunnels(mc):
    """{ipv4: {"ce6":..., "vif":..., "desc":..., "psid":..., "plen":...}} を返す"""
    cfg = mc._CFG
    base = cfg["BASE_SUBNET"]
    access_if = mc.ACCESS_IF
    specs = []
    for v in cfg.get("SLAAC_DYN_VLANS", []):
        h3 = int(cfg["SLAAC_DYN_PREFIX_BASE"]) + v
        p = psid_of(v, mc)
        specs.append((v, "slaac_dyn", f"{base}:{h3}:{p:02x}00::", "SLAAC動的 RA/64", p))
    if cfg.get("PD_DYN_PREFIX_BASE"):
        for v in cfg.get("PD_DYN_VLANS", []):
            h3 = int(cfg["PD_DYN_PREFIX_BASE"]) + v
            p = psid_of(v, mc)
            specs.append((v, "pd_dyn", f"{base}:{h3}:{p:02x}00::", "PD動的 PD/56", p))
    if cfg.get("SLAAC_FIX_PREFIX_BASE"):
        for v in cfg.get("SLAAC_FIX_VLANS", []):
            if mc.load_static_map(mc.STATIC_IP_CONF_PATH, v):
                h3 = int(cfg["SLAAC_FIX_PREFIX_BASE"]) + v
                specs.append((v, "slaac_fix", f"{base}:{h3}::", "SLAAC固定 RA/64", 0))
    if cfg.get("PD_FIX_PREFIX_BASE"):
        for v in cfg.get("PD_FIX_VLANS", []):
            if mc.load_static_map(mc.STATIC_IP_CONF_PATH, v):
                h3 = int(cfg["PD_FIX_PREFIX_BASE"]) + v
                specs.append((v, "pd_fix", f"{base}:{h3}::", "PD固定 PD/56", 0))
    if cfg.get("HGW_DYN_PREFIX_BASE"):
        for v in cfg.get("HGW_DYN_VLANS", []):
            h3 = int(cfg["HGW_DYN_PREFIX_BASE"]) + v
            p = psid_of(v, mc)
            specs.append((v, "hgw_dyn", f"{base}:{h3}:{p:02x}00::", "HGW動的 RA/64", p))
            specs.append((v, "hgw_dyn", f"{base}:{h3}:{p:02x}10::", "HGW動的 PD/60", p))
    if cfg.get("HGW_FIX_PREFIX_BASE"):
        for v in cfg.get("HGW_FIX_VLANS", []):
            if mc.load_static_map(mc.STATIC_IP_CONF_PATH, v):
                h3 = int(cfg["HGW_FIX_PREFIX_BASE"]) + v
                specs.append((v, "hgw_fix", f"{base}:{h3}::", "HGW固定 RA/64", 0))
                specs.append((v, "hgw_fix", f"{base}:{h3}:10::", "HGW固定 PD/60", 0))

    result = {}
    for vlan, seg, prefix, desc, cur_psid in specs:
        try:
            vif = f"{access_if}.{vlan}"
            v4, plen, is_slaac = mc._compute_target_v4("00:00:00:00:00:00", prefix, seg, dev=vif)[:3]
            ce6 = mc.convert_to_data_ipv6(prefix, str(v4), target_psid=cur_psid, is_slaac=is_slaac)
        except Exception as e:
            log(f"calc failed for VLAN {vlan} ({prefix}): {e}", syslog.LOG_WARNING)
            continue
        v4 = str(v4)
        plen_str = str(plen)
        if v4 in result and result[v4]["ce6"] != ce6:
            log(f"conflict: {v4} -> {result[v4]['ce6']} / {ce6} (VLAN {vlan}); keep first", syslog.LOG_WARNING)
            continue
        result.setdefault(v4, {"ce6": ce6, "vif": vif, "desc": f"VLAN {vlan} {desc}", "psid": cur_psid, "plen": plen_str})
    return result


# -----------------------------------------------------------------------------
# 既存トンネル経路の取得
# -----------------------------------------------------------------------------
def current_tunnel_routes():
    rc, out = run(["ip", "route", "show", "table", "all", "dev", TUNNEL_DEV])
    routes = []
    if rc != 0:
        return routes
    for line in out.splitlines():
        m = re.search(r"^(\S+)\s+encap ip6.*?\bdst\s+([0-9a-fA-F:]+)", line.strip())
        if not m:
            continue
        dst = m.group(1)
        v4 = dst.split("/")[0]
        m_tbl = re.search(r"\btable\s+(\d+)\b", line)
        tbl_id = int(m_tbl.group(1)) if m_tbl else 254  # 254 is main table
        routes.append({
            "dst": dst,
            "v4": v4,
            "plen": dst.split("/")[1] if "/" in dst else "32",
            "ce6": ipaddress.IPv6Address(m.group(2)).compressed,
            "table": tbl_id,
            "preseed": bool(re.search(rf"\bproto\s+{PRESEED_PROTO}\b", line)),
        })
    return routes


def egress_dev_of(ipv6):
    rc, out = run(["ip", "-6", "route", "get", ipv6])
    if rc != 0:
        return None
    m = re.search(r"\bdev\s+(\S+)", out)
    return m.group(1) if m else None


def ensure_tunnel_dev():
    if run(["ip", "link", "show", TUNNEL_DEV])[0] != 0:
        apply(
            ["ip", "link", "add", TUNNEL_DEV, "type", "ip6tnl", "mode", "any", "external"],
            f"[TUNNEL-CREATE] created {TUNNEL_DEV}",
        )
    apply(["ip", "link", "set", TUNNEL_DEV, "mtu", "1460", "up"])


def remove_tunnel_dev():
    if run(["ip", "link", "show", TUNNEL_DEV])[0] == 0:
        apply(["ip", "link", "del", TUNNEL_DEV], f"[TUNNEL-DELETE] deleted {TUNNEL_DEV}")


def del_route(r, reason):
    tbl_arg = ["table", str(r["table"])] if r.get("table") and r["table"] != 254 else []
    apply(
        ["ip", "route", "del", r["dst"], "dev", TUNNEL_DEV, *tbl_arg],
        f"[TUNNEL-CLEANUP] deleted {r['dst']} (table {r.get('table', 'main')}) -> {r['ce6']} ({reason})",
    )


# -----------------------------------------------------------------------------
# 5. 近隣エントリの整理
# -----------------------------------------------------------------------------
def cleanup_neighbors(active_vifs, keep_ce6, access_if):
    rc, out = run(["ip", "-6", "neigh", "show"])
    if rc != 0:
        return
    prefix = f"{access_if}."
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3 or "dev" not in parts:
            continue
        addr = parts[0]
        dev = parts[parts.index("dev") + 1]
        if not dev.startswith(prefix):
            continue
        if addr.lower().startswith("fe80"):
            continue
        try:
            addr_c = ipaddress.IPv6Address(addr).compressed
        except ValueError:
            continue
        if "PERMANENT" in parts and (dev not in active_vifs or addr_c not in keep_ce6):
            apply(
                ["ip", "-6", "neigh", "del", addr, "dev", dev],
                f"[NEIGH-CLEANUP] deleted stale permanent neigh {addr} dev {dev}",
            )


def _replace_preseed_route(dst_cidr, ce6, desc, mc, table=None):
    """事前登録トンネル経路 (proto 250) を main または指定 PBR テーブルへ投入する"""
    tbl_args = ["table", str(table)] if table is not None else []
    tbl_label = f" (table {table})" if table is not None else ""
    tag = "TUNNEL-PRESEED-PBR" if table is not None else "TUNNEL-PRESEED"
    apply(
        [
            "ip", "route", "replace", dst_cidr, "dev", TUNNEL_DEV,
            *tbl_args,
            "proto", PRESEED_PROTO, "src", mc.BR_IPV4_ADDR,
            "encap", "ip6", "src", mc.BR_IPV6, "dst", ce6,
        ],
        f"[{tag}] {dst_cidr}{tbl_label} -> {ce6} ({desc})",
    )


def _sync_preseed_routes(desired, existing, mc):
    """算出された事前登録トンネルを PBR テーブルおよび main テーブルへ同期登録する"""
    for v4, d in sorted(desired.items()):
        psid = d.get("psid", 0)
        plen = d.get("plen", "32")
        dst_cidr = f"{v4}/{plen}"
        pbr_tbl = (300 + psid) if psid and 1 <= psid <= 63 else None

        if pbr_tbl:
            cur_pbr = existing.get((v4, plen, pbr_tbl))
            if cur_pbr and cur_pbr["ce6"] == d["ce6"] and cur_pbr["preseed"]:
                log(f"[TUNNEL-PBR-OK] {dst_cidr} (table {pbr_tbl}) -> {d['ce6']} ({d['desc']})")
            else:
                _replace_preseed_route(dst_cidr, d["ce6"], d["desc"], mc, table=pbr_tbl)

        cur_main = existing.get((v4, plen, 254))
        if cur_main and cur_main["ce6"] == d["ce6"] and cur_main["preseed"]:
            log(f"[TUNNEL-OK] {dst_cidr} -> {d['ce6']} ({d['desc']})")
        else:
            _replace_preseed_route(dst_cidr, d["ce6"], d["desc"], mc)

        egress = egress_dev_of(d["ce6"])
        if not DRY_RUN and egress != d["vif"]:
            log(f"WARNING: CE IPv6 {d['ce6']} resolves to dev {egress}, expected {d['vif']}", syslog.LOG_WARNING)


def _cleanup_obsolete_routes(desired, active_vifs):
    """不要になった事前登録経路および到達不能な動的登録経路を削除する"""
    for r in current_tunnel_routes():
        if r["preseed"]:
            tbl = r.get("table", 254)
            d_ent = desired.get(r["v4"])
            expected_plen = d_ent.get("plen", "32") if d_ent else None
            is_valid_pbr = False
            if 301 <= tbl <= 363:
                expected_psid = tbl - 300
                is_valid_pbr = bool(d_ent and d_ent.get("psid") == expected_psid and r["plen"] == expected_plen)
            is_valid_main = bool(tbl == 254 and d_ent and r["plen"] == expected_plen)

            if not (is_valid_pbr or is_valid_main):
                del_route(r, f"no longer derived from current VLAN config (table {tbl})")
            continue
        egress = egress_dev_of(r["ce6"])
        if egress not in active_vifs:
            del_route(r, f"CE IPv6 unreachable via active MAP-E VLAN (dev={egress})")


def main():
    global DRY_RUN, QUIET
    ap = argparse.ArgumentParser(description="MAP-E トンネル経路の事前一括登録 / 不要経路の削除")
    ap.add_argument("--dry-run", action="store_true", help="変更コマンドを表示のみ")
    ap.add_argument("--flush", action="store_true", help="mpe-common の全経路とデバイスを削除")
    ap.add_argument("--quiet", action="store_true", help="標準出力へのログを抑止")
    ap.add_argument(
        "--interfaces",
        default=INTERFACES_FILE_DEFAULT,
        help=f"VLAN アドレス整合に使う interfaces ファイル (既定: {INTERFACES_FILE_DEFAULT})",
    )
    ap.add_argument("--no-addr-sync", action="store_true", help="VLAN アドレス整合を行わない")
    args = ap.parse_args()
    DRY_RUN, QUIET = args.dry_run, args.quiet

    if os.geteuid() != 0 and not DRY_RUN:
        sys.exit("[mape-tunnel-sync] ERROR: root 権限が必要です (sudo で実行してください)")

    syslog.openlog("mape-tunnel-sync", syslog.LOG_PID, syslog.LOG_LOCAL0)

    mc = load_mape_calc()
    access_if = mc.ACCESS_IF

    if args.flush:
        for r in current_tunnel_routes():
            del_route(r, "flush")
        remove_tunnel_dev()
        cleanup_neighbors(set(), set(), access_if)
        return 0

    vlans = mape_vlans(mc._CFG)
    active_vifs = {f"{access_if}.{v}" for v in vlans}

    # 1. VLAN インターフェースのアドレス整合 (旧 VLAN 割当の残骸を除去)
    if not args.no_addr_sync:
        sync_vlan_addresses(active_vifs, args.interfaces)

    # MAP-E VLAN が 1 つも無い場合はトンネルごと撤去
    if not vlans:
        log("no MAP-E VLAN configured: removing all tunnel routes and device")
        for r in current_tunnel_routes():
            del_route(r, "no MAP-E VLAN")
        remove_tunnel_dev()
        cleanup_neighbors(active_vifs, set(), access_if)
        return 0

    # 2. トンネルデバイスおよび PBR・nftables の準備
    ensure_tunnel_dev()
    if hasattr(mc, "ensure_mape_pbr_and_nft"):
        try:
            mc.ensure_mape_pbr_and_nft()
        except Exception as e:
            log(f"ensure_mape_pbr_and_nft failed: {e}", syslog.LOG_WARNING)

    # 3. 事前登録
    desired = desired_tunnels(mc)
    existing_all = current_tunnel_routes()
    existing = {(r["v4"], r["plen"], r.get("table", 254)): r for r in existing_all}
    _sync_preseed_routes(desired, existing, mc)

    # 4. 不要経路の削除
    _cleanup_obsolete_routes(desired, active_vifs)

    # 5. 近隣エントリの整理
    keep_ce6 = {r["ce6"] for r in current_tunnel_routes()}
    if DRY_RUN:
        keep_ce6 |= {d["ce6"] for d in desired.values()}
    cleanup_neighbors(active_vifs, keep_ce6, access_if)
    return 0


if __name__ == "__main__":
    sys.exit(main())
