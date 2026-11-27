# -*- coding: utf-8 -*-
"""
OKX 境外代理（Cloady 免费区 / 任意 Docker 平台）

纯标准库，无第三方依赖，镜像小、构建快。
监听 3000 端口，提供：
  GET /health
  GET /api/v5/market/candles
  GET /api/v5/market/ticker
  GET /api/v5/market/tickers
  GET /api/v5/public/instruments
  GET /api/v5/public/funding-rate
  GET /api/v5/public/funding-rate-history

环境变量：
  PROXY_TOKEN       必填；请求头 X-Proxy-Token 必须一致，未配置则拒绝启动
  OKX_BASE_URL      默认 https://www.okx.com
  UPSTREAM_TIMEOUT  默认 10 秒
  PORT              默认 3000
"""
import hmac
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ALLOWED_PATHS = {
    "/api/v5/market/candles",
    "/api/v5/market/ticker",
    "/api/v5/market/tickers",
    "/api/v5/public/instruments",
    "/api/v5/public/funding-rate",
    "/api/v5/public/funding-rate-history",
}

TOKEN = os.environ.get("PROXY_TOKEN", "")
BASE_URL = os.environ.get("OKX_BASE_URL", "https://www.okx.com").rstrip("/")
TIMEOUT = float(os.environ.get("UPSTREAM_TIMEOUT", "10"))
PORT = int(os.environ.get("PORT", "3000"))

# 某些容器环境只有 IPv6 地址却没有可用 IPv6 出口：
# getaddrinfo 会先返回 AAAA，连接一直挂到超时才回落 IPv4（实测每次多 20 秒）。
# 默认只走 IPv4；置 FORCE_IPV4=0 可关闭。
if os.environ.get("FORCE_IPV4", "1") == "1":
    _orig_getaddrinfo = socket.getaddrinfo

    def _getaddrinfo_ipv4(host, port, family=0, type=0, proto=0, flags=0):
        infos = _orig_getaddrinfo(host, port, family, type, proto, flags)
        v4 = [i for i in infos if i[0] == socket.AF_INET]
        return v4 or infos

    socket.getaddrinfo = _getaddrinfo_ipv4


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # 支持 keep-alive，国内客户端可复用连接

    def log_message(self, fmt, *args):
        pass  # 关掉默认日志，用下面一行结构化输出

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status, body, ctype="application/json", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        started = time.time()
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path == "/health":
            self._json(200, {"ok": True, "ts": int(time.time() * 1000), "region": os.environ.get("CLOADY_REGION", "")})
            return

        token = self.headers.get("X-Proxy-Token", "")
        if not TOKEN or not hmac.compare_digest(token, TOKEN):
            self._json(401, {"code": "401", "msg": "unauthorized", "data": []})
            return

        if path not in ALLOWED_PATHS:
            self._json(404, {"code": "404", "msg": "path not allowed", "data": []})
            return

        url = BASE_URL + path + (("?" + parsed.query) if parsed.query else "")
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "okx-gateway/1.0",
                "Accept": "application/json",
                "Accept-Encoding": "gzip",  # 让 OKX 压缩，省免费额度流量
            },
            method="GET",
        )

        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                status = resp.status
                body = resp.read()
                ctype = resp.headers.get("Content-Type", "application/json")
                enc = resp.headers.get("Content-Encoding")
        except urllib.error.HTTPError as e:
            status = e.code
            body = e.read()
            ctype = e.headers.get("Content-Type", "application/json")
            enc = e.headers.get("Content-Encoding")
        except Exception as e:
            status = 502
            body = json.dumps({"code": "502", "msg": f"upstream error: {e}", "data": []}).encode("utf-8")
            ctype = "application/json"
            enc = None

        extra = {"X-Upstream-Ms": str(int((time.time() - started) * 1000))}
        if enc:
            extra["Content-Encoding"] = enc
        self._send(status, body, ctype, extra)
        print(json.dumps({
            "path": path,
            "status": status,
            "ms": int((time.time() - started) * 1000),
            "bytes": len(body),
        }, ensure_ascii=False), flush=True)

    def do_POST(self):
        self._json(405, {"code": "405", "msg": "method not allowed", "data": []})

    do_PUT = do_DELETE = do_POST


if __name__ == "__main__":
    if not TOKEN:
        print("ERROR: 必须设置环境变量 PROXY_TOKEN", flush=True)
        sys.exit(1)
    print(f"okx-gateway listening on 0.0.0.0:{PORT}, upstream={BASE_URL}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
