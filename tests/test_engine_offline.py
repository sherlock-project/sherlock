import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import sherlock


class FakeSite:
    """A local HTTP server with canned responses per path, recording requests."""

    def __init__(self):
        self.routes = {}
        self.requests = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def _respond(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                site.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": body,
                    }
                )
                route = site.routes.get(self.path.split("?")[0], {})
                delay = route.get("delay", 0)
                if delay:
                    time.sleep(delay)
                self.send_response(route.get("status", 404))
                for name, value in route.get("headers", {}).items():
                    self.send_header(name, value)
                payload = route.get("body", "").encode()
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            do_GET = do_HEAD = do_POST = do_PUT = _respond

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def route(self, path, status=200, body="", headers=None, delay=0):
        self.routes[path] = {"status": status, "body": body, "headers": headers or {}, "delay": delay}


@pytest.fixture()
def fake_site():
    site = FakeSite()
    yield site
    site.close()


def check(fake_site, username="alice", dump_response=False, proxy=None, timeout=5, **site_info):
    """Run one site through sherlock() and return its result dict."""
    info = {"url": fake_site.base + "/{}", "urlMain": fake_site.base, "errorType": "status_code"}
    info.update(copy.deepcopy(site_info))
    results = sherlock(
        username=username,
        site_data={"Fake": info},
        query_notify=QueryNotify(),
        dump_response=dump_response,
        proxy=proxy,
        timeout=timeout,
    )
    return results["Fake"]


def status_of(fake_site, **kwargs):
    return check(fake_site, **kwargs)["status"].status


class TestStatusCode:
    def test_2xx_is_claimed(self, fake_site):
        fake_site.route("/alice", 200)
        assert status_of(fake_site) is QueryStatus.CLAIMED

    def test_404_is_available(self, fake_site):
        assert status_of(fake_site) is QueryStatus.AVAILABLE

    def test_3xx_is_available(self, fake_site):
        fake_site.route("/alice", 302, headers={"Location": "/elsewhere"})
        fake_site.route("/elsewhere", 404)
        assert status_of(fake_site) is QueryStatus.AVAILABLE

    @pytest.mark.parametrize("error_code", [200, [200, 410]])
    def test_error_code_marks_a_2xx_as_available(self, fake_site, error_code):
        fake_site.route("/alice", 200)
        assert status_of(fake_site, errorCode=error_code) is QueryStatus.AVAILABLE

    def test_error_code_list_does_not_hide_other_codes(self, fake_site):
        fake_site.route("/alice", 200)
        assert status_of(fake_site, errorCode=[404, 410]) is QueryStatus.CLAIMED

    def test_uses_head_by_default(self, fake_site):
        fake_site.route("/alice", 200)
        check(fake_site)
        assert [r["method"] for r in fake_site.requests] == ["HEAD"]


class TestMessage:
    def test_missing_message_is_claimed(self, fake_site):
        fake_site.route("/alice", 200, body="profile page")
        assert status_of(fake_site, errorType="message", errorMsg="no such user") is QueryStatus.CLAIMED

    def test_error_message_is_available(self, fake_site):
        fake_site.route("/alice", 200, body="<h1>no such user</h1>")
        assert status_of(fake_site, errorType="message", errorMsg="no such user") is QueryStatus.AVAILABLE

    @pytest.mark.parametrize(
        "body,expected",
        [
            ("Not Found", QueryStatus.AVAILABLE),
            ("User does not exist", QueryStatus.AVAILABLE),
            ("profile page", QueryStatus.CLAIMED),
        ],
    )
    def test_error_message_list(self, fake_site, body, expected):
        fake_site.route("/alice", 200, body=body)
        assert (
            status_of(fake_site, errorType="message", errorMsg=["Not Found", "User does not exist"])
            is expected
        )

    def test_uses_get(self, fake_site):
        fake_site.route("/alice", 200, body="profile page")
        check(fake_site, errorType="message", errorMsg="no such user")
        assert [r["method"] for r in fake_site.requests] == ["GET"]


