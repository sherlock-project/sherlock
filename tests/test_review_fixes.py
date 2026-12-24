"""Offline regression tests for problems found while reviewing #3331."""

import json
import os
import re

import openpyxl
import pytest

from sherlock_project import sherlock as sherlock_module
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryResult, QueryStatus
from sherlock_project.sherlock import safe_result_filename, url_host_is_valid

MANIFEST = os.path.join(
    os.path.dirname(sherlock_module.__file__), "resources", "data.json"
)


def run_main(monkeypatch, tmp_path, *argv, statuses=(QueryStatus.CLAIMED,)):
    """Run the CLI without network access. Returns the usernames searched."""

    class Response:
        text = json.dumps({"tag_name": f"v{sherlock_module.__version__}"})

    searched = []

    def fake_sherlock(username, *args, **kwargs):
        searched.append(username)
        return {
            f"Site{i}": {
                "url_main": "https://example.com",
                "url_user": f"https://example.com/{username}",
                "http_status": 200,
                "status": QueryResult(
                    username, f"Site{i}", "https://example.com", status, query_time=0.1
                ),
            }
            for i, status in enumerate(statuses)
        }

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sherlock_module.requests, "get", lambda *a, **k: Response())
    monkeypatch.setattr(sherlock_module, "sherlock", fake_sherlock)
    monkeypatch.setattr(sherlock_module.signal, "signal", lambda *a: None)
    monkeypatch.setattr("sys.argv", ["sherlock", "--local", *argv])
    sherlock_module.main()
    return searched


@pytest.mark.parametrize("username", ["a[b", "a]b", "a\u2100b"])
def test_username_that_breaks_url_parsing_is_illegal(username):
    assert not url_host_is_valid(f"https://{username}.example.com/")
    site = {
        "url": "https://{}.example.invalid",
        "urlMain": "https://example.invalid",
        "errorType": "status_code",
    }
    result = sherlock_module.sherlock(username, {"Fake": site}, QueryNotify())
    assert result["Fake"]["status"].status is QueryStatus.ILLEGAL


@pytest.mark.parametrize("name", ["report", "report.txt", "report.xlsx"])
def test_xlsx_output_accepts_any_file_name(monkeypatch, tmp_path, name):
    run_main(monkeypatch, tmp_path, "--xlsx", "--output", name, "blue")
    with open(tmp_path / name, "rb") as report:
        assert openpyxl.load_workbook(report)["sheet1"]["A2"].value == "blue"


@pytest.mark.parametrize(
    "username,expected",
    [("D:evil", "D_evil"), ("blue:x", "blue_x"), ("a/D:evil", "D_evil")],
)
def test_colon_is_not_kept_in_file_names(username, expected):
    assert safe_result_filename(username) == expected


def test_usernames_sharing_a_report_file_are_refused(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        run_main(monkeypatch, tmp_path, "--csv", "team/bob", "bob")
    assert error.value.code == 1
    assert "'team/bob' and 'bob'" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_usernames_sharing_a_file_name_are_fine_without_reports(monkeypatch, tmp_path):
    assert run_main(monkeypatch, tmp_path, "team/bob", "bob") == ["team/bob", "bob"]


def test_username_repeated_by_a_wildcard_is_searched_once(monkeypatch, tmp_path):
    assert run_main(monkeypatch, tmp_path, "--csv", "a{?}b", "a_b") == [
        "a_b",
        "a-b",
        "a.b",
    ]


def test_all_failed_warning_ignores_illegal_sites(monkeypatch, tmp_path, capsys):
    run_main(
        monkeypatch,
        tmp_path,
        "blue",
        statuses=(QueryStatus.UNKNOWN, QueryStatus.ILLEGAL),
    )
    assert "all 1 site queries failed" in capsys.readouterr().err
    for statuses in (
        (QueryStatus.UNKNOWN, QueryStatus.AVAILABLE),
        (QueryStatus.ILLEGAL,),
    ):
        run_main(monkeypatch, tmp_path, "blue", statuses=statuses)
        assert "queries failed" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "error_type",
    [
        "message",
        "status_code",
        "response_url",
        ["message", "status_code"],
        ["status_code", "response_url"],
    ],
)
@pytest.mark.parametrize("code", [429, 500, 503])
def test_rate_limit_and_server_error_are_unknown(monkeypatch, error_type, code):
    assert engine_status(monkeypatch, code, errorType=error_type) is QueryStatus.UNKNOWN


@pytest.mark.parametrize("error_type", ["status_code", ["message", "status_code"]])
def test_server_error_listed_in_error_code_means_available(monkeypatch, error_type):
    assert (
        engine_status(monkeypatch, 500, errorType=error_type, errorCode=500)
        is QueryStatus.AVAILABLE
    )


def engine_status(monkeypatch, code, **info):
    class Response:
        status_code = code
        text = ""
        encoding = "utf-8"
        headers = {}
        elapsed = 0.1

    monkeypatch.setattr(
        sherlock_module, "get_response", lambda **kwargs: (Response(), None, None)
    )
    site = {
        "url": "http://127.0.0.1:1/{}",
        "urlMain": "http://127.0.0.1:1",
        "errorMsg": "no such user",
        "errorUrl": "http://127.0.0.1:1",
        **info,
    }
    return sherlock_module.sherlock("blue", {"Fake": site}, QueryNotify())["Fake"][
        "status"
    ].status


@pytest.fixture(scope="module")
def manifest():
    with open(MANIFEST, encoding="utf-8") as file:
        sites = json.load(file)
    sites.pop("$schema", None)
    return sites


def test_profile_links_contain_the_username(manifest):
    # These have no profile page that can be addressed by username.
    known = {"Diskusjon.no", "Kvinneguiden", "Discord"}
    assert {name for name, site in manifest.items() if "{}" not in site["url"]} <= known


@pytest.mark.parametrize(
    "site,username",
    [
        ("HackerNews", "john.doe"),
        ("Shelf", "john.doe"),
        ("Shelf", "john doe"),
        ("Boosty", "john doe"),
        ("Boosty", "john."),
        ("Codementor", "j\u00fcrgen"),
        ("1000Kitap", "john doe"),
        ("Notefolio", "a" * 21),
    ],
)
def test_usernames_the_site_does_not_allow_are_rejected(manifest, site, username):
    assert re.search(manifest[site]["regexCheck"], username) is None
    assert re.search(manifest[site]["regexCheck"], manifest[site]["username_claimed"])
