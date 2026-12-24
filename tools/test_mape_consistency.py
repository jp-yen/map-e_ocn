#!/usr/bin/env python3
"""
Perl (MapeCommon.pm) / Python (mape_calc.py) / JS (mape-calc-core.js)
3言語間の MAP-E 計算結果整合性テスト。

副作用 (BIND9 nsupdate / ip route 変更) は一切発生させない。
"""

import ipaddress
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MAPE_DIR = os.path.join(REPO_ROOT, "mape-provisioning-server")
DASHBOARD_DIR = os.path.join(REPO_ROOT, "web-dashboard")
JS_CORE_PATH = os.path.join(DASHBOARD_DIR, "static", "js", "mape-calc-core.js")

sys.path.insert(0, MAPE_DIR)
sys.path.insert(0, DASHBOARD_DIR)

import mape_calc  # noqa: E402
import mape_env  # noqa: E402
from config_app import calc_br_ipv6 as dash_calc_br_ipv6  # noqa: E402


def run_perl_eval(code: str) -> str:
    res = subprocess.run(
        ["perl", "-I" + os.path.join(REPO_ROOT, "generator"), "-MMapeCommon", "-e", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def run_node_cases(payload: dict) -> dict:
    js_script = r"""
const fs = require("fs");
const core = require(process.argv[1]);
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const brIpv6 = core.calcBrIpv6(input.brPrefix, input.brIpv4Addr);
const cases = input.cases.map((c) => {
  const psid = c.isDyn ? core.calcPsidFromVlan(c.vlan) : 0;
  const bmrV4 = c.isDyn ? core.calcBmrRuleV4Prefix(input.poolNet, c.vlan) : "";
  const vlanHextetStr = String(parseInt(c.baseStr, 10) + c.vlan);
  const v4 = c.isDyn
    ? core.calcDynamicIpv4(input.poolNet, c.vlan, parseInt(vlanHextetStr, 16), psid)
    : core.parseStaticIpv4Input(c.staticIp).ipv4Prefix;
  const ceIpv6 = core.convertToDataIpv6(c.prefix, v4, psid);
  return { id: c.id, psid, bmrV4, v4, ceIpv6 };
});
process.stdout.write(JSON.stringify({ brIpv6, cases }));
"""
    res = subprocess.run(
        ["node", "-e", js_script, JS_CORE_PATH],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


def main() -> int:
    # DDNS 副作用を防ぐためテスト内では update_ddns を no-op 化
    mape_calc.update_ddns = lambda *args, **kwargs: False

    # 1. Perl 側から設定・静的IP・calc_br_ipv6 / calc_vlan_prefix を取得
    perl_script = r"""
use JSON::PP qw(encode_json);
MapeCommon::check_config("map-e.conf");
my $sc = MapeCommon::resolve_static_ip_conf("generator");
my %st = defined($sc) ? MapeCommon::load_static_ips($sc) : ();
my $br6 = MapeCommon::calc_br_ipv6(
    br_ipv6      => $ENV{BR_IPV6},
    br_prefix    => $ENV{BR_PREFIX},
    br_ipv4_addr => $ENV{BR_IPV4_ADDR},
);
my @specs = (
    ["slaac_dyn", $ENV{SLAAC_DYN_PREFIX_BASE},       $ENV{SLAAC_DYN_VLANS}, 1],
    ["pd_dyn",    $ENV{PD_DYN_PREFIX_BASE},             $ENV{PD_DYN_VLANS},    1],
    ["slaac_fix", $ENV{SLAAC_FIX_PREFIX_BASE}, $ENV{SLAAC_FIX_VLANS}, 0],
    ["pd_fix",    $ENV{PD_FIX_PREFIX_BASE},         $ENV{PD_FIX_VLANS},    0],
    ["hgw_dyn",   $ENV{HGW_DYN_PREFIX_BASE},         $ENV{HGW_DYN_VLANS},       1],
    ["hgw_fix",   $ENV{HGW_FIX_PREFIX_BASE},     $ENV{HGW_FIX_VLANS},   0],
);
my @out_cases;
for my $s (@specs) {
    my ($seg, $base, $vlist, $is_dyn) = @$s;
    my @vlans = MapeCommon::parse_vlan_list($vlist);
    # 動的セグメントは設定外VLANも含め複数テストして境界を確認
    if ($is_dyn && !@vlans) {
        @vlans = (1, 21, 63);
    }
    for my $v (@vlans) {
        if (!$is_dyn && !exists $st{$v}) {
            next;
        }
        my $vpfx = MapeCommon::calc_vlan_prefix($ENV{BASE_SUBNET}, $base, $v);
        my $static_ip = exists($st{$v}) ? "$st{$v}{ip}/$st{$v}{mask}" : "";
        push @out_cases, {
            id        => "$seg:$v",
            seg       => $seg,
            vlan      => int($v),
            baseStr   => "$base",
            isDyn     => $is_dyn ? JSON::PP::true : JSON::PP::false,
            vlanPfx   => $vpfx,
            staticIp  => $static_ip,
        };
    }
}
print encode_json({
    brPrefix   => $ENV{BR_PREFIX},
    brIpv4Addr => $ENV{BR_IPV4_ADDR},
    brIpv6     => $br6,
    poolNet    => $ENV{MAPE_DYN_IPV4_POOL},
    accessIf   => $ENV{ACCESS_IF},
    cases      => \@out_cases,
});
"""
    perl_data = json.loads(run_perl_eval(perl_script))
    errors = []

    # 2. BR IPv6 の3言語一致確認
    perl_br6 = str(ipaddress.IPv6Address(perl_data["brIpv6"]).compressed)
    py_env_br6 = str(ipaddress.IPv6Address(mape_env.BR_IPV6).compressed)
    dash_br6 = str(ipaddress.IPv6Address(dash_calc_br_ipv6(perl_data["brPrefix"], perl_data["brIpv4Addr"])).compressed)

    js_cases = []
    for c in perl_data["cases"]:
        vlan = c["vlan"]
        psid = (((vlan - 1) % 63) + 1) if c["isDyn"] else 0
        if c["isDyn"]:
            prefix = f"{c['vlanPfx']}:{psid:02x}00::"
        else:
            prefix = f"{c['vlanPfx']}::"
        js_cases.append({**c, "prefix": prefix})

    js_data = run_node_cases({
        "brPrefix": perl_data["brPrefix"],
        "brIpv4Addr": perl_data["brIpv4Addr"],
        "poolNet": perl_data["poolNet"],
        "cases": js_cases,
    })
    js_br6 = str(ipaddress.IPv6Address(js_data["brIpv6"]).compressed)

    if not (perl_br6 == py_env_br6 == dash_br6 == js_br6):
        errors.append(
            f"BR_IPV6 mismatch: perl={perl_br6}, mape_env={py_env_br6}, "
            f"config_app={dash_br6}, js={js_br6}"
        )

    js_by_id = {x["id"]: x for x in js_data["cases"]}
    access_if = perl_data["accessIf"]
    checked = 0

    for c in js_cases:
        cid = c["id"]
        vlan = c["vlan"]
        prefix = c["prefix"]
        dev = f"{access_if}.{vlan}"

        # Python calc_map_e_params (mape_calc.py)
        py_res = mape_calc.calc_map_e_params(prefix, dev=dev)
        py_v4, py_ce6, py_seg, py_psid = py_res[0], str(ipaddress.IPv6Address(py_res[1]).compressed), py_res[2], py_res[3]

        js_res = js_by_id[cid]
        js_v4 = js_res["v4"]
        js_ce6 = str(ipaddress.IPv6Address(js_res["ceIpv6"]).compressed)
        js_psid = js_res["psid"]

        if py_seg != c["seg"]:
            errors.append(f"[{cid}] segment mismatch: expected={c['seg']} py={py_seg}")
        if py_psid != js_psid:
            errors.append(f"[{cid}] PSID mismatch: py={py_psid} js={js_psid}")
        if c["isDyn"]:
            py_bmr = str(mape_calc.calc_bmr_rule_v4_net(vlan).network_address)
            if py_bmr != js_res["bmrV4"]:
                errors.append(f"[{cid}] BMR Rule IPv4 mismatch: py={py_bmr} js={js_res['bmrV4']}")
        if py_v4 != js_v4:
            errors.append(f"[{cid}] IPv4 mismatch: py={py_v4} js={js_v4}")
        if py_ce6 != js_ce6:
            errors.append(f"[{cid}] CE IPv6 mismatch: py={py_ce6} js={js_ce6}")

        checked += 1

    if errors:
        print(f"FAILED ({len(errors)} mismatches across {checked} cases):")
        for e in errors:
            print(f"  - {e}")
        return 1

    modes_covered = sorted({c["seg"] for c in js_cases})
    print(f"OK: BR_IPV6={perl_br6}, {checked} cases across {len(modes_covered)} modes ({', '.join(modes_covered)}) matched across Perl/Python/JS.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
