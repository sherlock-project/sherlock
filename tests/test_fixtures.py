from contextlib import closing
from unittest.mock import Mock

import conftest
import pytest

from sherlock_project.sites import EXCLUSIONS_URL


@pytest.mark.parametrize("fixture_name", ["sites_obj", "sites_info"])
def test_offline_manifest_fixtures_do_not_fetch_exclusions(monkeypatch, fixture_name):
    get = Mock(return_value=Mock(status_code=200, text="GitHub\n"))
    monkeypatch.setattr("sherlock_project.sites.requests.get", get)

    # Initialize each fixture afresh so session caching cannot hide requests.
    with closing(getattr(conftest, fixture_name).__wrapped__()) as fixture:
        manifest = next(fixture)

    get.assert_not_called()
    if fixture_name == "sites_obj":
        manifest = {site.name: site.information for site in manifest}
    assert "GitHub" in manifest


def test_live_manifest_fixture_honors_exclusions(monkeypatch):
    get = Mock(return_value=Mock(status_code=200, text="GitHub\n"))
    monkeypatch.setattr("sherlock_project.sites.requests.get", get)

    with closing(conftest.live_sites_info.__wrapped__()) as fixture:
        manifest = next(fixture)

    get.assert_called_once_with(url=EXCLUSIONS_URL, timeout=10)
    assert "GitHub" not in manifest