class TestResponseUrl:
    def test_redirects_are_not_followed(self, fake_site):
        fake_site.route("/alice", 302, headers={"Location": "/missing"})
        fake_site.route("/missing", 200, body="home")
        result = check(fake_site, errorType="response_url", errorUrl=fake_site.base + "/missing")
        assert result["status"].status is QueryStatus.AVAILABLE
        assert [r["path"] for r in fake_site.requests] == ["/alice"]

    def test_2xx_is_claimed(self, fake_site):
        fake_site.route("/alice", 200, body="profile")
        assert status_of(fake_site, errorType="response_url", errorUrl=fake_site.base + "/missing") is QueryStatus.CLAIMED


class TestCombinedErrorTypes:
    def test_message_and_status_code_both_must_agree_on_claimed(self, fake_site):
        fake_site.route("/alice", 200, body="profile page")
        status = status_of(fake_site, errorType=["message", "status_code"], errorMsg="no such user")
        assert status is QueryStatus.CLAIMED

    def test_message_found_wins_over_a_2xx(self, fake_site):
        fake_site.route("/alice", 200, body="no such user")
        status = status_of(fake_site, errorType=["message", "status_code"], errorMsg="no such user")
        assert status is QueryStatus.AVAILABLE

    def test_status_code_failing_wins_over_a_clean_page(self, fake_site):
        fake_site.route("/alice", 404, body="profile page")
        status = status_of(fake_site, errorType=["message", "status_code"], errorMsg="no such user")
        assert status is QueryStatus.AVAILABLE


class TestRequestShape:
    def test_regex_check_rejects_the_username_without_a_request(self, fake_site):
        result = check(fake_site, username="a b", regexCheck="^[a-z]+$")
        assert result["status"].status is QueryStatus.ILLEGAL
        assert fake_site.requests == []

    def test_regex_check_lets_a_valid_username_through(self, fake_site):
        fake_site.route("/alice", 200)
        assert status_of(fake_site, regexCheck="^[a-z]+$") is QueryStatus.CLAIMED

    def test_url_probe_is_requested_but_url_user_is_the_profile_page(self, fake_site):
        fake_site.route("/api/alice", 200)
        result = check(fake_site, urlProbe=fake_site.base + "/api/{}")
        assert result["status"].status is QueryStatus.CLAIMED
        assert [r["path"] for r in fake_site.requests] == ["/api/alice"]
        assert result["url_user"] == fake_site.base + "/alice"

    @pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT"])
    def test_request_method(self, fake_site, method):
        fake_site.route("/alice", 200)
        check(fake_site, request_method=method)
        assert [r["method"] for r in fake_site.requests] == [method]

    def test_request_payload_is_sent_as_json_with_the_username(self, fake_site):
        fake_site.route("/alice", 200)
        check(
            fake_site,
            request_method="POST",
            request_payload={"query": "{}", "nested": ["x-{}"]},
        )
        sent = fake_site.requests[0]
        assert json.loads(sent["body"]) == {"query": "alice", "nested": ["x-alice"]}
        assert sent["headers"]["Content-Type"] == "application/json"

    def test_unsupported_request_method_raises(self, fake_site):
        with pytest.raises(RuntimeError, match="Unsupported request_method"):
            check(fake_site, request_method="DELETE")

    def test_custom_headers_are_sent_and_override_the_user_agent(self, fake_site):
        fake_site.route("/alice", 200)
        check(fake_site, headers={"User-Agent": "custom-agent", "X-Test": "1"})
        headers = {k.lower(): v for k, v in fake_site.requests[0]["headers"].items()}
        assert headers["user-agent"] == "custom-agent"
        assert headers["x-test"] == "1"

    def test_default_user_agent_is_a_browser(self, fake_site):
        fake_site.route("/alice", 200)
        check(fake_site)
        headers = {k.lower(): v for k, v in fake_site.requests[0]["headers"].items()}
        assert headers["user-agent"].startswith("Mozilla/5.0")

    def test_space_in_the_username_is_percent_encoded_in_the_url(self, fake_site):
        fake_site.route("/a%20b", 200)
        result = check(fake_site, username="a b")
        assert result["url_user"].endswith("/a%20b")
        assert result["status"].status is QueryStatus.CLAIMED

    def test_proxy_receives_the_request(self, fake_site):
        fake_site.route("http://example.invalid/alice", 200)
        result = check(
            fake_site,
            url="http://example.invalid/{}",
            urlMain="http://example.invalid",
            proxy=fake_site.base,
        )
        assert result["status"].status is QueryStatus.CLAIMED
        assert fake_site.requests[0]["path"] == "http://example.invalid/alice"


