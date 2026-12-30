from argparse import ArgumentTypeError
from contextlib import nullcontext
import io
import json
import sys
from types import SimpleNamespace

import pytest
from sherlock_interactives import Interactives, InteractivesSubprocessError

from sherlock_project import sherlock
from sherlock_project.notify import QueryNotify
from sherlock_project.sites import SiteInformation
from sherlock_project.result import QueryResult, QueryStatus

def test_remove_nsfw(sites_obj):
    nsfw_target: str = 'Xvideos'
    assert nsfw_target in {site.name: site.information for site in sites_obj}
    sites_obj.remove_nsfw_sites()
    assert nsfw_target not in {site.name: site.information for site in sites_obj}


# Parametrized sites should *not* include Motherless, which is acting as the control
@pytest.mark.parametrize('nsfwsites', [
    ['Xvideos'],
    ['Xvideos', 'Erome'],
])
def test_nsfw_explicit_selection(sites_obj, nsfwsites):
    for site in nsfwsites:
        assert site in {site.name: site.information for site in sites_obj}
    sites_obj.remove_nsfw_sites(do_not_remove=nsfwsites)
    for site in nsfwsites:
        assert site in {site.name: site.information for site in sites_obj}
        assert 'Motherless' not in {site.name: site.information for site in sites_obj}

def test_wildcard_username_expansion():
    assert sherlock.check_for_parameter('test{?}test') is True
    assert sherlock.check_for_parameter('test{.}test') is False
    assert sherlock.check_for_parameter('test{}test') is False
    assert sherlock.check_for_parameter('testtest') is False
    assert sherlock.check_for_parameter('test{?test') is False
    assert sherlock.check_for_parameter('test?}test') is False
    assert sherlock.multiple_usernames('test{?}test') == ["test_test" , "test-test" , "test.test"]


def test_site_information_preserves_explicit_unclaimed_username():
    site = SiteInformation(
        "Example",
        "https://example.com",
        "https://example.com/{}",
        "claimed-user",
        {"urlMain": "https://example.com"},
        False,
        username_unclaimed="available-user",
    )

    assert site.username_unclaimed == "available-user"


def test_sherlock_does_not_mutate_input_site_data(monkeypatch):
    class FakeResponse:
        status_code = 404
        text = ""
        encoding = "UTF-8"
        elapsed = None

    class FakeFuture:
        def result(self):
            return FakeResponse()

    class FakeFuturesSession:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def head(self, **kwargs):
            return FakeFuture()

        get = head
        post = head
        put = head

    monkeypatch.setattr(sherlock.requests, "session", nullcontext)
    monkeypatch.setattr(sherlock, "SherlockFuturesSession", FakeFuturesSession)
    site_data = {
        "Example": {
            "urlMain": "https://example.com",
            "url": "https://example.com/{}",
            "errorType": "status_code",
            "errorCode": 404,
        }
    }
    original_site_data = {name: dict(info) for name, info in site_data.items()}

    sherlock.sherlock(
        username="alice",
        site_data=site_data,
        query_notify=QueryNotify(),
        timeout=1,
    )

    assert site_data == original_site_data


@pytest.mark.parametrize('cliargs', [
    '',
    '--site urghrtuight --egiotr',
    '--',
])
def test_no_usernames_provided(cliargs):
    with pytest.raises(InteractivesSubprocessError, match=r"error: the following arguments are required: USERNAMES"):
        Interactives.run_cli(cliargs)

def test_all_queries_failed_warning():
    out = Interactives.run_cli("--timeout 1 --site GitHub --proxy socks5://127.0.0.1:9 fakeuser987654")
    assert "Warning: all 1 site queries failed" in out

def test_timeout_check_rejects_nonfinite_values():
    with pytest.raises(ArgumentTypeError):
        sherlock.timeout_check('inf')
    with pytest.raises(ArgumentTypeError):
        sherlock.timeout_check('nan')


def test_timeout_check_accepts_finite_positive_values():
    assert sherlock.timeout_check('1e5') == 100000.0

