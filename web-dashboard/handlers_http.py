# web-dashboard/handlers_http.py
"""
HTTP レスポンス基盤・静的ファイルキャッシュ (gzip / ETag / 304)・SSE ストリーミング Mixin。
"""

import gzip
import json
import os
import subprocess
import sys
import threading


class HttpResponseMixin:
    """DashboardHandler 向けの共通 HTTP レスポンス / 静的アセット / SSE 配信機能"""

    _STATIC_CACHE = {}
    _STATIC_CACHE_LOCK = threading.Lock()
    _GZIP_MIN_BYTES = 512

    def address_string(self):
        # リクエストごとの逆引きDNS (PTR) による遅延を防ぐため生のクライアントIPを返す
        return self.client_address[0]

    def log_message(self, format, *args):
        # アクセスログは stderr（WARN/ERR扱い）ではなく stdout（INFO扱い）に出力
        sys.stdout.write(
            "%s - - [%s] %s\n"
            % (self.address_string(), self.log_date_time_string(), format % args)
        )
        sys.stdout.flush()

    def _client_accepts_gzip(self) -> bool:
        ae = (self.headers.get("Accept-Encoding") or "").lower()
        return "gzip" in ae

    def _matches_if_none_match(self, etag: str) -> bool:
        inm = (self.headers.get("If-None-Match") or "").strip()
        if not inm:
            return False
        if inm == "*":
            return True
        norm_target = etag.removeprefix("W/").strip()
        for token in inm.split(","):
            if token.strip().removeprefix("W/").strip() == norm_target:
                return True
        return False

    def _write_body(self, body: bytes) -> None:
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_payload(
        self,
        status: int,
        content_type: str,
        raw_bytes: bytes,
        cache_control: str,
        etag: str = "",
        gz_bytes: bytes = b"",
    ) -> None:
        use_gzip = False
        payload = raw_bytes
        if self._client_accepts_gzip() and len(raw_bytes) >= self._GZIP_MIN_BYTES:
            compressed = gz_bytes if gz_bytes else gzip.compress(raw_bytes, compresslevel=5)
            if len(compressed) < len(raw_bytes):
                payload = compressed
                use_gzip = True

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Vary", "Accept-Encoding")
        if etag:
            self.send_header("ETag", etag)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self._write_body(payload)

    @classmethod
    def _get_cached_static(cls, filepath: str):
        st = os.stat(filepath)
        with cls._STATIC_CACHE_LOCK:
            cached = cls._STATIC_CACHE.get(filepath)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                return cached

        with open(filepath, "rb") as f:
            raw_bytes = f.read()
        etag = f'W/"{st.st_size:x}-{st.st_mtime_ns:x}"'
        gz_bytes = gzip.compress(raw_bytes, compresslevel=5) if len(raw_bytes) >= cls._GZIP_MIN_BYTES else b""
        if gz_bytes and len(gz_bytes) >= len(raw_bytes):
            gz_bytes = b""
        entry = (st.st_mtime_ns, st.st_size, etag, raw_bytes, gz_bytes)
        with cls._STATIC_CACHE_LOCK:
            cls._STATIC_CACHE[filepath] = entry
        return entry

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self._send_payload(
            status=status,
            content_type="application/json; charset=utf-8",
            raw_bytes=body,
            cache_control="no-cache, no-store, must-revalidate",
        )

    def send_file(self, filepath, content_type="text/html; charset=utf-8", cache_immutable=False):
        try:
            _, _, etag, raw_bytes, gz_bytes = self._get_cached_static(filepath)
        except OSError:
            self.send_error(404, "File Not Found")
            return

        cache_control = "public, max-age=86400" if cache_immutable else "no-cache"
        if self._matches_if_none_match(etag):
            self.send_response(304)
            self.send_header("Cache-Control", cache_control)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return

        self._send_payload(
            status=200,
            content_type=content_type,
            raw_bytes=raw_bytes,
            cache_control=cache_control,
            etag=etag,
            gz_bytes=gz_bytes,
        )

    def _begin_sse_response(self):
        self.close_connection = True
        try:
            self.connection.settimeout(None)
        except Exception:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _send_sse_event(self, data, event=None):
        prefix = f"event: {event}\n" if event else ""
        self.wfile.write(f"{prefix}data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _stream_subprocess_sse(self, cmd, line_transform=None):
        """サブプロセスの標準出力を行単位の SSE イベントとしてストリーミング配信する"""
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except Exception as e:
            self._send_sse_event(str(e), event="error")
            return

        assert proc.stdout is not None
        try:
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                out_line = line_transform(line) if line_transform else line.rstrip()
                self._send_sse_event(out_line)
        except (BrokenPipeError, ConnectionResetError):
            proc.kill()
            return
        finally:
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

        self._send_sse_event(proc.returncode, event="done")
