#!/usr/bin/env python3
"""
OCN MAP-E プロビジョニングサーバー (HTTPS:443 / DDNS 更新対応)。
"""

import ipaddress
import json
import os
import socket
import ssl
import sys
import syslog
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

# /run/syslog/log が存在し /dev/log が無ければリンクを作成 (コンテナ環境対応)
if os.path.exists("/run/syslog/log") and not os.path.exists("/dev/log"):
    try:
        os.symlink("/run/syslog/log", "/dev/log")
    except Exception:
        pass

syslog.openlog(ident="mape-provisioning-server", facility=syslog.LOG_DAEMON)

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    import mape_calc
    import mape_env
except ImportError as e:
    syslog.syslog(syslog.LOG_ERR, f"Failed to import mape_calc/mape_env: {e}")
    sys.exit(1)

BR_IPV6 = mape_env.BR_IPV6


def _resolve_cert_paths():
    """TLS 証明書・秘密鍵をアプリ同階層または /usr/local/bin から解決する"""
    for base_dir in (_HERE, "/app", "/usr/local/bin"):
        crt = os.path.join(base_dir, "server.crt")
        key = os.path.join(base_dir, "server.key")
        if os.path.isfile(crt) and os.path.isfile(key):
            return crt, key
    return os.path.join(_HERE, "server.crt"), os.path.join(_HERE, "server.key")


class HTTPServerV6(HTTPServer):
    address_family = socket.AF_INET6


class MAPEProvisioningHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # 標準のBaseHTTPRequestHandlerによるstderrアクセスログ出力を抑制（重複ログ防止）
        pass

    def _extract_client_address(self):
        """接続元の IPv6 アドレス、スコープID (%dev)、および結合表記を返す"""
        client_host = self.client_address[0]
        client_ip = client_host.split("%")[0]
        client_scope = ""

        if len(self.client_address) > 3 and self.client_address[3]:
            scope_id = self.client_address[3]
            try:
                if_name = socket.if_indextoname(scope_id)
                client_scope = f"%{if_name}"
            except Exception:
                client_scope = f"%{scope_id}"

        client_ip_with_scope = client_host if "%" in client_host else f"{client_ip}{client_scope}"
        return client_ip, client_scope, client_ip_with_scope

    def _send_bytes(self, status, content_type, body_bytes, extra_headers=None):
        """HTTP レスポンスを送信する共通ヘルパー"""
        self.send_response(status)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body_bytes)))
        self.end_headers()
        self.wfile.write(body_bytes)

    def _handle_ddns_update(self, parsed_url, query_params, client_ip, client_ip_with_scope, host_header):
        """FortiGate (FortiOS) 等の DDNS 更新リクエスト (/nic/update) を処理する"""
        req_hostname = query_params.get("hostname", [""])[0]
        req_myip = query_params.get("myip", [""])[0]
        effective_ip = req_myip if req_myip else client_ip.split("%")[0]
        syslog.syslog(
            syslog.LOG_INFO,
            f"DDNS update request: host={host_header} path={parsed_url.path} "
            f"hostname={req_hostname} myip={req_myip} effective_ip={effective_ip} from {client_ip_with_scope}",
        )

        if not req_hostname:
            req_hostname = mape_calc.get_ddns_hostname_for_ip(
                client_ip,
                target_v4=effective_ip if "." in effective_ip else None,
            )

        _updated, is_new = mape_calc.update_ddns_record(req_hostname, effective_ip)
        status_prefix = "good" if is_new else "nochg"
        body = f"{status_prefix} {effective_ip}\n".encode("utf-8")
        self._send_bytes(
            200,
            "text/html; charset=UTF-8",
            body,
            extra_headers={"Server": "Apache", "Connection": "close"},
        )

    def _build_basic_map_rule(self, clean_ip, dev_name, target_ipv4, v4_prefixlen, segment, target_psid, mac_val):
        """接続方式に応じた basicMapRules 要素を構築する"""
        is_dyn = segment in ("slaac_dyn", "pd_dyn", "hgw_dyn")
        ea_len = 18 if is_dyn else 0
        psid_offset = 6 if is_dyn else 0
        psid_val = target_psid if is_dyn else 0

        hostname = mape_calc.get_ddns_hostname_for_ip(clean_ip, target_v4=target_ipv4, dev=dev_name)
        vlan_id = mape_calc.extract_vlan_id(clean_ip, dev=dev_name, mac=mac_val) or 1

        if segment in ("pd_fix", "slaac_fix", "hgw_fix"):
            rule_v6_len = "56"
            p_net = ipaddress.IPv6Network(f"{clean_ip}/56", strict=False)
            rule_v6_prefix = str(p_net.network_address)
            bmr_v4_prefix = str(target_ipv4)
            bmr_v4_len = str(v4_prefixlen)
        else:
            rule_v6_len = "38"
            if segment == "pd_dyn":
                base_v6 = f"{mape_env.BASE_SUBNET}:{mape_env.PD_DYN_PREFIX_BASE}::"
            elif segment == "hgw_dyn":
                base_v6 = f"{mape_env.BASE_SUBNET}:{mape_env.HGW_DYN_PREFIX_BASE}::"
            else:
                base_v6 = f"{mape_env.BASE_SUBNET}:{mape_env.SLAAC_DYN_PREFIX_BASE}::"

            r6_net = ipaddress.IPv6Network(f"{base_v6}/38", strict=False)
            rule_v6_prefix = str(r6_net.network_address)
            bmr_v4_prefix = str(mape_calc.calc_bmr_rule_v4_net(vlan_id).network_address)
            bmr_v4_len = "20"

        rule = {
            "ipv6Prefix": rule_v6_prefix,
            "ipv6PrefixLength": str(rule_v6_len),
            "ipv4Prefix": str(bmr_v4_prefix),
            "ipv4PrefixLength": str(bmr_v4_len),
            "brIpv6Address": BR_IPV6,
            "eaBitLength": str(ea_len),
            "psIdOffset": str(psid_offset),
            "hostName": hostname,
        }
        if ea_len > 0:
            rule["psId"] = str(psid_val)
        return rule

    def do_GET(self):
        client_ip, client_scope, client_ip_with_scope = self._extract_client_address()
        parsed_url = urlparse(self.path)
        query_params = parse_qs(parsed_url.query)

        # FortiGate (FortiOS) 等の DDNS 更新リクエスト (/nic/update または ipoe-static.ocn.ad.jp 宛) への対応
        host_header = (self.headers.get("Host") or "").lower()
        if parsed_url.path.startswith("/nic/update") or "ipoe-static" in host_header:
            self._handle_ddns_update(parsed_url, query_params, client_ip, client_ip_with_scope, host_header)
            return

        req_prefix = query_params.get("ipv6Prefix", [None])[0]
        remote_ipv6 = req_prefix if (req_prefix and req_prefix != "::") else client_ip
        clean_ip = remote_ipv6.split("%")[0]
        dev_name = client_scope.lstrip("%") if client_scope else None

        try:
            client_info = client_ip_with_scope if client_ip_with_scope == clean_ip else f"{client_ip_with_scope} (target: {clean_ip})"
            syslog.syslog(syslog.LOG_INFO, f"Request received - Client: {client_info} URL: {self.path}")

            res = mape_calc.calc_map_e_params(clean_ip, dev=dev_name)
            target_ipv4, ce_ipv6, segment, target_psid = res[:4]
            v4_prefixlen = getattr(res, "v4_prefixlen", 32)
            mac_val = getattr(res, "mac", None)

            mape_calc.setup_tunnel_route(target_ipv4, ce_ipv6, BR_IPV6, prefixlen=v4_prefixlen, mac=mac_val, psid=target_psid)

            rule = self._build_basic_map_rule(clean_ip, dev_name, target_ipv4, v4_prefixlen, segment, target_psid, mac_val)
            response_data = {"basicMapRules": [rule]}

        except PermissionError as e:
            syslog.syslog(syslog.LOG_WARNING, f"Access Denied: {e}")
            self._send_bytes(403, "text/plain; charset=utf-8", f"403 Forbidden: {e}\n".encode("utf-8"))
            return
        except Exception as e:
            import traceback
            traceback.print_exc(file=sys.stderr)
            syslog.syslog(syslog.LOG_ERR, f"Calculation Error: {e}")
            self.send_response(500)
            self.end_headers()
            return

        response_json = json.dumps(response_data)
        self._send_bytes(200, "application/json; charset=utf-8", response_json.encode("utf-8"))
        syslog.syslog(syslog.LOG_DEBUG, f"DEBUG: Payload to Router: {response_json}")


def run(server_class=HTTPServerV6, handler_class=MAPEProvisioningHandler, port=443):
    server_address = ("::", port)
    httpd = server_class(server_address, handler_class)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    certfile, keyfile = _resolve_cert_paths()
    try:
        context.load_cert_chain(certfile=certfile, keyfile=keyfile)
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
        syslog.syslog(syslog.LOG_INFO, f"Starting MAP-E Provisioning Server (Flat Mode) on port {port}...")
    except Exception as e:
        syslog.syslog(syslog.LOG_ERR, f"SSL/TLS Initialization failed: {e}")
        sys.exit(1)
    httpd.serve_forever()


if __name__ == "__main__":
    run()
