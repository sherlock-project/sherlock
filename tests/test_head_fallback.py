import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import sherlock


class _Handler(BaseHTTPRequestHandler):
    # HEAD is rejected like on servers that only route GET; GET answers
    # 200 for /claimed and 404 for everything else.
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.server.methods.append("HEAD")
        self.send_response(self.server.head_status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.server.methods.append("GET")
        status = 200 if self.path == "/claimed" else 404
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.methods = []
    srv.head_status = 405
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _check(server, username, **extra):
    base = f"http://127.0.0.1:{server.server_address[1]}"
    site = {"url": base + "/{}", "urlMain": base, "errorType": "status_code", **extra}
    result = sherlock(username, {"Fake": site}, QueryNotify(), timeout=5)
    return result["Fake"]["status"].status


def test_claimed_profile_found_when_head_is_not_allowed(server):
    assert _check(server, "claimed") is QueryStatus.CLAIMED
    assert server.methods == ["HEAD", "GET"]


def test_missing_profile_is_still_available_after_fallback(server):
    assert _check(server, "nobody") is QueryStatus.AVAILABLE


def test_head_501_also_falls_back(server):
    server.head_status = 501
    assert _check(server, "claimed") is QueryStatus.CLAIMED


def test_normal_head_response_is_not_retried(server):
    server.head_status = 200
    assert _check(server, "claimed") is QueryStatus.CLAIMED
    assert server.methods == ["HEAD"]


def test_explicit_head_method_is_respected(server):
    assert _check(server, "claimed", request_method="HEAD") is QueryStatus.AVAILABLE
    assert server.methods == ["HEAD"]


@pytest.mark.parametrize("error_type", ["message", "response_url"])
def test_non_status_code_sites_never_use_head(server, error_type):
    # message and response_url sites default to GET, so the HEAD fallback
    # never applies to them.
    extra = {"errorType": error_type}
    if error_type == "message":
        extra["errorMsg"] = "not found"
    else:
        extra["errorUrl"] = "http://127.0.0.1/missing"
    base = f"http://127.0.0.1:{server.server_address[1]}"
    site = {"url": base + "/{}", "urlMain": base, **extra}
    sherlock("claimed", {"Fake": site}, QueryNotify(), timeout=5)
    assert server.methods == ["GET"]
