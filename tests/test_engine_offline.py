"""Offline tests of the detection engine and exports.

A local HTTP server stands in for the target sites, so every detection
method and failure mode is exercised without touching the internet.
"""

import copy
import csv
import json
import re
import threading
from argparse import ArgumentTypeError
from http.server import ThreadingHTTPServer

import pytest
from fake_sites import FakeSites

from sherlock_project import export
from sherlock_project import sherlock as sherlock_module
from sherlock_project import sites as sites_module
from sherlock_project.notify import QueryNotify, QueryNotifyPrint
from sherlock_project.result import QueryResult, QueryStatus
from sherlock_project.sherlock import parse_version, sherlock
from sherlock_project.sites import SitesInformation


@pytest.fixture(scope="module")
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSites)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def site(base_url, kind, error_type, **extra):
    entry = {
        "url": f"{base_url}/{kind}/{{}}",
        "urlMain": base_url,
        "errorType": error_type,
        "username_claimed": "alice",
    }
    entry.update(extra)
    return entry


def run(site_data, username, **kwargs):
    kwargs.setdefault("timeout", 5)
    return sherlock(username, site_data, QueryNotify(), **kwargs)


def status_of(base_url, entry, username, **kwargs):
    result = run({"Target": entry}, username, **kwargs)["Target"]["status"]
    return result.status, result.context


# --- detection methods -------------------------------------------------------

@pytest.mark.parametrize("username,expected", [
    ("alice", QueryStatus.CLAIMED),
    ("nobody123", QueryStatus.AVAILABLE),
])
def test_status_code_detection(base_url, username, expected):
    assert status_of(base_url, site(base_url, "status", "status_code"), username)[0] is expected


@pytest.mark.parametrize("username,expected", [
    ("alice", QueryStatus.CLAIMED),
    ("nobody123", QueryStatus.AVAILABLE),
])
def test_message_detection(base_url, username, expected):
    entry = site(base_url, "message", "message", errorMsg=["User not found", "other text"])
    assert status_of(base_url, entry, username)[0] is expected


@pytest.mark.parametrize("username,expected", [
    ("alice", QueryStatus.CLAIMED),
    ("nobody123", QueryStatus.AVAILABLE),
])
def test_response_url_detection(base_url, username, expected):
    assert status_of(base_url, site(base_url, "redirect", "response_url"), username)[0] is expected


def test_post_payload_is_interpolated(base_url):
    entry = site(base_url, "api", "message", errorMsg='"taken": false',
                 request_method="POST", request_payload={"name": "{}"})
    assert status_of(base_url, entry, "alice")[0] is QueryStatus.CLAIMED


def test_illegal_username_skips_request(base_url):
    FakeSites.hits.clear()
    entry = site(base_url, "status", "status_code", regexCheck=r"^[a-z]+$")
    assert status_of(base_url, entry, "Bad Name!")[0] is QueryStatus.ILLEGAL
    assert not FakeSites.hits


# --- failure modes that used to produce wrong answers ------------------------

def test_rate_limit_is_not_a_false_positive(base_url):
    # A 429 page lacks the "not found" text: it used to be reported as CLAIMED.
    entry = site(base_url, "ratelimit", "message", errorMsg="User not found")
    status, context = status_of(base_url, entry, "nobody123", retries=0)
    assert status is QueryStatus.UNKNOWN
    assert "429" in context


def test_server_error_is_not_a_false_negative(base_url):
    # A 503 used to be reported as AVAILABLE by status_code sites.
    status, context = status_of(base_url, site(base_url, "down", "status_code"), "alice", retries=0)
    assert status is QueryStatus.UNKNOWN
    assert "503" in context


def test_manifest_error_code_still_wins(base_url):
    # Sites that really answer 503 for a missing user keep working.
    entry = site(base_url, "down", "status_code", errorCode=503)
    assert status_of(base_url, entry, "alice", retries=0)[0] is QueryStatus.AVAILABLE


def test_cloudflare_challenge_header_is_waf(base_url):
    assert status_of(base_url, site(base_url, "waf", "status_code"), "alice")[0] is QueryStatus.WAF


