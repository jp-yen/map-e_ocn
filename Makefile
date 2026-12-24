# =============================================================================
# Makefile for MAP-E Emulation Environment (Decoupled Generation Version)
# =============================================================================

CONFIG_FILE = map-e.conf

# 設定ファイルが存在しない場合は初期化用テンプレート (.tmpl) から自動生成
$(if $(wildcard $(CONFIG_FILE)),,$(shell cp map-e.conf.tmpl $(CONFIG_FILE) 2>/dev/null))
$(if $(wildcard ddns.conf),,$(shell cp ddns.conf.tmpl ddns.conf 2>/dev/null))
$(if $(wildcard map-e-static-ip.conf),,$(shell cp map-e-static-ip.conf.tmpl map-e-static-ip.conf 2>/dev/null))
$(if $(wildcard pppoe.conf),,$(shell cp pppoe.conf.tmpl pppoe.conf 2>/dev/null))

# シェル変数名に使えないハイフンを含む変数名を自動的にアンダースコアに変換した
# 一時設定ファイル。make 実行のたびに CONFIG_FILE から自動生成される。
SAFE_CONFIG_FILE := .map-e.conf.safe
$(shell sed 's/^\([A-Za-z0-9_]*\)-\([A-Za-z0-9_-]*\)=/\1_\2=/g;s/^\([A-Za-z0-9_]*\)-\([A-Za-z0-9_-]*\)=/\1_\2=/g;s/^\([A-Za-z0-9_]*\)-\([A-Za-z0-9_-]*\)=/\1_\2=/g' $(CONFIG_FILE) > $(SAFE_CONFIG_FILE) 2>/dev/null || cp $(CONFIG_FILE) $(SAFE_CONFIG_FILE))

# ホスト側構文検査・ツール用パッケージ（コンテナ稼働デーモンを除く）
REQUIRED_PACKAGES := python3 openssl bind9-dnsutils radvd chrony nftables ethtool

.DEFAULT_GOAL := help
.PHONY: help all clean generate check validate install packages archive check-root check-user \
        generate_ddns_zones update_syslog ensure_cert check_config web-dashboard up down tunnels

$(CONFIG_FILE): map-e.conf.tmpl
	@if [ ! -f $(CONFIG_FILE) ]; then \
	    echo "Generating $(CONFIG_FILE) from map-e.conf.tmpl..."; \
	    cp map-e.conf.tmpl $(CONFIG_FILE); \
	fi

ddns.conf: ddns.conf.tmpl
	@if [ ! -f ddns.conf ]; then \
	    echo "Generating ddns.conf from ddns.conf.tmpl..."; \
	    cp ddns.conf.tmpl ddns.conf; \
	fi

map-e-static-ip.conf: map-e-static-ip.conf.tmpl
	@if [ ! -f map-e-static-ip.conf ]; then \
	    echo "Generating map-e-static-ip.conf from map-e-static-ip.conf.tmpl..."; \
	    cp map-e-static-ip.conf.tmpl map-e-static-ip.conf; \
	fi

pppoe.conf: pppoe.conf.tmpl
	@if [ ! -f pppoe.conf ]; then \
	    echo "Generating pppoe.conf from pppoe.conf.tmpl..."; \
	    cp pppoe.conf.tmpl pppoe.conf; \
	fi

check_config: $(CONFIG_FILE)
	@perl generator/check_config.pl $(CONFIG_FILE)

SYSTEM_TARGETS = \
    system/interfaces \
    system/99-network-routing.conf \
    system/vrf-setup.sh \
    system/mape-tunnel-sync.service

PPPOE_UNIFIED_DIR = pppoe/srv-unified
PPPOE_TARGETS = \
    $(PPPOE_UNIFIED_DIR)/chap-secrets \
    $(PPPOE_UNIFIED_DIR)/pap-secrets \
    $(PPPOE_UNIFIED_DIR)/routes.conf \
    $(PPPOE_UNIFIED_DIR)/user-services.conf \
    $(PPPOE_UNIFIED_DIR)/pppoe-server-options

BIND_TARGETS = \
    bind/named.conf \
    bind/rndc.conf \
    bind/named.conf.local \
    bind/db.map.ocn.ad.jp \
    bind/db.v6connect.net

KEA_TARGETS = \
    kea-dhcp6/kea-dhcp6.conf \
    kea-dhcp6/kea-map-e-hook

