from types import SimpleNamespace

import pytest

from sherlock_project import sherlock
from sherlock_project.notify import QueryNotify


@pytest.mark.parametrize(
    "username, encoded",
    [
        ("a?b", "a%3Fb"),
        ("a#b", "a%23b"),
        ("a/b", "a%2Fb"),
        ("a b", "a%20b"),
        ("a.b-c_d", "a.b-c_d"),
    ],
)
@pytest.mark.parametrize("probe", [None, "https://api.example.com/users/{}"])
def test_username_is_encoded_in_urls(monkeypatch, username, encoded, probe):
    requested = []

    def fake_head(self, url, **kwargs):
        requested.append(url)
        response = SimpleNamespace(
            status_code=404, text="", encoding="utf-8", elapsed=None
        )
        return SimpleNamespace(result=lambda: response)

    monkeypatch.setattr(sherlock.SherlockFuturesSession, "head", fake_head)
    site = {
        "urlMain": "https://example.com",
        "url": "https://example.com/{}",
        "errorType": "status_code",
    }
    if probe:
        site["urlProbe"] = probe
    result = sherlock.sherlock(username, {"Example": site}, QueryNotify())["Example"]

    assert result["url_user"] == f"https://example.com/{encoded}"
    assert requested == [(probe or site["url"]).replace("{}", encoded)]


def test_no_sites_selected():
    assert sherlock.sherlock("alice", {}, QueryNotify()) == {}
