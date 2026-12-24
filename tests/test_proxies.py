"""Tests for the proxy support: parsing, validation, rotation and reporting."""
import builtins
import copy
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sherlock_project import proxies
from sherlock_project import sherlock as sherlock_module
from sherlock_project.notify import QueryNotify
from sherlock_project.proxies import (
    ProxyPool,
    ProxySpecError,
    load_proxy_pool,
    load_proxy_specs,
    parse_proxy,
    read_proxy_file,
    redact_proxy_credentials,
    unique_specs,
)
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import sherlock


class RecordingProxy:
    """A local HTTP server used as a proxy, recording the URLs asked for."""

    def __init__(self, status=200, body="", delay=0):
        self.status = status
        self.body = body
        self.delay = delay
        self.requests = []
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                proxy.requests.append(self.path)
                if proxy.delay:
                    time.sleep(proxy.delay)
                payload = proxy.body.encode()
                self.send_response(proxy.status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    # The client gave up first (the timeout test).
                    pass

            do_HEAD = do_GET

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def proxy_one():
    server = RecordingProxy()
    yield server
    server.close()


@pytest.fixture()
def proxy_two():
    server = RecordingProxy()
    yield server
    server.close()


class TestParseProxy:
    @pytest.mark.parametrize(
        "text, scheme, host, port, username, password",
        [
            ("socks5://127.0.0.1:1080", "socks5", "127.0.0.1", 1080, None, None),
            ("http://proxy.example:8080", "http", "proxy.example", 8080, None, None),
            ("https://proxy.example", "https", "proxy.example", 443, None, None),
            ("socks4://proxy.example", "socks4", "proxy.example", 1080, None, None),
            ("socks5h://proxy.example", "socks5h", "proxy.example", 1080, None, None),
            ("socks5://alice:secret@proxy.example:1080", "socks5", "proxy.example", 1080, "alice", "secret"),
            ("socks5://alice@proxy.example:1080", "socks5", "proxy.example", 1080, "alice", None),
            ("proxy.example:8080", "http", "proxy.example", 8080, None, None),
            ("PROXY.example:3128", "http", "proxy.example", 3128, None, None),
            ("http://[::1]:8080", "http", "::1", 8080, None, None),
            ("  socks5://127.0.0.1:1080  ", "socks5", "127.0.0.1", 1080, None, None),
        ],
    )
    def test_a_usable_proxy_is_parsed(self, text, scheme, host, port, username, password):
        spec = parse_proxy(text)
        assert spec.scheme == scheme
        assert spec.host == host
        assert spec.port == port
        assert spec.username == username
        assert spec.password == password

    def test_a_trailing_slash_is_allowed(self):
        assert parse_proxy("http://proxy.example:8080/").port == 8080

    def test_the_original_text_is_kept_for_requests(self):
        spec = parse_proxy("socks5://alice:secret@proxy.example:1080")
        assert spec.proxies == {
            "http": "socks5://alice:secret@proxy.example:1080",
            "https": "socks5://alice:secret@proxy.example:1080",
        }

    def test_a_percent_encoded_password_is_decoded_for_the_spec_only(self):
        spec = parse_proxy("http://alice:p%40ss@proxy.example:8080")
        assert spec.password == "p@ss"
        assert spec.proxies["https"] == "http://alice:p%40ss@proxy.example:8080"

    @pytest.mark.parametrize(
        "text, reason",
        [
            ("", "must not be empty"),
            ("   ", "must not be empty"),
            ("http://", "has no host"),
            ("socks5://", "has no host"),
            ("ftp://proxy.example:21", "unsupported scheme"),
            ("proxy.example:notaport", "invalid port"),
            ("proxy.example:99999", "invalid port"),
            ("proxy.example:0", "invalid port"),
            ("http://proxy.example:8080/path", "path, query or fragment"),
            ("http://proxy.example:8080?x=1", "path, query or fragment"),
            ("http://proxy.example:8080#frag", "path, query or fragment"),
            ("http://proxy example:8080", "contains whitespace"),
            ("http://:secret@proxy.example:8080", "password but no user name"),
        ],
    )
    def test_an_unusable_proxy_is_rejected(self, text, reason):
        with pytest.raises(ProxySpecError) as caught:
            parse_proxy(text)
        assert reason in str(caught.value)

    def test_a_non_string_is_rejected(self):
        with pytest.raises(ProxySpecError, match="must be a string"):
            parse_proxy(1080)

    def test_the_error_message_never_carries_the_password(self):
        with pytest.raises(ProxySpecError) as caught:
            parse_proxy("http://alice:hunter2@proxy.example:8080/path")
        message = str(caught.value)
        assert "hunter2" not in message
        assert "alice" not in message
        assert "http://***@proxy.example:8080/path" in message

    def test_supported_schemes_are_the_ones_requests_can_use(self):
        assert set(proxies.SUPPORTED_SCHEMES) == {
            "http", "https", "socks4", "socks4a", "socks5", "socks5h",
        }


class TestRedaction:
    @pytest.mark.parametrize(
        "proxy, expected",
        [
            ("socks5://127.0.0.1:1080", "socks5://127.0.0.1:1080"),
            ("socks5://alice:secret@127.0.0.1:1080", "socks5://***@127.0.0.1:1080"),
            ("alice:secret@proxy.example:8080", "***@proxy.example:8080"),
            ("socks5://alice:p@ss@127.0.0.1:1080", "socks5://***@127.0.0.1:1080"),
        ],
    )
    def test_credentials_are_masked(self, proxy, expected):
        assert redact_proxy_credentials(proxy) == expected

    def test_a_spec_prints_without_its_credentials(self):
        spec = parse_proxy("socks5://alice:hunter2@proxy.example:1080")
        assert "hunter2" not in str(spec)
        assert "hunter2" not in repr(spec)
        assert str(spec) == "socks5://***@proxy.example:1080"

    def test_the_redaction_helper_is_still_importable_from_sherlock(self):
        # Callers and tests imported it from sherlock before it moved.
        assert sherlock_module.redact_proxy_credentials("http://a:b@h:1") == "http://***@h:1"


class TestProxyFile:
    def test_lines_comments_and_blanks_are_read_in_order(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text(
            "# the fast one\n"
            "socks5://127.0.0.1:1080\n"
            "\n"
            "   \n"
            "  # a comment with leading spaces\n"
            "http://proxy.example:8080\n",
            encoding="utf-8",
        )
        assert read_proxy_file(str(path)) == [
            "socks5://127.0.0.1:1080",
            "http://proxy.example:8080",
        ]

    def test_a_byte_order_mark_is_ignored(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_bytes(b"\xef\xbb\xbfsocks5://127.0.0.1:1080\n")
        assert read_proxy_file(str(path)) == ["socks5://127.0.0.1:1080"]

    def test_windows_line_endings_are_read(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_bytes(b"socks5://127.0.0.1:1080\r\nhttp://proxy.example:8080\r\n")
        assert read_proxy_file(str(path)) == [
            "socks5://127.0.0.1:1080",
            "http://proxy.example:8080",
        ]

    def test_a_missing_file_is_reported_with_its_path(self, tmp_path):
        with pytest.raises(ProxySpecError, match="not found"):
            read_proxy_file(str(tmp_path / "absent.txt"))

    def test_a_directory_is_reported(self, tmp_path):
        with pytest.raises(ProxySpecError, match="is a directory"):
            read_proxy_file(str(tmp_path))

    def test_a_directory_is_reported_even_when_open_raises_permission_error(
        self, tmp_path, monkeypatch
    ):
        """Windows refuses to open a directory with PermissionError, not IsADirectoryError."""
        real_open = builtins.open

        def refuse_directories(path, *args, **kwargs):
            if str(path) == str(tmp_path):
                raise PermissionError(13, "Permission denied", str(tmp_path))
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", refuse_directories)
        with pytest.raises(ProxySpecError, match="is a directory"):
            read_proxy_file(str(tmp_path))

    def test_a_file_that_is_not_utf8_is_reported(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_bytes(b"socks5://\xff\xfe:1080\n")
        with pytest.raises(ProxySpecError, match="not valid UTF-8"):
            read_proxy_file(str(path))


class TestLoadSpecs:
    def test_values_and_file_are_combined_in_that_order(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text("http://from-file.example:8080\n", encoding="utf-8")
        specs = load_proxy_specs(["socks5://127.0.0.1:1080"], str(path))
        assert [spec.host for spec in specs] == ["127.0.0.1", "from-file.example"]

    def test_the_same_proxy_written_twice_is_kept_once(self):
        specs = load_proxy_specs(
            ["socks5://127.0.0.1:1080", "socks5://127.0.0.1:1080", "socks5://127.0.0.1:1080/"]
        )
        assert len(specs) == 1

    def test_the_same_host_on_a_different_scheme_is_a_different_proxy(self):
        specs = load_proxy_specs(["socks5://127.0.0.1:1080", "127.0.0.1:1080"])
        assert len(specs) == 2

    def test_two_proxies_that_differ_only_in_credentials_are_both_kept(self):
        specs = load_proxy_specs(
            ["socks5://alice:a@127.0.0.1:1080", "socks5://bob:b@127.0.0.1:1080"]
        )
        assert len(specs) == 2

    def test_a_path_given_to_proxy_is_pointed_at_proxy_file(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text("socks5://127.0.0.1:1080\n", encoding="utf-8")
        with pytest.raises(ProxySpecError, match="pass it with --proxy-file"):
            load_proxy_specs([str(path)])

    def test_an_empty_file_is_an_error(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text("# nothing but a comment\n", encoding="utf-8")
        with pytest.raises(ProxySpecError, match="no proxies were given"):
            load_proxy_specs([], str(path))

    def test_no_proxies_at_all_is_an_error(self):
        with pytest.raises(ProxySpecError, match="no proxies were given"):
            load_proxy_specs([])

    def test_a_pool_is_built_from_values_and_a_file(self, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text("http://from-file.example:8080\n", encoding="utf-8")
        pool = load_proxy_pool(["socks5://127.0.0.1:1080"], str(path))
        assert len(pool) == 2

    def test_unique_specs_keeps_the_first_written_form(self):
        first = parse_proxy("socks5://127.0.0.1:1080")
        second = parse_proxy("socks5://127.0.0.1:1080")
        assert unique_specs([first, second]) == [first]


class TestProxyPool:
    def test_a_pool_needs_at_least_one_proxy(self):
        with pytest.raises(ValueError, match="at least one proxy"):
            ProxyPool([])

    def test_a_pool_needs_a_sensible_failure_limit(self):
        with pytest.raises(ValueError, match="at least 1"):
            ProxyPool([parse_proxy("socks5://127.0.0.1:1080")], max_consecutive_failures=0)

    def test_rotation_walks_the_proxies_in_order_and_starts_over(self):
        pool = ProxyPool(
            [parse_proxy("socks5://a.example:1080"), parse_proxy("socks5://b.example:1080")]
        )
        assert [pool.next().host for _ in range(5)] == [
            "a.example", "b.example", "a.example", "b.example", "a.example",
        ]

    def test_one_proxy_is_handed_out_every_time(self):
        pool = ProxyPool([parse_proxy("socks5://a.example:1080")])
        assert {pool.next().host for _ in range(4)} == {"a.example"}
        assert pool.requests_made == 4

    def test_a_proxy_is_quarantined_after_the_limit(self):
        bad = parse_proxy("socks5://bad.example:1080")
        good = parse_proxy("socks5://good.example:1080")
        pool = ProxyPool([bad, good], max_consecutive_failures=2)
        pool.report(bad, ok=False)
        assert pool.available() == 2
        pool.report(bad, ok=False)
        assert pool.available() == 1
        assert pool.quarantined() == [bad]
        assert [pool.next().host for _ in range(4)] == ["good.example"] * 4

    def test_a_success_puts_a_proxy_back(self):
        bad = parse_proxy("socks5://bad.example:1080")
        pool = ProxyPool([bad], max_consecutive_failures=1)
        pool.report(bad, ok=False)
        assert pool.available() == 0
        pool.report(bad, ok=True)
        assert pool.available() == 1
        assert pool.failures(bad) == 0

    def test_a_failure_that_is_not_in_a_row_does_not_quarantine(self):
        bad = parse_proxy("socks5://bad.example:1080")
        pool = ProxyPool([bad], max_consecutive_failures=2)
        pool.report(bad, ok=False)
        pool.report(bad, ok=True)
        pool.report(bad, ok=False)
        assert pool.available() == 1

    def test_a_fully_quarantined_pool_starts_over_instead_of_going_direct(self):
        bad = parse_proxy("socks5://bad.example:1080")
        pool = ProxyPool([bad], max_consecutive_failures=1)
        pool.report(bad, ok=False)
        assert pool.available() == 0
        assert pool.next() is bad
        assert pool.restarts == 1
        assert pool.available() == 1

    def test_reporting_a_proxy_the_pool_does_not_hold_is_ignored(self):
        pool = ProxyPool([parse_proxy("socks5://a.example:1080")])
        pool.report(parse_proxy("socks5://elsewhere.example:1080"), ok=False)
        assert pool.available() == 1

    def test_the_pool_is_thread_safe(self):
        pool = ProxyPool(
            [parse_proxy(f"socks5://p{index}.example:1080") for index in range(3)]
        )
        counts = {}
        lock = threading.Lock()

        def worker():
            for _ in range(50):
                host = pool.next().host
                with lock:
                    counts[host] = counts.get(host, 0) + 1

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert pool.requests_made == 400
        assert sum(counts.values()) == 400
        assert set(counts) == {"p0.example", "p1.example", "p2.example"}

    def test_the_summary_names_a_quarantined_proxy(self):
        bad = parse_proxy("socks5://bad.example:1080")
        good = parse_proxy("socks5://good.example:1080")
        pool = ProxyPool([bad, good], max_consecutive_failures=1)
        assert pool.summary() == "2 proxies"
        pool.report(bad, ok=False)
        assert "1 taken out of rotation after 1 failures" in pool.summary()

    def test_a_single_proxy_summary_is_singular(self):
        assert ProxyPool([parse_proxy("socks5://a.example:1080")]).summary() == "1 proxy"

    def test_the_pool_can_be_iterated_for_display(self):
        specs = [parse_proxy("socks5://a.example:1080"), parse_proxy("socks5://b.example:1080")]
        assert list(ProxyPool(specs)) == specs


def run_sites(site_data, username="alice", proxy=None, proxies=None, timeout=5):
    return sherlock(
        username=username,
        site_data=copy.deepcopy(site_data),
        query_notify=QueryNotify(),
        proxy=proxy,
        proxies=proxies,
        timeout=timeout,
    )


def one_site(name, url):
    return {name: {"url": url, "urlMain": url.rsplit("/", 1)[0], "errorType": "status_code"}}


class TestEngineRotation:
    def test_every_request_goes_through_the_single_proxy(self, proxy_one):
        results = run_sites(
            {
                **one_site("One", "http://example.invalid/{}"),
                **one_site("Two", "http://example.invalid/{}"),
                **one_site("Three", "http://example.invalid/{}"),
            },
            proxy=proxy_one.url,
        )
        assert all(result["status"].status is QueryStatus.CLAIMED for result in results.values())
        assert len(proxy_one.requests) == 3

    def test_requests_are_spread_over_both_proxies(self, proxy_one, proxy_two):
        results = run_sites(
            {
                **one_site("One", "http://example.invalid/{}"),
                **one_site("Two", "http://example.invalid/{}"),
                **one_site("Three", "http://example.invalid/{}"),
                **one_site("Four", "http://example.invalid/{}"),
            },
            proxy=[proxy_one.url, proxy_two.url],
        )
        assert all(result["status"].status is QueryStatus.CLAIMED for result in results.values())
        assert len(proxy_one.requests) == 2
        assert len(proxy_two.requests) == 2

    def test_a_proxy_list_can_be_given_on_its_own_argument(self, proxy_one, proxy_two):
        run_sites(
            {
                **one_site("One", "http://example.invalid/{}"),
                **one_site("Two", "http://example.invalid/{}"),
            },
            proxies=[proxy_one.url, proxy_two.url],
        )
        assert len(proxy_one.requests) == 1
        assert len(proxy_two.requests) == 1

    def test_no_proxy_means_a_direct_request(self, proxy_one):
        result = run_sites(one_site("One", "http://example.invalid/{}"))
        assert result["One"]["status"].status is QueryStatus.UNKNOWN
        assert proxy_one.requests == []

    def test_a_refused_proxy_names_the_redacted_proxy_in_the_result(self):
        result = run_sites(
            one_site("One", "http://example.invalid/{}"),
            proxy="http://alice:hunter2@127.0.0.1:1",
        )
        context = result["One"]["status"].context
        assert context == "Proxy Error via http://***@127.0.0.1:1"
        assert "hunter2" not in context

    def test_a_dead_proxy_is_taken_out_for_the_next_username(self, proxy_one):
        dead = parse_proxy("http://127.0.0.1:1")
        live = parse_proxy(proxy_one.url)
        pool = ProxyPool([dead, live], max_consecutive_failures=1)

        first = run_sites(one_site("One", "http://example.invalid/{}"), proxy=pool)
        assert first["One"]["status"].status is QueryStatus.UNKNOWN
        assert pool.quarantined() == [dead]

        second = run_sites(one_site("One", "http://example.invalid/{}"), proxy=pool)
        assert second["One"]["status"].status is QueryStatus.CLAIMED
        assert len(proxy_one.requests) == 1

    def test_a_timeout_is_not_counted_against_the_proxy(self):
        slow = RecordingProxy(delay=0.5)
        try:
            pool = ProxyPool([parse_proxy(slow.url)], max_consecutive_failures=1)
            result = run_sites(
                one_site("One", "http://example.invalid/{}"),
                proxy=pool,
                timeout=0.05,
            )
        finally:
            slow.close()
        assert result["One"]["status"].status is QueryStatus.UNKNOWN
        assert result["One"]["status"].context == "Timeout Error"
        assert pool.quarantined() == []

    def test_a_bad_proxy_is_rejected_before_any_request(self, proxy_one):
        with pytest.raises(ProxySpecError, match="unsupported scheme"):
            run_sites(one_site("One", "http://example.invalid/{}"), proxy="ftp://127.0.0.1:21")
        assert proxy_one.requests == []


def run_cli(monkeypatch, capsys, argv, results=None):
    """Run main() with the network and the query stubbed out."""
    monkeypatch.setattr(sherlock_module.requests, "get", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    captured = {}

    def fake_sherlock(username, site_data, query_notify, **kwargs):
        captured.update(kwargs)
        return results if results is not None else {}

    monkeypatch.setattr(sherlock_module, "sherlock", fake_sherlock)
    monkeypatch.setattr(sys, "argv", ["sherlock", "--local"] + argv)
    sherlock_module.main()
    return captured, capsys.readouterr().out


class TestCommandLine:
    def test_one_proxy_prints_the_old_line_without_credentials(self, monkeypatch, capsys):
        _, out = run_cli(
            monkeypatch, capsys, ["--proxy", "socks5://alice:hunter2@127.0.0.1:1080", "someuser"]
        )
        assert "Using the proxy: socks5://***@127.0.0.1:1080" in out
        assert "hunter2" not in out

    def test_several_proxies_are_listed_redacted(self, monkeypatch, capsys):
        _, out = run_cli(
            monkeypatch,
            capsys,
            [
                "--proxy", "socks5://alice:hunter2@127.0.0.1:1080",
                "--proxy", "http://proxy.example:8080",
                "someuser",
            ],
        )
        assert "Using proxies:" in out
        assert "  socks5://***@127.0.0.1:1080" in out
        assert "  http://proxy.example:8080" in out
        assert "2 proxies" in out
        assert "hunter2" not in out

    def test_a_proxy_file_is_read_and_rotated_over(self, monkeypatch, capsys, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text("socks5://127.0.0.1:1080\nhttp://proxy.example:8080\n", encoding="utf-8")
        captured, out = run_cli(monkeypatch, capsys, ["--proxy-file", str(path), "someuser"])
        assert "Using proxies:" in out
        assert len(captured["proxy"]) == 2

    def test_a_proxy_and_a_proxy_file_are_combined(self, monkeypatch, capsys, tmp_path):
        path = tmp_path / "proxies.txt"
        path.write_text("http://proxy.example:8080\n", encoding="utf-8")
        captured, _ = run_cli(
            monkeypatch,
            capsys,
            ["--proxy", "socks5://127.0.0.1:1080", "--proxy-file", str(path), "someuser"],
        )
        assert len(captured["proxy"]) == 2

    def test_no_proxy_passes_nothing_down(self, monkeypatch, capsys):
        captured, out = run_cli(monkeypatch, capsys, ["someuser"])
        assert captured["proxy"] is None
        assert "Using" not in out

    @pytest.mark.parametrize(
        "value, reason",
        [
            ("ftp://127.0.0.1:21", "unsupported scheme"),
            ("127.0.0.1:notaport", "invalid port"),
            ("http://", "has no host"),
        ],
    )
    def test_an_unusable_proxy_stops_the_run_before_any_request(
        self, monkeypatch, capsys, value, reason
    ):
        with pytest.raises(SystemExit) as caught:
            run_cli(monkeypatch, capsys, ["--proxy", value, "someuser"])
        assert caught.value.code == 2
        assert reason in capsys.readouterr().err

    def test_a_bad_proxy_error_does_not_print_the_password(self, monkeypatch, capsys):
        with pytest.raises(SystemExit):
            run_cli(
                monkeypatch,
                capsys,
                ["--proxy", "ftp://alice:hunter2@127.0.0.1:21", "someuser"],
            )
        assert "hunter2" not in capsys.readouterr().err

    def test_a_missing_proxy_file_stops_the_run(self, monkeypatch, capsys, tmp_path):
        with pytest.raises(SystemExit) as caught:
            run_cli(
                monkeypatch,
                capsys,
                ["--proxy-file", str(tmp_path / "absent.txt"), "someuser"],
            )
        assert caught.value.code == 2
        assert "not found" in capsys.readouterr().err