MPE_TARGETS = \
    mape-provisioning-server/mape_env.py

# 証明書は Perl 生成対象外 (openssl で生成)
CERT_TARGETS = \
    mape-provisioning-server/server.crt \
    mape-provisioning-server/server.key

# Perl スクリプトで生成するターゲット (パターンルール適用対象)
GEN_TARGETS = \
    $(SYSTEM_TARGETS) \
    radvd/radvd.conf \
    $(KEA_TARGETS) \
    $(BIND_TARGETS) \
    chrony/chrony.conf \
    $(MPE_TARGETS)

TARGETS = $(GEN_TARGETS) $(CERT_TARGETS) $(PPPOE_TARGETS) docker-compose.yml

CUR_DIR = $(shell basename $(CURDIR))

help:
	@echo "================================================================="
	@echo "  MAP-E / PPPoE エミュレーション環境 管理 Makefile"
	@echo "================================================================="
	@echo "使用方法: make [ターゲット]"
	@echo ""
	@echo "主なターゲット:"
	@echo "  generate       : 各種設定ファイル（DNS, Kea, PPPoE, compose等）を一括生成 (一般ユーザー)"
	@echo "  web-dashboard  : Web ダッシュボードのみ先行起動 (一般ユーザー)"
	@echo "  install        : ホストネットワーク/sysctl設定を適用し、全コンテナを起動 (要 sudo)"
	@echo "  tunnels        : MAP-E トンネル経路の事前一括登録・不要経路の削除のみ実行 (要 sudo)"
	@echo "  up             : Docker コンテナを一括起動 (docker compose up -d)"
	@echo "  down           : Docker コンテナを一括停止 (docker compose down)"
	@echo "  check          : 各種設定ファイルの構文チェック (要 sudo / コンテナ活用)"
	@echo "  validate       : Option 94/89/93 の出力リグレッションテスト (一般ユーザー)"
	@echo "  clean          : 生成された設定ファイル・中間ファイルを削除"
	@echo "  archive        : ソースコード一式のアーカイブ (MAP-E.tar.xz) を作成"
	@echo "  packages       : ホスト側に必要な最小限の検証パッケージを導入 (要 sudo)"
	@echo "  help           : このヘルプメッセージを表示 (デフォルト)"
	@echo "================================================================="

all: generate

generate: check-user check_config ensure_cert $(TARGETS) generate_ddns_zones update_syslog
	@echo "Successfully generated all configuration files."

