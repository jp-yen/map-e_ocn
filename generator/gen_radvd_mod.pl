#!/usr/bin/perl
# generator/gen_radvd_mod.pl
use strict;
use warnings;
use File::Basename;
use FindBin qw($RealBin);
use lib $RealBin;
use MapeCommon qw(calc_vlan_prefix build_vlan_segments check_config);

sub generate_radvd {
    my ($c) = @_;

    my $access_if           = $c->{access_if};
    my $base_subnet         = $c->{base_subnet};
    my $slaac_dyn_prefix_base       = $c->{slaac_dyn_prefix_base};
    my $slaac_fix_prefix_base = $c->{slaac_fix_prefix_base};
    my $slaac_dyn_vlans     = $c->{slaac_dyn_vlans};
    my $pd_dyn_vlans        = $c->{pd_dyn_vlans};
    my $slaac_fix_vlans     = $c->{slaac_fix_vlans};
    my $pd_fix_vlans        = $c->{pd_fix_vlans};
    my $hgw_dyn_vlans           = $c->{hgw_dyn_vlans};
    my $hgw_dyn_prefix_base         = $c->{hgw_dyn_prefix_base};
    my $hgw_fix_vlans       = $c->{hgw_fix_vlans};
    my $hgw_fix_prefix_base     = $c->{hgw_fix_prefix_base};
    my $mape_dns_ip         = $c->{mape_dns_ip};
    my $domain              = $c->{domain};

    print "# =============================================================================\n";
    print "# /etc/radvd.conf (Generated via gen_radvd_mod.pl)\n";
    print "# =============================================================================\n\n";

    foreach my $seg (build_vlan_segments([
        { vlans => $slaac_dyn_vlans, type => 'slaac',     base => $slaac_dyn_prefix_base },
        { vlans => $pd_dyn_vlans,    type => 'pd',        base => undef },
        { vlans => $slaac_fix_vlans, type => 'slaac_fix', base => $slaac_fix_prefix_base },
        { vlans => $pd_fix_vlans,    type => 'pd',        base => undef },
    ])) {
        my $vlan = $seg->{v};
        my $vif = "$access_if.$vlan";
        my $prefix = ($seg->{t} eq 'slaac' || $seg->{t} eq 'slaac_fix')
            ? calc_vlan_prefix($base_subnet, $seg->{b}, $vlan)
            : undef;
        my $is_fix = ($seg->{t} eq 'slaac_fix');
        _print_radvd_block($vif, $prefix, $mape_dns_ip, $domain, $vlan, $is_fix);
    }

    # HGW配下模擬 動的 VLAN: RA /64 + AdvManagedFlag on (DHCPv6-PD /60 併用)
    if ($hgw_dyn_prefix_base) {
        foreach my $seg (build_vlan_segments([
            { vlans => $hgw_dyn_vlans, type => 'hgw', base => $hgw_dyn_prefix_base },
        ])) {
            my $vlan = $seg->{v};
            my $vif = "$access_if.$vlan";
            my $prefix = calc_vlan_prefix($base_subnet, $seg->{b}, $vlan);
            _print_radvd_hgw_block($vif, $prefix, $mape_dns_ip, $domain, $vlan, 0);
        }
    }

    # HGW配下模擬 固定IPv4 VLAN: RA /64 + AdvManagedFlag on (DHCPv6-PD /60 + 固定IPv4)
    if ($hgw_fix_prefix_base) {
        foreach my $seg (build_vlan_segments([
            { vlans => $hgw_fix_vlans, type => 'hgw_fix', base => $hgw_fix_prefix_base },
        ])) {
            my $vlan = $seg->{v};
            my $vif = "$access_if.$vlan";
            my $prefix = calc_vlan_prefix($base_subnet, $seg->{b}, $vlan);
            _print_radvd_hgw_block($vif, $prefix, $mape_dns_ip, $domain, $vlan, 1);
        }
    }
}

