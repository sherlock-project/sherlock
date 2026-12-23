"""The live manifest can be newer than the installed version (#2613, #3334)."""
import json
import os
from unittest.mock import Mock

import pytest

from sherlock_project import sites
from sherlock_project.sites import SitesInformation

GOOD = {
    "url": "https://example.com/{}",
    "urlMain": "https://example.com",
    "username_claimed": "taken",
    "errorType": "status_code",
}


def serve(monkeypatch, manifest):
    response = Mock(status_code=200)
    response.json.return_value = manifest
    monkeypatch.setattr("sherlock_project.sites.requests.get", Mock(return_value=response))


@pytest.mark.parametrize("change, problem", [
    ({"errorType": "json_path"}, "unknown errorType 'json_path'"),
    ({"errorType": ["status_code", "json_path"]}, "unknown errorType 'json_path'"),
    ({"errorType": {"type": "status_code"}}, "invalid errorType"),
    ({"errorType": [["status_code"]]}, "unknown errorType"),
    ({"errorType": "message"}, "invalid errorMsg"),
    ({"errorType": "message", "errorMsg": {"any": ["x"]}}, "invalid errorMsg"),
    ({"errorCode": "404"}, "invalid errorCode"),
    ({"request_method": "PATCH"}, "unknown request_method 'PATCH'"),
    ({"url": ["https://example.com/{}"]}, "invalid url"),
    ({"username_claimed": None}, "invalid username_claimed"),
    ({"regexCheck": "("}, "invalid regexCheck"),
    ({"headers": ["Accept"]}, "invalid headers"),
])
def test_remote_entry_in_unknown_format_is_skipped(monkeypatch, capsys, change, problem):
    serve(monkeypatch, {"$schema": "x", "Good": GOOD, "Newer": {**GOOD, **change}})

    loaded = SitesInformation("https://example.com/sites.json", honor_exclusions=False)

    assert loaded.site_name_list() == ["Good"]
    output = capsys.readouterr().out
    assert "Skipping 1 site(s)" in output
    assert "Newer" in output and problem in output


def test_unknown_extra_fields_are_accepted(monkeypatch, capsys):
    serve(monkeypatch, {"Good": {**GOOD, "added_later": {"a": 1}}})

    loaded = SitesInformation("https://example.com/sites.json", honor_exclusions=False)

    assert loaded.site_name_list() == ["Good"]
    assert capsys.readouterr().out == ""


def test_default_manifest_without_usable_entries_falls_back_to_bundled(monkeypatch, capsys):
    serve(monkeypatch, {"Newer": {**GOOD, "errorType": "json_path"}})

    loaded = SitesInformation(honor_exclusions=False)

    assert "GitHub" in loaded.site_name_list()
    assert "Falling back to the site list bundled" in capsys.readouterr().out


def test_custom_manifest_without_usable_entries_is_an_error(monkeypatch):
    serve(monkeypatch, {"Newer": {**GOOD, "errorType": "json_path"}})

    with pytest.raises(ValueError, match="no entries"):
        SitesInformation("https://example.com/sites.json", honor_exclusions=False)


def test_checks_agree_with_the_schema():
    """A detection type or method added to the schema must be added here too."""
    folder = os.path.dirname(sites.__file__)
    with open(os.path.join(folder, "resources", "data.schema.json"), encoding="utf-8") as file:
        properties = json.load(file)["patternProperties"]["^(?!\\$).*?$"]["properties"]
    assert set(properties["errorType"]["oneOf"][0]["enum"]) == sites.SUPPORTED_ERROR_TYPES
    assert set(properties["request_method"]["enum"]) == sites.SUPPORTED_REQUEST_METHODS


def test_every_bundled_entry_is_usable():
    with open(sites.BUNDLED_MANIFEST_PATH, encoding="utf-8") as file:
        manifest = json.load(file)
    manifest.pop("$schema")
    problems = {name: sites._entry_problem(entry) for name, entry in manifest.items()}
    assert {name: problem for name, problem in problems.items() if problem} == {}


def test_manifest_download_uses_the_given_timeout(monkeypatch):
    seen = []

    def fake_get(url=None, timeout=None, **kwargs):
        seen.append(timeout)
        response = Mock(status_code=200, text="")
        response.json.return_value = {"Good": GOOD}
        return response

    monkeypatch.setattr("sherlock_project.sites.requests.get", fake_get)

    SitesInformation("https://example.com/sites.json", honor_exclusions=False, timeout=7)

    assert seen == [7]


def test_exclusions_download_uses_the_given_timeout(monkeypatch):
    seen = []

    def fake_get(url=None, timeout=None, **kwargs):
        seen.append((url, timeout))
        response = Mock(status_code=200, text="")
        response.json.return_value = {"Good": GOOD}
        return response

    monkeypatch.setattr("sherlock_project.sites.requests.get", fake_get)

    SitesInformation("https://example.com/sites.json", honor_exclusions=True, timeout=7)

    assert [timeout for _, timeout in seen] == [7, 7]


def test_download_timeouts_keep_their_defaults(monkeypatch):
    seen = []

    def fake_get(url=None, timeout=None, **kwargs):
        seen.append(timeout)
        response = Mock(status_code=200, text="")
        response.json.return_value = {"Good": GOOD}
        return response

    monkeypatch.setattr("sherlock_project.sites.requests.get", fake_get)

    SitesInformation("https://example.com/sites.json", honor_exclusions=True)

    assert seen == [30, 10]