class TestFailures:
    @pytest.mark.parametrize(
        "body",
        [
            '<span id="challenge-error-text">',
            "AwsWafIntegration.forceRefreshToken",
        ],
    )
    def test_waf_fingerprint_is_reported_as_waf(self, fake_site, body):
        fake_site.route("/alice", 200, body=body)
        assert status_of(fake_site, errorType="message", errorMsg="no such user") is QueryStatus.WAF

    def test_timeout_is_unknown(self, fake_site):
        fake_site.route("/alice", 200, delay=2)
        result = check(fake_site, timeout=0.5)
        assert result["status"].status is QueryStatus.UNKNOWN
        assert result["status"].context == "Timeout Error"

    def test_refused_connection_is_unknown(self, fake_site):
        info = {"url": "http://127.0.0.1:1/{}", "urlMain": "http://127.0.0.1:1"}
        result = check(fake_site, **info)
        assert result["status"].status is QueryStatus.UNKNOWN
        assert result["status"].context == "Error Connecting"

    def test_unknown_error_type_is_unknown(self, fake_site):
        fake_site.route("/alice", 200)
        result = check(fake_site, errorType="telepathy")
        assert result["status"].status is QueryStatus.UNKNOWN
        assert "telepathy" in result["status"].context


class TestConnectTimeout:
    @pytest.fixture()
    def sent_timeouts(self, monkeypatch):
        """Record the timeout of every request instead of sending it."""
        timeouts = []

        def send(self, request, **kwargs):
            timeouts.append(kwargs["timeout"])
            raise requests.exceptions.ConnectTimeout()

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
        monkeypatch.setattr("sherlock_project.sherlock.getproxies", dict)
        return timeouts

    @pytest.mark.parametrize("timeout, expected", [(60, (10, 60)), (5, (5, 5)), (None, None)])
    def test_connecting_gets_at_most_ten_seconds(self, fake_site, sent_timeouts, timeout, expected):
        result = check(fake_site, timeout=timeout)
        assert sent_timeouts == [expected]
        assert result["status"].context == "Timeout Error"

    def test_proxy_keeps_the_full_timeout(self, fake_site, sent_timeouts):
        check(fake_site, timeout=60, proxy="socks5://127.0.0.1:9050")
        assert sent_timeouts == [60]

    def test_proxy_from_the_environment_keeps_the_full_timeout(self, fake_site, sent_timeouts, monkeypatch):
        monkeypatch.setattr("sherlock_project.sherlock.getproxies", lambda: {"https": "http://127.0.0.1:8118"})
        check(fake_site, timeout=60)
        assert sent_timeouts == [60]

    def test_slow_answer_is_still_awaited(self, fake_site, monkeypatch):
        monkeypatch.setattr("sherlock_project.sherlock.CONNECT_TIMEOUT", 0.5)
        fake_site.route("/alice", 200, delay=1.5)
        assert status_of(fake_site) is QueryStatus.CLAIMED


class TestResultFields:
    def test_result_carries_the_http_status_and_the_urls(self, fake_site):
        fake_site.route("/alice", 200, body="profile")
        result = check(fake_site)
        assert result["http_status"] == 200
        assert result["url_main"] == fake_site.base
        assert result["url_user"] == fake_site.base + "/alice"

    def test_response_time_is_recorded(self, fake_site):
        fake_site.route("/alice", 200)
        assert check(fake_site)["status"].query_time is not None

    def test_dump_response_prints_the_verdict(self, fake_site, capsys):
        fake_site.route("/alice", 200, body="profile page")
        check(fake_site, errorType="message", errorMsg="no such user", dump_response=True)
        out = capsys.readouterr().out
        assert "TARGET NAME   : Fake" in out
        assert "profile page" in out
        assert "VERDICT       : Claimed" in out
