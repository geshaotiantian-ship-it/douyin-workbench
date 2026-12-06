#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音号工作台 · 本地服务

启动:
    python3 server.py                 # http://0.0.0.0:8848
    python3 server.py --port 9000
    python3 server.py --host 127.0.0.1   # 只允许本机

页面:
    GET /                  工作台（累积式，结果不覆盖，可逐条删除）
    GET /api/resolve?q=    单条解析 JSON
    GET /open?q=           302 跳主页
    GET /api/health        健康检查
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from resolver import DouyinResolver, build_search_url  # noqa: E402

WEB_DIR = os.path.join(HERE, "web")
RESOLVER: DouyinResolver | None = None

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "DouyinWorkbench/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------- 工具 ----------
    def _send(self, code, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _static(self, rel: str):
        path = os.path.normpath(os.path.join(WEB_DIR, rel.lstrip("/")))
        if not path.startswith(WEB_DIR) or not os.path.isfile(path):
            return False
        ext = os.path.splitext(path)[1].lower()
        with open(path, "rb") as f:
            self._send(200, f.read(), MIME.get(ext, "application/octet-stream"))
        return True

    # ---------- 路由 ----------
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        path = u.path

        if path in ("/", "/index.html"):
            if self._static("index.html"):
                return
            return self._json({"ok": False, "error": "web/index.html 缺失"}, 500)

        if path == "/api/health":
            return self._json({
                "ok": True,
                "resolver": "ready" if RESOLVER else "cold",
                "version": self.server_version,
            })

        if path == "/api/resolve":
            q = (qs.get("q", [""])[0] or "").strip()
            mode = (qs.get("mode", ["user"])[0] or "user").strip()
            deep = (qs.get("deep", ["0"])[0] or "0") in ("1", "true", "yes")
            if mode not in ("user", "all"):
                mode = "user"
            if not q:
                return self._json({"ok": False, "error": "缺少 q 参数"}, 400)
            try:
                return self._json(RESOLVER.resolve(q, mode, deep=deep))
            except Exception as exc:  # noqa: BLE001
                return self._json(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

        if path == "/open":
            q = (qs.get("q", [""])[0] or "").strip()
            if not q:
                return self._json({"ok": False, "error": "缺少 q 参数"}, 400)
            target = build_search_url(q, "user")
            try:
                r = RESOLVER.resolve(q, "user")
                if r.get("results"):
                    target = r["results"][0]["url"]
            except Exception:
                pass
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        # 静态资源兜底
        if self._static(path):
            return

        return self._json({"ok": False, "error": "not found"}, 404)


def main():
    global RESOLVER
    ap = argparse.ArgumentParser(description="抖音号工作台")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8848")))
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    RESOLVER = DouyinResolver(headless=not args.headed)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    print("▶ 抖音号工作台已启动")
    print(f"  页面:  http://127.0.0.1:{args.port}/")
    print(f"  接口:  http://127.0.0.1:{args.port}/api/resolve?q=抖音号")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        RESOLVER.close()
        srv.server_close()


if __name__ == "__main__":
    main()
