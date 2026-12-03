"""Tests for XLSX report generation."""

import json
import sys
from datetime import timedelta

import pytest
from openpyxl import load_workbook

from sherlock_project.result import QueryResult, QueryStatus
from sherlock_project import sherlock as sherlock_module


def test_xlsx_safe_strips_illegal_characters():
    assert sherlock_module.xlsx_safe("ab\x08cd") == "abcd"
    assert sherlock_module.xlsx_safe("ab\x00\x0b\x1fcd") == "abcd"


def test_xlsx_safe_keeps_ordinary_text():
    assert sherlock_module.xlsx_safe("café-user_123") == "café-user_123"
    assert sherlock_module.xlsx_safe("line\nbreak\ttab") == "line\nbreak\ttab"


def test_xlsx_safe_passes_non_strings_through():
    delta = timedelta(seconds=1)
    assert sherlock_module.xlsx_safe(delta) is delta
    assert sherlock_module.xlsx_safe(200) == 200


def test_xlsx_hyperlink_escapes_quotes():
    formula = sherlock_module.xlsx_hyperlink("https://example.com/user/a\"b")
    assert formula == '=HYPERLINK("https://example.com/user/a""b")'


def test_xlsx_hyperlink_strips_illegal_characters():
    formula = sherlock_module.xlsx_hyperlink("https://example.com/a\x08b")
    assert formula == '=HYPERLINK("https://example.com/ab")'


def _fake_results(username):
    return {
        "ExampleSite": {
            "url_main": "https://example.com/",
            "url_user": f"https://example.com/user/{username}",
            "status": QueryResult(
                username=username,
                site_name="ExampleSite",
                site_url_user=f"https://example.com/user/{username}",
                status=QueryStatus.CLAIMED,
                query_time=timedelta(seconds=1),
            ),
            "http_status": 200,
            "response_text": "",
        }
    }


def test_xlsx_report_with_control_characters_stays_openable(tmp_path, monkeypatch):
    """A username with XML-illegal control characters must not corrupt the
    XLSX report: the file has to remain readable by Excel/openpyxl."""
    manifest = {
        "ExampleSite": {
            "url": "https://example.com/user/{}",
            "urlMain": "https://example.com/",
            "errorType": "status_code",
            "username_claimed": "claimed_user",
        }
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    username = "ab\x08cd"
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: _fake_results(username)
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sherlock",
            "--json",
            str(manifest_path),
            "--ignore-exclusions",
            "--no-color",
            "--xlsx",
            username,
        ],
    )

    sherlock_module.main()

    report = tmp_path / f"{username}.xlsx"
    assert report.exists()
    workbook = load_workbook(report)
    cell_usernames = [row[0] for row in workbook.active.iter_rows(min_row=2, values_only=True)]
    assert cell_usernames == ["abcd"]
