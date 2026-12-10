"""Local HTTP server for No-Miss Walk Notes (不踩空散步筆記)."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from search_service import search_region

STATIC_DIR = Path(__file__).resolve().parent / "static"


class AppHandler(BaseHTTPRequestHandler):
    """Serve static frontend assets and search JSON API."""

    def log_message(self, format: str, *args) -> None:
        # Keep console output concise and readable
        print(f"[HTTP] {self.address_string()} - {format % args}")

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404, "File Not Found")
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        content_type = mime or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._send_json(200, {"status": "ok", "app": "不踩空散步筆記"})
            return

        if path == "/api/search":
            qs = urllib.parse.parse_qs(parsed.query)
            raw_q = qs.get("q", [""])[0]
            try:
                result = search_region(raw_q)
                self._send_json(200, result)
            except Exception as exc:
                self._send_json(
                    500,
                    {
                        "status": "error",
                        "notice": f"查詢時發生未預期錯誤（{type(exc).__name__}），請稍後再試。",
                        "items": [],
                    },
                )
            return

        rel_path = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (STATIC_DIR / rel_path).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())):
            self.send_error(403, "Forbidden")
            return
        self._send_file(target)


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), AppHandler)
    print(f"不踩空散步筆記已啟動：http://{host}:{port}")
    print("按 Ctrl+C 可停止伺服器")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n伺服器已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    env_port = os.environ.get("PORT")
    default_host = "0.0.0.0" if env_port else "127.0.0.1"
    default_port = int(env_port) if env_port else 8000

    parser = argparse.ArgumentParser(description="啟動不踩空散步筆記本地／雲端伺服器")
    parser.add_argument("--host", default=default_host, help="綁定主機（本機預設 127.0.0.1，雲端 PORT 模式預設 0.0.0.0）")
    parser.add_argument("--port", type=int, default=default_port, help="埠號（預設 8000 或環境變數 PORT）")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)