generate_ddns_zones:
	@mkdir -p bind/dynamic
	@chmod 777 bind/dynamic 2>/dev/null || true
	@chmod 666 bind/dynamic/* 2>/dev/null || true
	@for domain in $$(perl generator/gen_bind_configs.pl list_domains 2>/dev/null); do \
	    if [ ! -f "bind/dynamic/db.$$domain" ]; then \
	        echo "Generating bind/dynamic/db.$$domain via Perl"; \
	        perl generator/gen_bind_configs.pl ddns_zone "$$domain" > "bind/dynamic/db.$$domain"; \
	        chmod 666 "bind/dynamic/db.$$domain" 2>/dev/null || true; \
	    fi; \
	done
	@chmod 666 bind/dynamic/* 2>/dev/null || true

# -----------------------------------------------------------------------------
# PPPoE 統合設定 & Docker Compose & Syslog 更新ルール
# -----------------------------------------------------------------------------
$(PPPOE_UNIFIED_DIR)/chap-secrets: $(CONFIG_FILE) generator/gen_pppoe_configs.pl
	@mkdir -p $(PPPOE_UNIFIED_DIR)
	@echo "Generating PPPoE credentials via Perl"
	@perl generator/gen_pppoe_configs.pl all_secrets > $@
	@chmod 600 $@

$(PPPOE_UNIFIED_DIR)/pap-secrets: $(PPPOE_UNIFIED_DIR)/chap-secrets
	@cp $< $@
	@chmod 600 $@

$(PPPOE_UNIFIED_DIR)/routes.conf: $(CONFIG_FILE) generator/gen_pppoe_configs.pl
	@mkdir -p $(PPPOE_UNIFIED_DIR)
	@echo "Generating PPPoE routes via Perl"
	@perl generator/gen_pppoe_configs.pl all_routes > $@

$(PPPOE_UNIFIED_DIR)/user-services.conf: $(CONFIG_FILE) generator/gen_pppoe_configs.pl
	@mkdir -p $(PPPOE_UNIFIED_DIR)
	@echo "Generating PPPoE user-services via Perl"
	@perl generator/gen_pppoe_configs.pl user_services > $@

$(PPPOE_UNIFIED_DIR)/pppoe-server-options: $(CONFIG_FILE) generator/gen_pppoe_configs.pl
	@mkdir -p $(PPPOE_UNIFIED_DIR)
	@echo "Generating PPPoE server options via Perl"
	@perl generator/gen_pppoe_configs.pl srv_options unified > $@

docker-compose.yml: $(CONFIG_FILE) generator/gen_pppoe_configs.pl
	@echo "Generating docker-compose.yml via Perl"
	@perl generator/gen_pppoe_configs.pl compose > $@

update_syslog:
	@echo "Updating syslog-ng.conf PPPoE socket via Perl"
	@perl generator/gen_pppoe_configs.pl syslog_update
	@if command -v docker > /dev/null 2>&1 && docker ps -q -f name=axosyslog | grep -q .; then \
	    echo "Reloading axosyslog configuration..."; \
	    docker exec axosyslog syslog-ng-ctl reload || true; \
	fi

# -----------------------------------------------------------------------------
# 汎用パターンルール: GEN_TARGETS の各ファイルを Perl スクリプトで生成
#   各ターゲットに GEN_SCRIPT / GEN_MODE / GEN_CHMOD_AFTER を target-specific
#   変数として指定する。
#   スクリプトは perl 経由で呼ぶため実行ビット (+x) は不要。
# -----------------------------------------------------------------------------
$(GEN_TARGETS): $(CONFIG_FILE)
	@mkdir -p $(dir $@)
	@echo "Generating $@ via Perl"
	@perl $(GEN_SCRIPT) $(GEN_MODE) > $@
	$(if $(GEN_CHMOD_AFTER),@chmod +x $@)

chrony/chrony.conf: GEN_SCRIPT = generator/gen_chrony_config.pl
chrony/chrony.conf: GEN_MODE   = chrony

bind/named.conf:        GEN_SCRIPT = generator/gen_bind_configs.pl
bind/named.conf:        GEN_MODE   = named_conf
bind/rndc.conf:         GEN_SCRIPT = generator/gen_bind_configs.pl
bind/rndc.conf:         GEN_MODE   = rndc_conf
bind/named.conf.local:  GEN_SCRIPT = generator/gen_bind_configs.pl
bind/named.conf.local:  GEN_MODE   = named_local
bind/named.conf.local:  ddns.conf generator/gen_bind_configs.pl
bind/db.map.ocn.ad.jp:  GEN_SCRIPT = generator/gen_bind_configs.pl
bind/db.map.ocn.ad.jp:  GEN_MODE   = db_map
bind/db.v6connect.net:  GEN_SCRIPT = generator/gen_bind_configs.pl
bind/db.v6connect.net:  GEN_MODE   = db_v6

system/interfaces:             GEN_SCRIPT = generator/gen_system_mod.pl
system/interfaces:             GEN_MODE   = interfaces
system/interfaces:             generator/gen_system_mod.pl generator/MapeCommon.pm
system/99-network-routing.conf: GEN_SCRIPT = generator/gen_system_mod.pl
system/99-network-routing.conf: GEN_MODE   = sysctl
system/99-network-routing.conf: generator/gen_system_mod.pl generator/MapeCommon.pm

system/mape-tunnel-sync.service: GEN_SCRIPT      = generator/gen_mape_mod.pl
system/mape-tunnel-sync.service: GEN_MODE        = tunnel_sync_service
system/mape-tunnel-sync.service: mape-provisioning-server/mape-tunnel-sync.service.tmpl

system/vrf-setup.sh:           GEN_SCRIPT      = generator/gen_pppoe_configs.pl
system/vrf-setup.sh:           GEN_MODE        = vrf_setup
system/vrf-setup.sh:           GEN_CHMOD_AFTER = 1
system/vrf-setup.sh:           $(PPPOE_UNIFIED_DIR)/user-services.conf generator/gen_pppoe_configs.pl

radvd/radvd.conf: GEN_SCRIPT = generator/gen_radvd_mod.pl
radvd/radvd.conf: GEN_MODE   = radvd
radvd/radvd.conf: generator/gen_radvd_mod.pl generator/MapeCommon.pm

kea-dhcp6/kea-dhcp6.conf: GEN_SCRIPT     = generator/gen_kea_configs.pl
kea-dhcp6/kea-dhcp6.conf: GEN_MODE       = dhcp6
kea-dhcp6/kea-dhcp6.conf: generator/gen_kea_configs.pl generator/MapeCommon.pm kea-dhcp6/kea-dhcp6.conf.tmpl
kea-dhcp6/kea-map-e-hook: GEN_SCRIPT     = generator/gen_kea_configs.pl
kea-dhcp6/kea-map-e-hook: GEN_MODE       = hook
kea-dhcp6/kea-map-e-hook: GEN_CHMOD_AFTER = 1

mape-provisioning-server/mape_env.py: GEN_SCRIPT = generator/gen_mape_mod.pl
mape-provisioning-server/mape_env.py: GEN_MODE   = mape_env
mape-provisioning-server/mape_env.py: mape-provisioning-server/mape_env.py.tmpl generator/gen_mape_mod.pl generator/MapeCommon.pm

$(CERT_TARGETS): ensure_cert

ensure_cert:
	@mkdir -p mape-provisioning-server
	@if [ ! -f mape-provisioning-server/server.key ] || [ ! -f mape-provisioning-server/server.crt ] || ! openssl x509 -checkend 0 -noout -in mape-provisioning-server/server.crt >/dev/null 2>&1; then \
	    echo "Generating ECDSA self-signed certificate (prime256v1, 365 days) for *.ocn.ad.jp, *.map.ocn.ad.jp..."; \
	    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -keyout mape-provisioning-server/server.key -out mape-provisioning-server/server.crt \
	        -days 365 -nodes \
	        -subj "/C=JP/ST=Tokyo/L=Tokyo/O=OCN/CN=rule.map.ocn.ad.jp" \
	        -addext "subjectAltName=DNS:rule.map.ocn.ad.jp,DNS:*.map.ocn.ad.jp,DNS:*.ocn.ad.jp,DNS:ocn.ad.jp"; \
	    chmod 600 mape-provisioning-server/server.key; \
	    if command -v docker >/dev/null 2>&1 && docker ps -q -f name='^/mape-provisioning-server$$' | grep -q .; then \
	        echo "Restarting mape-provisioning-server container to load renewed certificate..."; \
	        docker restart mape-provisioning-server >/dev/null || true; \
	    fi; \
	fi

clean:
	@echo "Cleaning generated files..."
	@rm -rf $(TARGETS) \
	    bind/.rndc.key.secret \
	    bind/dynamic \
	    pppoe/srv-* \
	    STATUS.TXT \
	    MAP-E.shar* \
	    MAP-E.tar.xz \
	    web-dashboard/data \
	    $(SAFE_CONFIG_FILE)
	@find bind -maxdepth 1 -name 'db.*' ! -name '*.tmpl' -delete 2>/dev/null || true
	@find . -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
	@find . -type f -name '*.pyc' -delete 2>/dev/null || true
	@echo "Clean completed."

check: check-root
	@echo "--- Checking chronyd Syntax ---"
	@if [ -x /usr/sbin/chronyd ]; then \
	    cp /usr/sbin/chronyd /tmp/chronyd_check; \
	    /tmp/chronyd_check -Q -u root -f chrony/chrony.conf; status=$$?; rm -f /tmp/chronyd_check; [ $$status -eq 0 ] || exit $$status; \
	fi
	@echo "--- Checking syslog-ng Syntax ---"
	@if command -v syslog-ng >/dev/null 2>&1 && [ -f syslog-ng/syslog-ng.conf ]; then \
	    syslog-ng --syntax-only --cfgfile=syslog-ng/syslog-ng.conf; \
	fi
	@echo "--- Checking BIND Syntax ---"
	@if command -v named-checkconf >/dev/null 2>&1; then \
	    named-checkconf bind/named.conf.local; \
	fi
	@echo "--- Checking BIND Zone Syntax ---"
	@if command -v named-checkzone >/dev/null 2>&1; then \
	    named-checkzone map.ocn.ad.jp bind/db.map.ocn.ad.jp; \
	    named-checkzone v6connect.net bind/db.v6connect.net; \
	    for domain in $$(perl generator/gen_bind_configs.pl list_domains 2>/dev/null); do \
	        if [ -f "bind/dynamic/db.$$domain" ]; then \
	            named-checkzone "$$domain" "bind/dynamic/db.$$domain" || exit 1; \
	        fi; \
	    done; \
	fi
	@echo "--- Checking radvd Syntax ---"
	@if command -v radvd >/dev/null 2>&1; then \
	    if grep -q '^interface ' $$(pwd)/radvd/radvd.conf; then \
	        radvd -c -C $$(pwd)/radvd/radvd.conf; \
	    else \
	        echo "radvd: no interfaces configured (PPPoE-only mode), skipping syntax check."; \
	    fi; \
	fi
	@echo "--- Checking Kea DHCPv6 Config Syntax ---"
	@KEA_BIN=$$(which kea-dhcp6 2>/dev/null || for p in /usr/sbin/kea-dhcp6 /usr/local/sbin/kea-dhcp6; do [ -x "$$p" ] && echo "$$p" && break; done); \
	if [ -n "$$KEA_BIN" ]; then \
	    $$KEA_BIN -t $$(pwd)/kea-dhcp6/kea-dhcp6.conf; \
	elif command -v docker >/dev/null 2>&1; then \
	    echo "Checking via Docker container (kea-dhcp6)..."; \
	    docker run --rm --network host -v $$(pwd)/kea-dhcp6/kea-dhcp6.conf:/etc/kea/kea-dhcp6.conf:ro docker.cloudsmith.io/isc/docker/kea-dhcp6:3.0.5 /usr/sbin/kea-dhcp6 -t /etc/kea/kea-dhcp6.conf; \
	else \
	    echo "Warning: kea-dhcp6 binary or Docker not available for syntax check." >&2; \
	fi

# -----------------------------------------------------------------------------
# Option 94 / Option 89 / Option 93 リグレッションテスト
#   - 一般ユーザーで実行可能 (root 不要)
#   - テスト専用の設定を一時生成し、gen_kea_configs.pl の実出力と独立計算した
#     期待値を突き合わせる。変更前後で出力が変わっていないことを確認する。
#   - このターゲットは「チェック用プログラム (generator/validate_option94.py) の
#     変更指示」でのみ修正可能。通常の実装変更では変更しないこと。
# -----------------------------------------------------------------------------
validate: check-user check_config
	@echo "--- Option 94/89/93 Regression Test (6 modes x 30 VLANs) ---"
	@python3 generator/validate_option94.py --conf $(CONFIG_FILE)
	@echo "--- validate: OK ---"

install: check-root check_config
	@echo "Installing host network and kernel routing configurations..."
	@set -a; . ./$(SAFE_CONFIG_FILE); \
	if [ -z "$$ACCESS_IF" ]; then echo "Error: ACCESS_IF is not defined in $(CONFIG_FILE)" >&2; exit 1; fi; \
	ACTIVE_VLANS="$$SLAAC_DYN_VLANS $$PD_DYN_VLANS $$SLAAC_FIX_VLANS $$PD_FIX_VLANS $$PPPOE_VLANS $$HGW_DYN_VLANS $$HGW_FIX_VLANS"; \
	echo "Cleaning up unused VLAN interfaces on $$ACCESS_IF..."; \
	for vif in $$(ip -o link show 2>/dev/null | awk -F': ' '{print $$2}' | cut -d@ -f1 | grep -E "^$${ACCESS_IF}\.[0-9]+$$" | sort -u); do \
	    vid="$${vif#$${ACCESS_IF}.}"; \
	    is_active=0; \
	    for avid in $$ACTIVE_VLANS; do \
	        if [ "$$vid" = "$$avid" ]; then \
	            is_active=1; \
	            break; \
	        fi; \
	    done; \
	    if [ "$$is_active" -eq 0 ]; then \
	        echo "Deleting unused VLAN interface: $$vif"; \
	        ip link del dev "$$vif" 2>/dev/null || true; \
	    fi; \
	done; \
	if [ ! -f /etc/network/interfaces ] || ! cmp -s system/interfaces /etc/network/interfaces; then \
	    install -o root -g root -m 644 system/interfaces /etc/network/interfaces; \
	    echo "Reloading network interfaces..."; \
	    if command -v ifdown >/dev/null 2>&1 && command -v ifup >/dev/null 2>&1; then \
	        ifdown -a --interfaces /etc/network/interfaces >/dev/null 2>&1 || true; \
	        ifup -a --interfaces /etc/network/interfaces >/dev/null 2>&1 || true; \
	    elif command -v systemctl >/dev/null 2>&1 && systemctl is-active -q networking; then \
	        systemctl restart networking || true; \
	    fi; \
	fi; \
	install -o root -g root -m 644 system/99-network-routing.conf /etc/sysctl.d/99-network-routing.conf; \
	install -o root -g root -m 644 system/kea-tmpfiles.conf /etc/tmpfiles.d/kea.conf; \
	mkdir -p /run/kea && chmod 750 /run/kea; \
	sysctl -p /etc/sysctl.d/99-network-routing.conf || true; \
	if [ -x system/vrf-setup.sh ]; then \
	    echo "Applying VRF configuration (system/vrf-setup.sh)..."; \
	    sh system/vrf-setup.sh; \
	fi; \
	echo "Installing MAP-E tunnel pre-registration (mape-tunnel-sync)..."; \
	install -d -o root -g root -m 755 /usr/local/lib/mape-e; \
	install -o root -g root -m 644 mape-provisioning-server/mape_env.py mape-provisioning-server/mape_config.py mape-provisioning-server/mape_net.py mape-provisioning-server/mape_calc.py /usr/local/lib/mape-e/; \
	if [ -f map-e-static-ip.conf ]; then install -o root -g root -m 644 map-e-static-ip.conf /etc/map-e-static-ip.conf; fi; \
	if [ -f ddns.conf ]; then install -o root -g root -m 644 ddns.conf /etc/ddns.conf; fi; \
	install -o root -g root -m 755 mape-provisioning-server/mape_tunnel_sync.py /usr/local/sbin/mape-tunnel-sync; \
	install -o root -g root -m 644 system/mape-tunnel-sync.service /etc/systemd/system/mape-tunnel-sync.service; \
	systemctl daemon-reload 2>/dev/null || true; \
	systemctl enable mape-tunnel-sync.service 2>/dev/null || true; \
	/usr/local/sbin/mape-tunnel-sync || true; \
	echo "Disabling overlapping host systemd services..."; \
	systemctl stop bind9 radvd kea-dhcp6-server chrony syslog-ng 2>/dev/null || true; \
	systemctl disable bind9 radvd kea-dhcp6-server chrony syslog-ng 2>/dev/null || true; \
	if command -v docker >/dev/null 2>&1 && [ -f docker-compose.yml ]; then \
	    echo "Pulling & building containers via docker compose (2 containers at a time)..."; \
	    docker compose pull --ignore-buildable --policy missing; \
	    DEFINED_SVCS=$$(docker compose config --services); \
	    for svc in axosyslog chrony radvd central-nat mape-provisioning-server pppoe-server web-dashboard; do \
	        echo "$$DEFINED_SVCS" | grep -qx "$$svc" && echo "$$svc"; \
	    done | xargs -r -n 2 docker compose build; \
	    docker compose up -d --remove-orphans; \
	    docker exec bind9 rndc reconfig >/dev/null 2>&1 || true; \
	fi; \
	echo "Successfully installed host network settings and deployed Docker containers."

tunnels: check-root
	@if [ ! -f mape-provisioning-server/mape_env.py ] || [ ! -f mape-provisioning-server/mape_tunnel_sync.py ]; then \
	    echo "Error: mape-provisioning-server/mape_env.py がありません。先に 'make generate' を実行してください。" >&2; exit 1; \
	fi
	@STATIC_IP_CONF=$(CURDIR)/map-e-static-ip.conf PYTHONDONTWRITEBYTECODE=1 python3 mape-provisioning-server/mape_tunnel_sync.py --interfaces /etc/network/interfaces

web-dashboard: check-user
	@if [ ! -f docker-compose.yml ]; then $(MAKE) generate; fi
	@echo "Pulling & building container images (2コンテナずつビルドします。初回は数分かかります)..."
	docker compose pull --ignore-buildable --policy missing
	DEFINED_SVCS=$$(docker compose config --services); \
	for svc in axosyslog chrony radvd central-nat mape-provisioning-server pppoe-server web-dashboard; do \
	    echo "$$DEFINED_SVCS" | grep -qx "$$svc" && echo "$$svc"; \
	done | xargs -r -n 2 docker compose build
	@echo "Starting Web Dashboard container..."
	docker compose up -d web-dashboard
	@echo "Web Dashboard is ready: http://localhost:1600/"

up:
	@if [ -f docker-compose.yml ] && command -v docker >/dev/null 2>&1; then \
	    echo "Starting containers via docker compose..."; \
	    docker compose up -d --remove-orphans; \
	else \
	    echo "docker-compose.yml not found. Run 'make generate' first."; \
	fi

down:
	@if [ -f docker-compose.yml ] && command -v docker >/dev/null 2>&1; then \
	    echo "Stopping containers via docker compose..."; \
	    docker compose down; \
	else \
	    echo "docker-compose.yml not found."; \
	fi

packages: check-root
	@echo "Ensuring required verification packages are installed..."
	@for pkg in $(REQUIRED_PACKAGES); do \
	    if ! dpkg -s "$$pkg" >/dev/null 2>&1; then \
	        DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null && \
	        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$$pkg"; \
	    fi; \
	done

archive: check-user
	@echo "Collecting environment status for archive..."
	@echo "=== System Information ===" > STATUS.TXT
	@date '+Timestamp: %Y-%m-%d %H:%M:%S %Z' >> STATUS.TXT
	@uname -a >> STATUS.TXT 2>&1
	@echo "" >> STATUS.TXT
	@echo "=== Network Forwarding & IPv6 sysctl ===" >> STATUS.TXT
	@sysctl net.ipv6.conf.all.forwarding net.ipv6.conf.all.disable_ipv6 net.ipv4.ip_forward >> STATUS.TXT 2>&1 || true
	@if command -v docker >/dev/null 2>&1; then \
	    echo -e "\n=== Docker Containers ===" >> STATUS.TXT; \
	    docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Image}}" >> STATUS.TXT 2>&1 || true; \
	fi
	@if command -v ip >/dev/null 2>&1; then \
	    echo -e "\n=== Network Interfaces (Brief) ===" >> STATUS.TXT; \
	    ip -br link show >> STATUS.TXT 2>&1 || true; \
	    echo -e "\n=== IPv4 / IPv6 Addresses (Brief) ===" >> STATUS.TXT; \
	    ip -br addr show >> STATUS.TXT 2>&1 || true; \
	fi
	@if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then \
	    echo -e "\n=== Firewall (iptables) ===" >> STATUS.TXT; \
	    sudo iptables -L -n -v >> STATUS.TXT 2>&1 || true; \
	fi
	@rm -f MAP-E.shar* MAP-E.tar.xz
	@echo "Creating source archive MAP-E.tar.xz..."
	@( cd .. && tar \
	    --exclude='.git' \
	    --exclude='.vscode' \
	    --exclude='node_modules' \
	    --exclude='__pycache__' \
	    --exclude='*.pyc' \
	    --exclude='*.bak*' \
	    --exclude='server.key' \
	    --exclude='server.crt' \
	    --exclude='MAP-E.shar*' \
	    --exclude='MAP-E.tar.xz' \
	    --exclude='STATUS.TXT' \
	    -cJf MAP-E.tar.xz $(CUR_DIR) && mv MAP-E.tar.xz $(CUR_DIR)/ )
	@if command -v shar >/dev/null 2>&1; then \
	    echo "Creating shell archive MAP-E.shar..."; \
	    ( cd .. && find $(CUR_DIR) -type f \
	        ! -path '*/.git*' \
	        ! -path '*/.vscode*' \
	        ! -path '*/node_modules*' \
	        ! -path '*/__pycache__*' \
	        ! -name '*.bak*' \
	        ! -name '*.pyc' \
	        ! -name 'server.key' \
	        ! -name 'server.crt' \
	        ! -name 'MAP-E.shar*' \
	        ! -name 'MAP-E.tar.xz' \
	        ! -name 'STATUS.TXT' \
	        -print0 | xargs -0 -r shar -T --whole-size-limit=50 --no-md5-digest -o MAP-E.shar && \
	        for f in MAP-E.shar*; do [ -f "$$f" ] && mv "$$f" $(CUR_DIR)/; done ); \
	fi
	@echo "Archive completed: MAP-E.tar.xz"

check-root:
	@if [ "$$(id -u)" -ne 0 ]; then echo "Error: root権限が必要です。"; exit 1; fi

check-user:
	@if [ "$$(id -u)" -eq 0 ]; then echo "Error: 一般ユーザーで実行してください。"; exit 1; fi
