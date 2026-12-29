import os
import pytest
from sherlock_interactives import Interactives
import sherlock_project
from sherlock_project.sherlock import is_newer_version

def test_versioning() -> None:
    # Ensure __version__ matches version presented to the user
    assert sherlock_project.__version__ in Interactives.run_cli("--version")
    # Ensure __init__ is single source of truth for __version__ in package
    # Temporarily allows sherlock.py so as to not trigger early upgrades
    found:list = Interactives.walk_sherlock_for_files_with(r'__version__ *= *')
    expected:list = [
        # Normalization is REQUIRED for Windows ( / vs \ )
        os.path.normpath("sherlock_project/__init__.py"),
    ]
    # Sorting is REQUIRED for Mac
    assert sorted(found) == sorted(expected)


def test_get_version_fallback() -> None:
    version = sherlock_project.get_version()
    assert version is not None
    assert len(version.split(".")) >= 2


@pytest.mark.parametrize(
    ("current", "latest_tag", "expected"),
    [
        ("0.16.2", "v0.16.3", True),
        ("0.16.2", "v0.16.10", True),
        ("0.16.2", "v1.0.0", True),
        ("0.16.2", "0.16.3", True),
        ("0.16.2", "V0.16.3", True),
        ("0.16.2", "v0.16.2", False),
        ("0.16.2", "0.16.2", False),
        ("0.16.3", "v0.16.2", False),
        ("0.16.10", "v0.16.2", False),
        ("0.16", "v0.16.0", False),
        ("0.16", "v0.16.1", True),
        ("0.16.3.dev0", "v0.16.3", True),
        ("0.16.3-rc.1", "v0.16.3", True),
        ("0.16.3.dev0", "v0.16.2", False),
        ("0.16.2+local", "v0.16.2", False),
        ("0.16.2", "nightly", False),
        ("0.16.2", "", False),
    ],
)
def test_is_newer_version(current: str, latest_tag: str, expected: bool) -> None:
    assert is_newer_version(current, latest_tag) is expected


def _run_main_with_release_tag(tmp_path, monkeypatch, tag_name: str):
    """Run main() offline with a stubbed latest-release API response."""
    import json
    import sys
    from types import SimpleNamespace
    from sherlock_project import sherlock as sherlock_module

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "ExampleSite": {
                    "url": "https://example.com/user/{}",
                    "urlMain": "https://example.com/",
                    "errorType": "status_code",
                    "username_claimed": "claimed_user",
                }
            }
        ),
        encoding="utf-8",
    )

    release_payload = json.dumps(
        {"tag_name": tag_name, "html_url": "https://github.com/sherlock-project/sherlock/releases/latest"}
    )
    monkeypatch.setattr(
        sherlock_module.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(text=release_payload),
    )
    monkeypatch.setattr(sherlock_module, "sherlock", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sherlock",
            "--json",
            str(manifest_path),
            "--ignore-exclusions",
            "--no-color",
            "alice",
        ],
    )
    sherlock_module.main()


def test_update_check_skips_older_remote_release(tmp_path, monkeypatch, capsys) -> None:
    _run_main_with_release_tag(tmp_path, monkeypatch, "v0.0.1")
    captured = capsys.readouterr()
    assert "Update available!" not in captured.out


def test_update_check_prints_newer_remote_release_without_v_prefix(
    tmp_path, monkeypatch, capsys
) -> None:
    _run_main_with_release_tag(tmp_path, monkeypatch, "99.0.0")
    captured = capsys.readouterr()
    assert f"Update available! {sherlock_project.__version__} --> 99.0.0" in captured.out
