"""ChaturBate must not report every username as found (#2961).

A missing room at ``https://chaturbate.com/<name>`` answers ``302`` with
``Location: /?next=/<name>`` and the home page behind it answers ``200``.  A
status-code check that follows redirects therefore read the home page as a
profile.  These tests replay that behaviour against the bundled manifest entry,
with the session stubbed so no network access is needed.
"""

import json
from pathlib import Path

import pytest
import requests

from sherlock_project import sherlock as sherlock_mod
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import SherlockFuturesSession

MANIFEST = Path(sherlock_mod.__file__).parent / "resources" / "data.json"
HOME = "https://chaturbate.com/"
MISSING = "sherlock_nonexistent_zz_1779045969"


class _FakeFuture:
    def __init__(self, response: requests.Response) -> None:
        self._response = response

    def result(self) -> requests.Response:
        return self._response


def _response(url, status_code=200, text="", location=None):
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    response.encoding = "utf-8"
    response._content = text.encode("utf-8")
    if location is not None:
        response.headers["Location"] = location
    return response


def _site():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return manifest["ChaturBate"]


def _check(monkeypatch, missing_page):
    """Query a real room and a missing one; return both verdicts.

    ``missing_page`` selects how the site answers for the missing room:
    ``"redirect"`` is the 302 to ``/?next=`` reported in #2961 and
    ``"not_found"`` is the site's 404 page.
    """
    site = _site()
    claimed = site["username_claimed"]

    def _request(self, **kwargs):
        url = kwargs["url"]
        follow = kwargs["allow_redirects"]
        if claimed in url:
            page = "<script>window.initialRoomDossier = '{}';</script>"
            return _FakeFuture(_response(url, 200, page))
        if missing_page == "not_found":
            return _FakeFuture(_response(url, 404, "<h1>HTTP 404 - Page Not Found</h1>"))
        path = url[len(HOME) - 1:]
        if follow:
            return _FakeFuture(_response(f"{HOME}?next={path}", 200, "<title>Chaturbate</title>"))
        return _FakeFuture(_response(url, 302, "", location=f"/?next={path}"))

    monkeypatch.setattr(SherlockFuturesSession, "get", _request)
    monkeypatch.setattr(SherlockFuturesSession, "head", _request)

    verdicts = {}
    for username in (claimed, MISSING):
        results = sherlock_mod.sherlock(username, {"ChaturBate": site}, QueryNotify())
        verdicts[username] = results["ChaturBate"]["status"].status
    return verdicts[claimed], verdicts[MISSING]


@pytest.mark.parametrize("missing_page", ["redirect", "not_found"])
def test_chaturbate_tells_real_rooms_from_missing_ones(monkeypatch, missing_page):
    claimed, missing = _check(monkeypatch, missing_page)
    assert claimed is QueryStatus.CLAIMED
    assert missing is QueryStatus.AVAILABLE
