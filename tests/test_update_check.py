"""The update notice compares the installed version with the release tag."""

import json
import sys
from types import SimpleNamespace

import pytest

from sherlock_project import sherlock as sherlock_module


class FakeSites:
    def __init__(self, *args, **kwargs):
        pass

    def remove_nsfw_sites(self, **kwargs):
        pass

    def __iter__(self):
        yield SimpleNamespace(
            name="Example",
            information={
                "url": "https://example.com/{}",
                "urlMain": "https://example.com",
                "errorType": "status_code",
                "username_claimed": "blue",
            },
        )


@pytest.fixture()
def run_with_release_tag(monkeypatch, capsys):
    monkeypatch.setattr(sherlock_module, "SitesInformation", FakeSites)
    monkeypatch.setattr(sherlock_module, "sherlock", lambda *args, **kwargs: {})
    monkeypatch.setattr(sys, "argv", ["sherlock", "--no-color", "blue"])

    def run(tag):
        monkeypatch.setattr(
            sherlock_module.requests,
            "get",
            lambda *args, **kwargs: SimpleNamespace(
                text=json.dumps({"tag_name": tag, "html_url": "https://example.com"})
            ),
        )
        sherlock_module.main()
        return capsys.readouterr().out

    return run


def test_release_tag_without_v_prefix_is_compared_as_a_version(run_with_release_tag):
    output = run_with_release_tag("0.16.3")

    assert "Update available!" in output
    assert f"{sherlock_module.__version__} --> 0.16.3" in output
    assert "--> .16.3" not in output


def test_same_version_without_v_prefix_does_not_announce_an_update(run_with_release_tag):
    output = run_with_release_tag(sherlock_module.__version__)

    assert "Update available!" not in output
