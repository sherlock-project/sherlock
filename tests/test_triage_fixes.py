"""Regression tests for the consolidated triage fixes.

These tests run fully offline: the manifest used by the CLI tests points at a
closed port on localhost, so every query fails fast with "Error Connecting".
"""

import csv
import json
import os
import subprocess
import sys
from argparse import ArgumentTypeError

import pytest

from sherlock_project import sherlock as sherlock_mod
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus

# --- --timeout validation (#2866, #3120) -----------------------------------

@pytest.mark.parametrize("value", ["abc", "inf", "-inf", "nan", "0", "-1", "1e300"])
def test_timeout_check_rejects_invalid_values(value):
    with pytest.raises(ArgumentTypeError):
        sherlock_mod.timeout_check(value)


@pytest.mark.parametrize("value,expected", [("1", 1.0), ("0.5", 0.5), ("60", 60.0)])
def test_timeout_check_accepts_valid_values(value, expected):
    assert sherlock_mod.timeout_check(value) == expected


# --- invalid host names (#2970) --------------------------------------------

@pytest.mark.parametrize(
    "url,valid",
    [
        ("https://blue.example.com", True),
        ("https://example.com/blue.", True),
        ("https://blue..example.com", False),
        ("https://.example.com", False),
        ("https://" + "a" * 64 + ".example.com", False),
    ],
)
def test_url_host_is_valid(url, valid):
    assert sherlock_mod.url_host_is_valid(url) is valid


@pytest.mark.parametrize("username", ["alice.", ".alice", "a" * 70])
def test_invalid_subdomain_username_is_illegal_without_request(username):
    site_data = {
        "SubdomainExample": {
            "url": "https://{}.example.invalid",
            "urlMain": "https://example.invalid",
            "errorType": "status_code",
            "username_claimed": "blue",
        }
    }
    results = sherlock_mod.sherlock(username, site_data, QueryNotify(), timeout=1)
    assert results["SubdomainExample"]["status"].status is QueryStatus.ILLEGAL


def test_bundled_manifest_hosts_are_valid_for_claimed_usernames(sites_info):
    for name, info in sites_info.items():
        claimed = info["username_claimed"]
        assert sherlock_mod.url_host_is_valid(
            sherlock_mod.interpolate_string(info["url"], claimed)
        ), name


# --- result file naming (#3207) --------------------------------------------

@pytest.mark.parametrize(
    "username,expected",
    [("blue", "blue"), ("../poc", "poc"), ("/tmp/x", "x"), ("a\\b", "b")],
)
def test_safe_result_filename(username, expected):
    assert sherlock_mod.safe_result_filename(username) == expected


@pytest.mark.parametrize("username", ["..", ".", "a/", "", "a\x00b"])
def test_safe_result_filename_rejects_unusable(username):
    with pytest.raises(ValueError):
        sherlock_mod.safe_result_filename(username)


def test_report_path():
    assert sherlock_mod.report_path("blue", "csv") == "blue.csv"
    assert sherlock_mod.report_path("../blue", "xlsx", folderoutput="out") == os.path.join("out", "blue.xlsx")
    assert sherlock_mod.report_path("blue", "csv", output="custom.csv") == "custom.csv"


# --- CLI output behaviour --------------------------------------------------

@pytest.fixture()
def offline_manifest(tmp_path):
    manifest = {
        "Closed": {
            "url": "http://127.0.0.1:9/{}",
            "urlMain": "http://127.0.0.1:9/",
            "errorType": "status_code",
            "username_claimed": "blue",
        }
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    return str(path)


def run_cli(args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "sherlock_project", "--no-color", "--timeout", "2", *args],
        cwd=cwd,
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )


def test_output_without_txt_writes_text_report(tmp_path, offline_manifest):  # 2992
    proc = run_cli(["--json", offline_manifest, "--output", "out.txt", "blue"], tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "out.txt").read_text().startswith("Total Websites")