@pytest.fixture()
def offline_sherlock_main(monkeypatch):
    """Stub out sherlock() and all network access so main() runs fully offline"""
    def fake(username, site_data, query_notify, **kw):
        return {'Example': {
            'url_main': 'https://example.com',
            'url_user': f'https://example.com/{username}',
            'status': QueryResult(username, 'Example', f'https://example.com/{username}', QueryStatus.CLAIMED),
            'http_status': 200,
            'response_text': b'',
        }}

    monkeypatch.setattr(sherlock, 'sherlock', fake)
    monkeypatch.setattr(sherlock.requests, 'get', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('offline')))


def test_output_single_username_enforced_after_wildcard_expansion(tmp_path, monkeypatch, offline_sherlock_main):
    output_file = tmp_path / 'results.txt'
    monkeypatch.setattr('sys.argv', [
        'sherlock',
        '--local',
        '--txt',
        '--output', str(output_file),
        'user{?}',
    ])
    with pytest.raises(SystemExit) as excinfo:
        sherlock.main()
    assert excinfo.value.code == 1
    assert not output_file.exists()

@pytest.mark.parametrize(
    "manifest",
    [
        {},
        {
            "Example": {
                "url": "https://example.invalid/users/{}",
                "urlMain": "https://example.invalid",
                "username_claimed": "fixture",
                "errorType": "status_code",
                "isNSFW": True,
                "regexCheck": "^fixture$",
            },
        },
    ],
    ids=["empty-manifest", "all-sites-filtered"],
)
def test_no_sites_available(tmp_path, monkeypatch, capsys, manifest):
    manifest_path = tmp_path / "sites.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    release = SimpleNamespace(text=json.dumps({"tag_name": f"v{sherlock.__version__}"}))
    monkeypatch.setattr(sherlock.requests, "get", lambda *args, **kwargs: release)
    monkeypatch.setattr(sherlock.signal, "signal", lambda *args: None)
    monkeypatch.setattr(
        sys, "argv",
        ["sherlock", "--json", str(manifest_path), "--ignore-exclusions", "example"],
    )

    with pytest.raises(SystemExit) as error:
        sherlock.main()

    assert error.value.code == 1
    assert "No sites available to search" in capsys.readouterr().out
@pytest.mark.parametrize('cliargs', [
    '--timeout abc testuser',
    '--timeout not-a-number testuser',
])
def test_invalid_timeout_reports_argparse_error(cliargs):
    with pytest.raises(InteractivesSubprocessError, match=r"argument --timeout: Invalid timeout value"):
        Interactives.run_cli(cliargs)


def test_read_input_file_skips_blank_and_comment_lines(tmp_path):
    names = tmp_path / "names.txt"
    names.write_text("\ufeffalice\n\n# a comment\n  bob  \n", encoding="utf-8")
    assert sherlock.read_input_file(str(names)) == ["alice", "bob"]


@pytest.mark.parametrize(("data", "expected"), [
    ("\ufeffalice\r\nbob\r\n".encode("utf-8"), ["alice", "bob"]),
    ("jos\u00e9\n".encode("utf-8"), ["jos\u00e9"]),
    ("jos\u00e9\n".encode("cp1252"), ["jos\u00e9"]),
])
def test_read_input_file_decodes_standard_input(monkeypatch, data, expected):
    # Python on Windows opens piped standard input with the ANSI code page.
    stdin = io.TextIOWrapper(io.BytesIO(data), encoding="cp1252")
    monkeypatch.setattr(sherlock.sys, "stdin", stdin)
    assert sherlock.read_input_file("-") == expected


def test_merge_usernames_keeps_order_and_drops_repeats():
    assert sherlock.merge_usernames(["b", "a"], ["a", "c", "b"]) == ["b", "a", "c"]


def test_input_file_with_no_usernames_is_an_error(tmp_path):
    names = tmp_path / "names.txt"
    names.write_text("# only a comment\n", encoding="utf-8")
    with pytest.raises(InteractivesSubprocessError, match=r"error: the following arguments are required: USERNAMES"):
        Interactives.run_cli(["--input-file", str(names)])


def test_missing_input_file_is_reported():
    with pytest.raises(InteractivesSubprocessError, match=r"error: could not read"):
        Interactives.run_cli("--input-file /nonexistent/names.txt")


def test_unrecognized_arguments_are_still_rejected():
    with pytest.raises(InteractivesSubprocessError, match=r"error: unrecognized arguments: --bogus"):
        Interactives.run_cli("someuser --bogus")
