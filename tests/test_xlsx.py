"""Tests for XLSX report generation."""

import json
import sys
from datetime import timedelta

from openpyxl import load_workbook

from sherlock_project.notify import QueryNotify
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


def test_xlsx_hyperlink_leaves_empty_or_missing_url_blank():
    assert sherlock_module.xlsx_hyperlink("") == ""
    assert sherlock_module.xlsx_hyperlink(None) == ""
    assert sherlock_module.xlsx_hyperlink("\x08") == ""


def test_spreadsheet_safe_prefixes_formula_triggers():
    for trigger in ("=", "+", "-", "@", "\t", "\r"):
        assert sherlock_module.spreadsheet_safe(trigger + "1+1") == "'" + trigger + "1+1"


def test_spreadsheet_safe_leaves_normal_values():
    assert sherlock_module.spreadsheet_safe("regular-user_1") == "regular-user_1"
    assert sherlock_module.spreadsheet_safe("") == ""
    assert sherlock_module.spreadsheet_safe("a=b") == "a=b"
    assert sherlock_module.spreadsheet_safe(200) == 200


def test_xlsx_cell_strips_and_escapes():
    assert sherlock_module.xlsx_cell("=\x081+1") == "'=1+1"
    assert sherlock_module.xlsx_cell("café") == "café"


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


def _run_main_with_username(tmp_path, monkeypatch, username, *extra_args):
    """Drive main() offline: local manifest, stubbed query engine."""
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
            *extra_args,
            username,
        ],
    )
    sherlock_module.main()


def test_xlsx_report_with_control_characters_stays_openable(tmp_path, monkeypatch):
    """A username with XML-illegal control characters must not corrupt the
    XLSX report: the file has to remain readable by Excel/openpyxl."""
    username = "ab\x08cd"
    # The control character belongs in the cell, not in the file name: Windows
    # rejects it in a path with OSError EINVAL before the workbook is written.
    _run_main_with_username(tmp_path, monkeypatch, username, "--xlsx", "--output", "report.xlsx")

    report = tmp_path / "report.xlsx"
    assert report.exists()
    workbook = load_workbook(report)
    cell_usernames = [row[0] for row in workbook.active.iter_rows(min_row=2, values_only=True)]
    assert cell_usernames == ["abcd"]


def test_xlsx_report_does_not_execute_formula_usernames(tmp_path, monkeypatch):
    """A username that looks like a formula must stay literal text in the
    XLSX report, while the intended HYPERLINK formulas keep working."""
    username = "=1+1"
    _run_main_with_username(tmp_path, monkeypatch, username, "--xlsx")

    workbook = load_workbook(tmp_path / f"{username}.xlsx")
    sheet = workbook.active
    username_cell = sheet.cell(row=2, column=1)
    assert username_cell.data_type == "s"
    assert username_cell.value == "'=1+1"
    url_cell = sheet.cell(row=2, column=4)
    assert url_cell.data_type == "f"
    assert "HYPERLINK" in url_cell.value


def test_csv_report_does_not_execute_formula_usernames(tmp_path, monkeypatch):
    """The CSV export must prefix-escape formula-triggering values."""
    import csv

    username = "=1+1"
    _run_main_with_username(tmp_path, monkeypatch, username, "--csv")

    with open(tmp_path / f"{username}.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0][0] == "username"
    assert rows[1][0] == "'=1+1"


def test_xlsx_report_omits_hyperlink_formula_for_illegal_username(tmp_path):
    """Illegal usernames leave url_user empty; the XLSX cell must stay blank
    instead of emitting an empty =HYPERLINK("") formula."""
    site_data = {
        "AlphaOnly": {
            "url": "https://example.com/user/{}",
            "urlMain": "https://example.com/",
            "errorType": "status_code",
            "regexCheck": "^[a-z]+$",
            "username_claimed": "blue",
        }
    }
    results = sherlock_module.sherlock("bad-name!", site_data, QueryNotify(), timeout=1)
    report = tmp_path / "illegal.xlsx"
    sherlock_module.write_xlsx_report(
        report, "bad-name!", results, print_found=True, print_all=True
    )

    workbook = load_workbook(report)
    sheet = workbook.active
    url_main_cell = sheet.cell(row=2, column=3)
    url_user_cell = sheet.cell(row=2, column=4)
    exists_cell = sheet.cell(row=2, column=5)
    assert url_main_cell.data_type == "f"
    assert url_main_cell.value == '=HYPERLINK("https://example.com/")'
    assert url_user_cell.data_type != "f"
    assert url_user_cell.value in (None, "")
    assert exists_cell.value == "Illegal"
