"""Exposure stage-1 HTTP server.

Uses only the Python standard library.  Listens on 0.0.0.0:$PORT, stores durable
state under DATA_DIR (default ./data beside this file), and serializes requests
through one state lock so every operation is linearizable.
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from service import Service, error_body
from store import Store
from validation import ApiError


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ExposureStage1/1.0"
    sys_version = ""

    def log_message(self, *args):  # keep stdout/stderr quiet and fast
        pass

    def __getattr__(self, name):
        # Any HTTP method other than GET/POST still goes through routing and gets
        # the JSON 404 envelope instead of BaseHTTPRequestHandler's HTML 501.
        if name.startswith("do_"):
            method = name[3:]
            return lambda: self._dispatch(method)
        raise AttributeError(name)

    def _read_body(self):
        header = self.headers.get("Content-Length")
        if header is None:
            return b""
        try:
            length = int(header)
        except (TypeError, ValueError):
            return None
        if length < 0:
            return None
        if length == 0:
            return b""
        data = self.rfile.read(length)
        return data

    def _send(self, status: int, payload) -> None:
        body = b"" if payload is None else json.dumps(
            payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _dispatch(self, method: str) -> None:
        store: Store = self.server.store
        service: Service = self.server.service
        raw_body = self._read_body()
        parsed = urlsplit(self.path)
        path = parsed.path
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/") or "/"
        with store.lock:
            try:
                if raw_body is None:
                    raise ApiError(422, "validation_failed", "invalid request body")
                status, body, needed = service.handle(
                    store, method, path, parsed.query, self.headers, raw_body)
            except ApiError as exc:
                status, body, needed = exc.status, exc.body(), 0
            except Exception:  # pylint: disable=broad-exception-caught
                traceback.print_exc()
                status, body, needed = 500, error_body("internal_error", "internal error"), 0
        if needed and needed > 0:
            try:
                store.wait_durable(needed)
            except Exception:  # pylint: disable=broad-exception-caught
                traceback.print_exc()
                status, body = 500, error_body("internal_error", "durable write failed")
        self._send(status, body)

    def do_GET(self):  # pylint: disable=invalid-name
        self._dispatch("GET")

    def do_POST(self):  # pylint: disable=invalid-name
        self._dispatch("POST")

    def do_PUT(self):  # pylint: disable=invalid-name
        self._dispatch("PUT")

    def do_PATCH(self):  # pylint: disable=invalid-name
        self._dispatch("PATCH")

    def do_DELETE(self):  # pylint: disable=invalid-name
        self._dispatch("DELETE")

    def do_OPTIONS(self):  # pylint: disable=invalid-name
        self._dispatch("OPTIONS")

    def do_HEAD(self):  # pylint: disable=invalid-name
        self.send_response(404)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.end_headers()


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    request_queue_size = 512
    daemon_threads = True

    def __init__(self, address, handler, store: Store):
        super().__init__(address, handler)
        self.store = store
        self.service = Service()


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    default_data = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    data_dir = os.environ.get("DATA_DIR") or default_data
    store = Store(data_dir)
    server = Server(("0.0.0.0", port), Handler, store)
    print(f"exposure stage-1 listening on 0.0.0.0:{port} (data: {data_dir})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    sys.exit(0)


if __name__ == "__main__":
    main()
