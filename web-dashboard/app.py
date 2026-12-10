#!/usr/bin/env python3
"""
Web Dashboard for MAP-E & PPPoE ISP Emulation Environment

Entry point - imports modules and starts the HTTP server.

Modules:
  constants.py         : グローバル定数・環境変数
  config_parsers.py    : 設定ファイル解析ヘルパー
  config_validators.py : 設定バリデーションヘルパー
  config_generators.py : 設定ファイル文字列生成ヘルパー
  config_app.py        : AppConfig (動的環境パラメータ提供)
  host_syncer.py       : ホスト側ネットワーク・VRF・設定同期
  config_manager.py    : ConfigManager (ステージング・反映統括)
  config.py            : 下位互換ファサード
  utils.py             : システム / ネットワークユーティリティ
  log_utils.py         : ログ解析・取得ユーティリティ
  ping_worker.py       : バックグラウンド死活監視ワーカー
  collectors.py        : コレクターファサード (pppoe_collector / mape_collector)
  handlers_http.py     : HttpResponseMixin (HTTP応答 / gzip / ETag / SSE)
  handlers_tools.py    : ToolsApiMixin (Ping / 経路 / IF / NTP / 証明書 / ログ API)
  handlers_config.py   : ConfigApiMixin (設定エディタ / MAP-E変数 / コンテナ再起動 API)
  handlers.py          : DashboardHandler (ルーティングディスパッチ / クライアント管理 API)
"""

from http.server import ThreadingHTTPServer

from constants import PORT
from handlers import DashboardHandler
from ping_worker import start_background_ping_worker


def main():
    print(f"=== Starting Web Dashboard on port {PORT} ===")
    start_background_ping_worker()
    server_address = ("0.0.0.0", PORT)
    httpd = ThreadingHTTPServer(server_address, DashboardHandler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n=== Shutting down Web Dashboard ===")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
