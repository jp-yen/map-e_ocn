# web-dashboard/constants.py
"""
グローバル定数・環境変数の解決。
他のモジュールはここから定数を import する。
"""

import os

PORT = int(os.environ.get("PORT", 1600))
LOG_DIR = os.environ.get("LOG_DIR", "/var/log")
WORKSPACE_DIR = os.environ.get("WORKSPACE_DIR")
if not WORKSPACE_DIR:
    if os.path.exists("/.dockerenv") and os.path.exists("/app/workspace"):
        WORKSPACE_DIR = "/app/workspace"
    else:
        WORKSPACE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def is_valid_host_workspace_dir(path: str) -> bool:
    """ホスト側プロジェクトパスとして安全に docker compose --project-directory へ渡せるか判定する"""
    if not path:
        return False
    if os.path.exists("/.dockerenv") and os.path.normpath(path) == "/app/workspace":
        return False
    return True


def get_host_workspace_dir() -> str:
    """
    ホスト上のプロジェクトディレクトリを動的に解決する。
    コンテナ内からホストの Docker daemon を操作する際（DooD）、
    docker inspect から自身の /app/workspace のマウント元（ホスト側パス）を動的に取得する。
    コンテナ名が再作成途中などでハッシュ付きになった場合もラベル検索で確実に解決する。
    """
    host_dir = (os.environ.get("HOST_WORKSPACE") or "").strip()
    if is_valid_host_workspace_dir(host_dir):
        return host_dir

    if not os.path.exists("/.dockerenv"):
        return WORKSPACE_DIR

    try:
        import subprocess

        def _inspect_mount_source(target: str) -> str:
            res = subprocess.run(
                ["docker", "inspect", target, "--format",
                 '{{ range .Mounts }}{{ if eq .Destination "/app/workspace" }}{{ .Source }}{{ end }}{{ end }}'],
                capture_output=True, text=True, timeout=5
            )
            return res.stdout.strip() if res.returncode == 0 else ""

        # 1. まず起動中・既存の web-dashboard サービスコンテナをラベルで検索 (ハッシュ付きコンテナ名対策)
        candidates = []
        for extra_args in (
            ["--filter", "label=com.docker.compose.service=web-dashboard", "--filter", "status=running"],
            ["--filter", "label=com.docker.compose.service=web-dashboard"],
        ):
            res_ps = subprocess.run(
                ["docker", "ps", "-aq"] + extra_args,
                capture_output=True, text=True, timeout=5
            )
            if res_ps.returncode == 0:
                for cid in res_ps.stdout.splitlines():
                    cid = cid.strip()
                    if cid and cid not in candidates:
                        candidates.append(cid)
        if "web-dashboard" not in candidates:
            candidates.append("web-dashboard")

        for target in candidates:
            val = _inspect_mount_source(target)
            if is_valid_host_workspace_dir(val):
                return val

        # 2. フォールバック: map-e_ocn プロジェクト所属コンテナの working_dir ラベルから取得
        res_wd = subprocess.run(
            ["docker", "ps", "-a",
             "--filter", "label=com.docker.compose.project=map-e_ocn",
             "--format", '{{ .Label "com.docker.compose.project.working_dir" }}'],
            capture_output=True, text=True, timeout=5
        )
        if res_wd.returncode == 0:
            for line in res_wd.stdout.splitlines():
                wd = line.strip()
                if is_valid_host_workspace_dir(wd):
                    return wd
    except Exception:
        pass

    return WORKSPACE_DIR

KEA_LEASE_CSV = os.environ.get("KEA_LEASE_CSV", "/var/lib/kea/kea-leases6.csv")
KEA_CTRL_SOCK = os.environ.get("KEA_CTRL_SOCK", "/run/kea/kea-dhcp6-ctrl.sock")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
TUNNEL_EVENT_LOG = os.path.join(LOG_DIR, "mape-tunnel-events.log")
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
PPPOE_SESSION_CACHE = os.path.join(DATA_DIR, "pppoe_sessions.json")