# --- HGW配下模擬VLANのRAブロック ---
# RA /64 広報 (SLAAC) と AdvManagedFlag on (DHCPv6-PD /60 を促す) を同時に設定する
sub _print_radvd_hgw_block {
    my ($vif, $prefix, $dns, $domain, $vlan, $is_fix) = @_;
    my $hextet4 = '';
    if (!$is_fix) {
        # 商用 OCN 1,008 ポート仕様: 第4ヘクステットの上位バイトに PSID を配置して EA-bits を整合
        my $psid = (($vlan - 1) % 63) + 1;
        $hextet4 = sprintf(":%02x00", $psid);
    }

    print "interface $vif\n";
    print "{\n";
    print "    AdvSendAdvert on;\n";
    print "    MinRtrAdvInterval 3;\n";
    print "    MaxRtrAdvInterval 10;\n";
    print "    # HGW配下模擬: RA /64 広報に加えて AdvManagedFlag on で DHCPv6-PD (/60) を促す\n";
    print "    AdvManagedFlag on;\n";
    print "    AdvOtherConfigFlag on;\n\n";
    print "    # RA用プレフィックス配布 (/64) - AdvAutonomous on で SLAAC (RA) アドレス自動生成を許可し、\n";
    print "    # AdvManagedFlag on で DHCPv6-PD (/60) も同時に提供 (HGW両用方式。1 VLAN 1台収容)\n";
    print "    prefix ${prefix}${hextet4}::/64\n";
    print "    {\n";
    print "        AdvOnLink on;\n";
    print "        AdvAutonomous on;\n";
    print "        AdvRouterAddr on;\n";
    print "    };\n\n";
    print "    RDNSS $dns\n";
    print "    {\n";
    print "        AdvRDNSSLifetime 600;\n";
    print "    };\n\n";
    print "    DNSSL $domain\n";
    print "    {\n";
    print "        AdvDNSSLLifetime 600;\n";
    print "    };\n";
    print "};\n\n";
}

# --- 各VLANのRAブロック共通テキスト生成ヘルパー ---
sub _print_radvd_block {
    my ($vif, $prefix, $dns, $domain, $vlan, $is_fix) = @_;

    print "interface $vif\n";
    print "{\n";
    print "    AdvSendAdvert on;\n";
    print "    MinRtrAdvInterval 3;\n";
    print "    MaxRtrAdvInterval 10;\n";
    if ($prefix) {
        my $hextet4 = '';
        if (!$is_fix) {
            my $psid = (($vlan - 1) % 63) + 1;
            $hextet4 = sprintf(":%02x00", $psid);
        }
        print "    AdvManagedFlag off;\n";
        print "    AdvOtherConfigFlag on;\n\n";
        print "    # SLAAC用プレフィックス配布 (動的は第4ヘクステットに PSID を埋め込み 1,008 ポート EA-bits に整合)\n";
        print "    prefix ${prefix}${hextet4}::/64\n";
        print "    {\n";
        print "        AdvOnLink on;\n";
        print "        AdvAutonomous on;\n";
        print "        AdvRouterAddr on;\n";
        print "    };\n\n";
    } else {
        print "    AdvManagedFlag on;\n";
        print "    AdvOtherConfigFlag on;\n\n";
        print "    # プレフィックス非通知 (DHCPv6-PD拠点へのデフォルトルート広報)\n";
    }

    print "    RDNSS $dns\n";
    print "    {\n";
    print "        AdvRDNSSLifetime 600;\n";
    print "    };\n\n";
    print "    DNSSL $domain\n";
    print "    {\n";
    print "        AdvDNSSLLifetime 600;\n";
    print "    };\n";
    print "};\n\n";
}

# --- メイン処理 ---
my $mode = $ARGV[0] || '';
if ($mode ne 'radvd') {
    die "Usage: $0 radvd\n";
}

my $script_dir = dirname(__FILE__);
check_config("$script_dir/../map-e.conf");

# 設定変数をハッシュにマッピング
my %config = (
    access_if           => $ENV{ACCESS_IF},
    base_subnet         => $ENV{BASE_SUBNET},
    slaac_dyn_prefix_base       => $ENV{SLAAC_DYN_PREFIX_BASE},
    slaac_fix_prefix_base => $ENV{SLAAC_FIX_PREFIX_BASE},
    slaac_dyn_vlans     => $ENV{SLAAC_DYN_VLANS},
    pd_dyn_vlans        => $ENV{PD_DYN_VLANS},
    slaac_fix_vlans     => $ENV{SLAAC_FIX_VLANS},
    pd_fix_vlans        => $ENV{PD_FIX_VLANS},
    hgw_dyn_vlans           => $ENV{HGW_DYN_VLANS},
    hgw_dyn_prefix_base         => $ENV{HGW_DYN_PREFIX_BASE},
    hgw_fix_vlans       => $ENV{HGW_FIX_VLANS},
    hgw_fix_prefix_base     => $ENV{HGW_FIX_PREFIX_BASE},
    mape_dns_ip         => $ENV{MAPE_DNS_IP},
    domain              => $ENV{MAPE_DOMAIN_SEARCH} || $ENV{DOMAIN},
);

generate_radvd(\%config);