def test_transient_error_is_retried(base_url):
    FakeSites.hits.clear()
    entry = site(base_url, "flaky", "status_code")
    assert status_of(base_url, entry, "alice", retries=1)[0] is QueryStatus.CLAIMED


def test_retries_can_be_disabled(base_url):
    FakeSites.hits.clear()
    entry = site(base_url, "flaky", "status_code")
    assert status_of(base_url, entry, "alice", retries=0)[0] is QueryStatus.UNKNOWN


def test_connection_refused_is_unknown():
    entry = {"url": "http://127.0.0.1:9/{}", "urlMain": "x", "errorType": "status_code",
             "username_claimed": "a"}
    result = run({"Dead": entry}, "alice", retries=0)["Dead"]["status"]
    assert result.status is QueryStatus.UNKNOWN
    assert result.context == "Error Connecting"


def test_site_data_is_not_mutated(base_url):
    site_data = {"A": site(base_url, "status", "status_code"),
                 "B": site(base_url, "message", "message", errorMsg="User not found")}
    before = copy.deepcopy(site_data)
    run(site_data, "alice")
    assert site_data == before


def test_many_sites_in_parallel(base_url):
    site_data = {f"S{i}": site(base_url, "status", "status_code") for i in range(40)}
    results = run(site_data, "alice", max_workers=8)
    assert {r["status"].status for r in results.values()} == {QueryStatus.CLAIMED}


# --- exports ------------------------------------------------------------------

@pytest.fixture()
def results():
    def entry(status, user, http=200, time=0.1234, context=None):
        return {
            "url_main": "https://example.com",
            "url_user": user,
            "http_status": http,
            "response_text": "",
            "status": QueryResult("alice", "x", user, status, query_time=time, context=context),
        }
    return {
        "Found": entry(QueryStatus.CLAIMED, "https://example.com/alice"),
        "Missing": entry(QueryStatus.AVAILABLE, "https://example.com/m", http=404, time=None),
        "Evil<script>": entry(QueryStatus.UNKNOWN, 'https://e.com/"><script>x</script>',
                              context="Rate limited (HTTP 429)"),
    }


def test_json_export(tmp_path, results):
    path = export.output_path("alice", "json", str(tmp_path / "out"))
    export.write_json(path, "alice", results)
    report = json.loads((tmp_path / "out" / "alice.json").read_text(encoding="utf-8"))
    assert report["username"] == "alice"
    assert report["summary"]["Claimed"] == 1
    assert report["summary"]["Unknown"] == 1
    by_site = {r["site"]: r for r in report["results"]}
    assert by_site["Missing"]["response_time_s"] is None
    assert by_site["Found"]["response_time_s"] == 0.123
    assert by_site["Evil<script>"]["context"] == "Rate limited (HTTP 429)"


def test_html_export_escapes_untrusted_values(tmp_path, results):
    path = tmp_path / "alice.html"
    export.write_html(str(path), "<b>alice</b>", results)
    page = path.read_text(encoding="utf-8")
    assert "<script>" not in page
    assert "&lt;b&gt;alice&lt;/b&gt;" in page
    assert 'href="https://example.com/alice"' in page


def test_csv_export_only_found(tmp_path, results):
    path = tmp_path / "alice.csv"
    export.write_csv(str(path), "alice", results, only_found=True)
    rows = list(csv.reader(path.open(encoding="utf-8")))
    assert rows[0] == export.CSV_HEADER
    assert [r[1] for r in rows[1:]] == ["Found"]


def test_xlsx_export_respects_folder_and_missing_times(tmp_path, results):
    pytest.importorskip("pandas")
    openpyxl = pytest.importorskip("openpyxl")
    path = export.output_path("alice", "xlsx", str(tmp_path / "f"))
    export.write_xlsx(path, "alice", results, only_found=False)
    assert (tmp_path / "f" / "alice.xlsx").exists()
    rows = list(openpyxl.load_workbook(path).active.iter_rows(values_only=True))
    assert list(rows[0]) == export.CSV_HEADER
    by_name = {row[1]: row for row in rows[1:]}
    assert len(by_name) == 3
    assert by_name["Found"][3] == '=HYPERLINK("https://example.com/alice")'
    assert by_name["Found"][6] == pytest.approx(0.1234)
    assert by_name["Missing"][6] is None


