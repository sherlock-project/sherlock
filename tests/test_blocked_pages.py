"""A block or error page must not be reported as a found account (#2734, #2960)."""
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from sherlock_project import sherlock as sherlock_mod
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus

MANIFEST = Path(sherlock_mod.__file__).parent / "resources" / "data.json"


def check(monkeypatch, code, text="", **site):
    """Run one site check against a canned response."""
    response = SimpleNamespace(
        status_code=code, text=text, encoding="utf-8", headers={},
        elapsed=timedelta(seconds=0.1), url="https://example.com/user",
    )
    monkeypatch.setattr(
        sherlock_mod, "get_response", lambda **kwargs: (response, None, None)
    )
    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "request", lambda *a, **k: None
    )
    data = {
        "url": "https://example.com/{}",
        "urlMain": "https://example.com/",
        "errorMsg": "no such user",
        "username_claimed": "user",
        **site,
    }
    results = sherlock_mod.sherlock("user", {"Site": data}, QueryNotify())
    return results["Site"]["status"].status


BOTH = ["message", "status_code"]


@pytest.mark.parametrize("error_type", ["message", BOTH])
@pytest.mark.parametrize(
    ("code", "text", "expected"),
    [
        (403, "", QueryStatus.UNKNOWN),
        (403, "no such user", QueryStatus.AVAILABLE),
        (200, "profile", QueryStatus.CLAIMED),
        (200, "no such user", QueryStatus.AVAILABLE),
    ],
)
def test_message_site_verdicts(monkeypatch, error_type, code, text, expected):
    assert check(monkeypatch, code, text, errorType=error_type) is expected


def test_listed_403_still_means_not_found(monkeypatch):
    status = check(monkeypatch, 403, errorType=BOTH, errorCode=403)
    assert status is QueryStatus.AVAILABLE


def test_404_is_not_found_when_status_code_is_also_checked(monkeypatch):
    assert check(monkeypatch, 404, errorType=BOTH) is QueryStatus.AVAILABLE


@pytest.mark.parametrize("site", ["Giphy", "Dribbble"])
def test_sites_with_a_second_not_found_page_check_the_status(site):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest[site]["errorType"] == BOTH


NO_REDIRECT = ["message", "response_url"]


def test_heavy_r_does_not_follow_its_ad_redirect():
    """Where Heavy-R is blocked, every request is redirected to an ad (#2960)."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest["Heavy-R"]["errorType"] == NO_REDIRECT


@pytest.mark.parametrize(
    ("code", "text", "expected"),
    [
        (302, "", QueryStatus.AVAILABLE),
        (200, "profile", QueryStatus.CLAIMED),
        (200, "no such user", QueryStatus.AVAILABLE),
        (404, "", QueryStatus.AVAILABLE),
        (403, "", QueryStatus.UNKNOWN),
    ],
)
def test_unfollowed_redirect_is_not_an_account(monkeypatch, code, text, expected):
    assert check(monkeypatch, code, text, errorType=NO_REDIRECT) is expected
