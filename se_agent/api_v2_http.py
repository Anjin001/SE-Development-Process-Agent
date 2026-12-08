"""Stdlib HTTP adapter for the /api/v2 router.

Temporary transport until the FastAPI app lands: same paths, same bodies, so
a later mount changes nothing above ``Router``. Run with
``python -m se_agent.api_v2_http --port 8001``.
"""
from .limits import MAX_JSON_BODY_BYTES

import argparse
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlparse

from .api_v2 import Router
from .contracts import DomainError
from .store import Store

MAX_BODY = MAX_JSON_BODY_BYTES
REQUEST_TIMEOUT_SECONDS = 30


class Handler(BaseHTTPRequestHandler):
    router = None
    # 半开连接不能永久占住线程。
    timeout = REQUEST_TIMEOUT_SECONDS

    def _handle(self):
        try:
            parsed = urlparse(self.path)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self._send(400, {"error": {"code": "INVALID_ARGUMENT",
                                           "message": "Content-Length 不是有效数字", "details": {}}})
                return
            body = {}
            if length:
                if length > MAX_BODY:
                    self._send(400, {"error": {"code": "INVALID_ARGUMENT",
                                               "message": "请求体过大", "details": {}}})
                    return
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("请求体必须是 JSON 对象")
            status, payload = self.router.handle(
                self.command, parsed.path, body, dict(self.headers),
                dict(parse_qsl(parsed.query)))
        except DomainError as error:
            status, payload = error.status, error.as_body()
        except sqlite3.Error as error:
            # 数据库被别的进程锁住时不能直接把连接断掉。
            status, payload = 503, {"error": {"code": "STORE_BUSY",
                                              "message": f"数据库繁忙：{error}", "details": {}}}
        except (ValueError, TypeError) as error:
            status, payload = 400, {"error": {"code": "INVALID_ARGUMENT",
                                              "message": str(error), "details": {}}}
        except Exception:                                  # noqa: BLE001
            import logging
            logging.exception("处理 %s %s 时发生未预期错误", self.command, self.path)
            status, payload = 500, {"error": {"code": "INTERNAL_ERROR",
                                              "message": "服务内部错误，请查看控制台日志", "details": {}}}
        self._send(status, payload)

    def _send(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass                       # 客户端已经断开

    do_GET = do_POST = do_PATCH = _handle

    def log_message(self, *args):
        pass


def make_server(store, port=8001, actor_id="tester"):
    handler = type("BoundHandler", (Handler,), {"router": Router(store, actor_id)})
    # 事务型接口互相阻塞会拖慢前端轮询，改用多线程。
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--db", default="se_agent.db")
    args = parser.parse_args()
    store = Store(args.db)
    with make_server(store, args.port) as server:
        print(f"v2 API http://127.0.0.1:{server.server_port}/api/v2", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()