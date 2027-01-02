import gzip
import threading
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sherlock_project import sherlock as sherlock_mod
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import sherlock


class _SizeLimitServer:
    def __init__(self):
        self.routes = {}
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                route = server_ref.routes.get(self.path, {"status": 404, "body": b""})
                self.send_response(route.get("status", 200))
                for k, v in route.get("headers", {}).items():
                    self.send_header(k, v)
                body = route.get("body", b"")
                if "Content-Length" not in route.get("headers", {}):
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            do_GET = do_HEAD = _handle

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def route(self, path, status=200, body=b"", headers=None):
        self.routes[path] = {"status": status, "body": body, "headers": headers or {}}


@pytest.fixture()
def size_server():
    srv = _SizeLimitServer()
    yield srv
    srv.close()


def test_gzip_bomb_is_aborted_with_bounded_memory(size_server):
    # 64 MiB of NULs compresses to ~64 KiB on the wire, reproducing the DMOJ
    # gzip expansion issue without requiring gigabytes of RAM.
    gzip_bomb = gzip.compress(b"\x00" * (64 * 1024 * 1024))
    assert len(gzip_bomb) < 128 * 1024
    size_server.route("/user/alice", status=302, headers={"Location": "/bomb"})
    size_server.route(
        "/bomb",
        status=200,
        body=gzip_bomb,
        headers={"Content-Encoding": "gzip", "Content-Type": "text/html"},
    )
    size_server.route("/ok/alice", status=200, body=b"profile page")

    site_data = {
        "BombSite": {
            "url": size_server.base + "/user/{}",
            "urlMain": size_server.base,
            "errorType": "message",
            "errorMsg": "No such user",
        },
        "HealthySite": {
            "url": size_server.base + "/ok/{}",
            "urlMain": size_server.base,
            "errorType": "message",
            "errorMsg": "No such user",
        },
    }

    tracemalloc.start()
    try:
        results = sherlock("alice", site_data, QueryNotify(), timeout=10)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert results["BombSite"]["status"].status is QueryStatus.UNKNOWN
    assert results["BombSite"]["status"].context == "Response Too Large"
    assert results["HealthySite"]["status"].status is QueryStatus.CLAIMED
    # Peak Python allocation must remain far below the 64 MiB uncompressed size.
    assert peak < 24 * 1024 * 1024


def test_uncompressed_oversized_response_is_rejected(size_server, monkeypatch):
    monkeypatch.setattr(sherlock_mod, "MAX_RESPONSE_BYTES", 1024)
    size_server.route("/big/alice", status=200, body=b"x" * 2048)
    size_server.route("/exact/alice", status=200, body=b"x" * 1024)

    site_data = {
        "TooBig": {
            "url": size_server.base + "/big/{}",
            "urlMain": size_server.base,
            "errorType": "message",
            "errorMsg": "Not found",
        },
        "AtLimit": {
            "url": size_server.base + "/exact/{}",
            "urlMain": size_server.base,
            "errorType": "message",
            "errorMsg": "Not found",
        },
    }

    results = sherlock("alice", site_data, QueryNotify(), timeout=5)
    assert results["TooBig"]["status"].status is QueryStatus.UNKNOWN
    assert results["TooBig"]["status"].context == "Response Too Large"
    assert results["AtLimit"]["status"].status is QueryStatus.CLAIMED


def test_head_request_with_large_content_length_succeeds(size_server):
    size_server.route(
        "/head/alice",
        status=200,
        body=b"",
        headers={"Content-Length": str(2 * 1024 * 1024 * 1024)},
    )
    site_data = {
        "HeadSite": {
            "url": size_server.base + "/head/{}",
            "urlMain": size_server.base,
            "errorType": "status_code",
        }
    }
    results = sherlock("alice", site_data, QueryNotify(), timeout=5)
    assert results["HeadSite"]["status"].status is QueryStatus.CLAIMED