def test_output_with_csv_writes_only_csv(tmp_path, offline_manifest):  # 3118
    proc = run_cli(["--json", offline_manifest, "--csv", "--print-all", "--output", "out.csv", "blue"], tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    with open(tmp_path / "out.csv", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0][0] == "username"
    assert rows[1][:2] == ["blue", "Closed"]
    assert not (tmp_path / "blue.csv").exists()


def test_output_with_xlsx_honours_output(tmp_path, offline_manifest):  # 3118
    proc = run_cli(["--json", offline_manifest, "--xlsx", "--output", "out.xlsx", "blue"], tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "out.xlsx").exists()
    assert not (tmp_path / "blue.xlsx").exists()


def test_xlsx_honours_folderoutput(tmp_path, offline_manifest):  # 3115
    proc = run_cli(["--json", offline_manifest, "--xlsx", "--folderoutput", "res", "blue"], tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "res" / "blue.xlsx").exists()
    assert not (tmp_path / "blue.xlsx").exists()


def test_output_rejects_wildcard_before_searching(tmp_path, offline_manifest):  # 3114
    proc = run_cli(["--json", offline_manifest, "--output", "out.txt", "bl{?}ue"], tmp_path)
    assert proc.returncode == 1
    assert "single username" in proc.stdout
    assert "Checking username" not in proc.stdout
    assert not (tmp_path / "out.txt").exists()


def test_path_traversal_username_stays_in_cwd(tmp_path, offline_manifest):  # 3207
    work = tmp_path / "work"
    work.mkdir()
    proc = run_cli(["--json", offline_manifest, "--txt", "../escaped"], work)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (work / "escaped.txt").exists()
    assert not (tmp_path / "escaped.txt").exists()


def test_unwritable_output_fails_soft(tmp_path, offline_manifest):  # 3119
    # --folderoutput pointing at an existing *file* cannot be created as a
    # directory; every username must still be searched and the run must
    # end with a clear error and exit status 1 instead of a traceback.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    proc = run_cli(
        ["--json", offline_manifest, "--txt", "--folderoutput", str(blocker), "first", "second"],
        tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert "could not write txt report" in proc.stderr
    assert "Checking username first" in proc.stdout
    assert "Checking username second" in proc.stdout


# --- default manifest fallback (#2924) -------------------------------------

class _FakeResponse:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text
        self.reason = "Not Found"

    def json(self):
        return json.loads(self.text)


def test_default_manifest_falls_back_to_bundled_copy(monkeypatch, capsys):
    from sherlock_project import sites

    monkeypatch.setattr(sites.requests, "get", lambda *a, **k: _FakeResponse(404, "gone"))
    info = sites.SitesInformation(honor_exclusions=False)
    assert len(info) > 100
    assert "Falling back" in capsys.readouterr().out


def test_explicit_manifest_url_does_not_fall_back(monkeypatch):
    from sherlock_project import sites

    monkeypatch.setattr(sites.requests, "get", lambda *a, **k: _FakeResponse(404, "gone"))
    with pytest.raises(FileNotFoundError):
        sites.SitesInformation("https://example.invalid/data.json", honor_exclusions=False)


# --- Ctrl-C (#2756) --------------------------------------------------------

def test_sigint_handler_exits_immediately(monkeypatch):
    calls = []
    monkeypatch.setattr(sherlock_mod.os, "_exit", lambda code: calls.append(code))
    sherlock_mod.handler(2, None)
    assert calls == [130]


def test_message_site_rate_limited_is_unknown_not_claimed():
    status = sherlock_mod.check_message_query_status("Rate limit exceeded", "[]", 429)
    assert status is QueryStatus.UNKNOWN


@pytest.mark.parametrize(
    "username,expected",
    [
        ("CON", "_CON"),
        ("con.txt", "_con.txt"),
        ("COM1", "_COM1"),
        ("lpt9", "_lpt9"),
        ("alice.", "alice"),
        ("alice ", "alice"),
    ],
)
def test_result_filename_is_safe_on_windows(username, expected):
    """Windows drops a trailing dot or space, and a device name addresses a
    device instead of a file, so open() fails there."""
    assert sherlock_mod.safe_result_filename(username) == expected


def test_result_filename_of_only_dots_is_refused():
    with pytest.raises(ValueError):
        sherlock_mod.safe_result_filename("...")