def test_txt_export(tmp_path, results):
    path = tmp_path / "alice.txt"
    assert export.write_txt(str(path), results) == 1
    assert path.read_text(encoding="utf-8").splitlines() == [
        "https://example.com/alice", "Total Websites Username Detected On : 1"]


# --- notify, versions, manifest loading ---------------------------------------

def test_notify_counts_are_per_instance(capsys):
    for _ in range(2):
        notify = QueryNotifyPrint()
        notify.start("alice")
        notify.update(QueryResult("alice", "A", "u", QueryStatus.CLAIMED))
        notify.update(QueryResult("alice", "B", "u", QueryStatus.UNKNOWN, context="Timeout Error"))
        notify.finish()
        out = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
        assert "with 1 results" in out
        assert "1 errors" in out


@pytest.mark.parametrize("remote,local,newer", [
    ("v0.16.3", "0.16.2", True),
    ("v0.16.2", "0.16.2", False),
    ("v0.16.1", "0.16.2", False),   # used to announce a "downgrade"
    ("v1.0.0", "0.99.9", True),
    ("v0.17.0rc1", "0.16.9", True),
])
def test_parse_version(remote, local, newer):
    assert (parse_version(remote) > parse_version(local)) is newer


def test_manifest_falls_back_to_bundled_copy(monkeypatch, capsys):
    monkeypatch.setattr(sites_module, "MANIFEST_URL", "http://127.0.0.1:9/data.json")
    sites = SitesInformation(honor_exclusions=False)
    assert len(sites) > 100
    assert "Falling back" in capsys.readouterr().err


def test_explicit_manifest_url_does_not_fall_back(monkeypatch):
    with pytest.raises(FileNotFoundError):
        SitesInformation("http://127.0.0.1:9/data.json", honor_exclusions=False)


def test_unclaimed_usernames_are_unique(sites_obj):
    handles = [s.username_unclaimed for s in sites_obj]
    assert len(set(handles)) == len(handles)


def test_cli_rejects_bad_numbers():
    assert sherlock_module.positive_int("3") == 3
    with pytest.raises(ArgumentTypeError):
        sherlock_module.positive_int("0")
    with pytest.raises(ArgumentTypeError):
        sherlock_module.non_negative_int("-1")


# --- export hardening (untrusted manifest / username values) ------------------

def _one(status, url, site="Site"):
    return {site: {
        "url_main": "https://example.com", "url_user": url, "http_status": 200,
        "response_text": "",
        "status": QueryResult("alice", site, url, status, query_time=0.1),
    }}


@pytest.mark.parametrize("url", [
    "javascript:alert(document.domain)",
    "JaVaScRiPt:alert(1)",
    "data:text/html,<script>alert(1)</script>",
])
def test_html_never_links_non_web_schemes(tmp_path, url):
    path = tmp_path / "r.html"
    export.write_html(str(path), "alice", _one(QueryStatus.CLAIMED, url))
    page = path.read_text(encoding="utf-8").lower()
    assert 'href="javascript' not in page
    assert 'href="data' not in page
    assert "<script>" not in page


def test_xlsx_neutralises_formula_injection(tmp_path):
    pytest.importorskip("pandas")
    openpyxl = pytest.importorskip("openpyxl")
    results = _one(QueryStatus.CLAIMED, 'https://x.com/a"),WEBSERVICE("http://evil/', site="=1+1")
    results.update(_one(QueryStatus.CLAIMED, "=cmd|' /C calc'!A0", site="Plain"))
    path = tmp_path / "r.xlsx"
    export.write_xlsx(str(path), "@SUM(1)", results, only_found=False)
    rows = {r[1]: r for r in openpyxl.load_workbook(path).active.iter_rows(values_only=True)}
    # Quote doubled: the URL stays one string literal inside HYPERLINK.
    assert rows["'=1+1"][3] == '=HYPERLINK("https://x.com/a""),WEBSERVICE(""http://evil/")'
    # Formula-like text is kept as text.
    assert rows["Plain"][3] == "'=cmd|' /C calc'!A0"
    assert rows["Plain"][0] == "'@SUM(1)"
