"""Tests for the report writers.

These cover the shared pieces the three formats have in common (rows, cell
rules, file names, atomic writes) and then each format on its own, because a
report that is silently wrong is worse than one that is missing.
"""

import csv
import os

import openpyxl
import pandas as pd
import pytest

from sherlock_project import reports
from sherlock_project.reports import (
    COLUMNS,
    CsvReportWriter,
    FailedReport,
    ReportError,
    ReportRow,
    ReportSummary,
    TextReportWriter,
    WrittenReport,
    XlsxReportWriter,
    claimed_count,
    ensure_folder,
    report_filename,
    report_path,
    row_from_result,
    rows_from_results,
    safe_result_filename,
    spreadsheet_safe,
    write_csv_report,
    write_file,
    write_reports,
    write_txt_report,
    write_xlsx_report,
    writer_for,
    xlsx_cell,
    xlsx_hyperlink,
    xlsx_safe,
    xml_safe,
)
from sherlock_project.result import QueryResult, QueryStatus


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def result(site, status, url_user=None, http_status=200, query_time=0.01, context=None,
           url_main="https://example.com"):
    """One site's entry in the structure sherlock() returns."""
    return {
        "url_main": url_main,
        "url_user": f"https://example.com/{site}" if url_user is None else url_user,
        "http_status": http_status,
        "status": QueryResult(
            username="blue",
            site_name=site,
            site_url_user=url_user if url_user is not None else f"https://example.com/{site}",
            status=status,
            query_time=query_time,
            context=context,
        ),
    }


@pytest.fixture()
def mixed_results():
    """One claimed site, one free site, one that could not be decided."""
    return {
        "Found": result("Found", QueryStatus.CLAIMED, "https://example.com/blue"),
        "Free": result("Free", QueryStatus.AVAILABLE, "https://free.example/blue", http_status=404),
        "Unknown": result(
            "Unknown",
            QueryStatus.UNKNOWN,
            "https://unknown.example/blue",
            http_status="?",
            query_time=None,
            context="Timeout Error",
        ),
    }


def read_csv_rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def read_xlsx(path):
    workbook = openpyxl.load_workbook(path)
    return workbook.active


# ---------------------------------------------------------------------------
# Cell rules
# ---------------------------------------------------------------------------


def test_xml_safe_strips_control_characters():
    assert xml_safe("ab\x08cd") == "abcd"
    assert xml_safe("ab\x00\x0b\x1fcd") == "abcd"


def test_xml_safe_keeps_ordinary_text():
    assert xml_safe("café-user_123") == "café-user_123"
    assert xml_safe("line\nbreak\ttab") == "line\nbreak\ttab"


def test_xml_safe_passes_non_strings_through():
    delta = object()
    assert xml_safe(delta) is delta
    assert xml_safe(200) == 200
    assert xml_safe(None) is None


def test_xlsx_safe_is_the_historical_name():
    assert xlsx_safe is xml_safe


@pytest.mark.parametrize("text", ["=1+1", "+A1", "-A1", "@SUM(A1)", "\ttext", "\rtext"])
def test_spreadsheet_safe_prefixes_formula_triggers(text):
    assert spreadsheet_safe(text) == "'" + text


@pytest.mark.parametrize("text", ["blue", "1blue", "(blue)", "a=b"])
def test_spreadsheet_safe_leaves_ordinary_text_alone(text):
    assert spreadsheet_safe(text) == text


def test_spreadsheet_safe_passes_non_strings_through():
    assert spreadsheet_safe(200) == 200
    assert spreadsheet_safe(None) is None


def test_xlsx_cell_strips_illegal_characters_and_keeps_the_text():
    assert xlsx_cell("ab\x08=1+1") == "ab=1+1"
    assert xlsx_cell("\x08=1+1") == "'=1+1"


def test_xlsx_hyperlink_builds_a_formula():
    assert xlsx_hyperlink("https://example.com/blue") == '=HYPERLINK("https://example.com/blue")'


def test_xlsx_hyperlink_escapes_embedded_quotes():
    formula = xlsx_hyperlink('https://example.com/a"b')
    assert formula == '=HYPERLINK("https://example.com/a""b")'


def test_xlsx_hyperlink_strips_illegal_characters():
    assert xlsx_hyperlink("https://example.com/a\x08b") == '=HYPERLINK("https://example.com/ab")'


@pytest.mark.parametrize("value", ["", None])
def test_xlsx_hyperlink_is_empty_without_a_url(value):
    """=HYPERLINK("") is not a valid formula: the cell shows #VALUE!."""
    assert xlsx_hyperlink(value) == ""


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------


def test_row_from_result_maps_every_field():
    row = row_from_result("blue", "Example", result("Example", QueryStatus.CLAIMED))

    assert row == ReportRow(
        username="blue",
        site="Example",
        url_main="https://example.com",
        url_user="https://example.com/Example",
        status=QueryStatus.CLAIMED,
        http_status=200,
        response_time=0.01,
        context=None,
    )
    assert row.exists == "Claimed"
    assert row.claimed is True


def test_row_from_result_tolerates_missing_fields():
    row = row_from_result(
        "blue",
        "Example",
        {"status": QueryResult("blue", "Example", "https://example.com/blue", QueryStatus.UNKNOWN)},
    )

    assert row.url_main == ""
    assert row.url_user == ""
    assert row.http_status == ""
    assert row.response_time is None
    assert row.exists == "Unknown"
    assert row.claimed is False


def test_rows_default_to_the_claimed_sites(mixed_results):
    rows = rows_from_results("blue", mixed_results)

    assert [row.site for row in rows] == ["Found"]


def test_rows_keep_every_site_with_print_all(mixed_results):
    rows = rows_from_results("blue", mixed_results, print_all=True)

    assert [row.site for row in rows] == ["Found", "Free", "Unknown"]


def test_rows_are_empty_when_nothing_should_be_reported(mixed_results):
    assert rows_from_results("blue", mixed_results, print_found=False) == []


def test_rows_keep_the_order_of_the_results():
    results = {
        name: result(name, QueryStatus.CLAIMED) for name in ("Zulu", "Alpha", "Mike")
    }

    assert [row.site for row in rows_from_results("blue", results)] == ["Zulu", "Alpha", "Mike"]


def test_rows_of_an_empty_result_set(mixed_results):
    assert rows_from_results("blue", {}) == []


def test_claimed_count(mixed_results):
    rows = rows_from_results("blue", mixed_results, print_all=True)

    assert claimed_count(rows) == 1
    assert claimed_count([]) == 0


# ---------------------------------------------------------------------------
# File names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "username,expected",
    [
        ("blue", "blue"),
        ("../poc", "poc"),
        ("/tmp/x", "x"),
        ("a\\b", "b"),
        ("D:name", "D_name"),
        ("ünïcode", "ünïcode"),
    ],
)
def test_safe_result_filename(username, expected):
    assert safe_result_filename(username) == expected


@pytest.mark.parametrize("username", ["", ".", "..", "a/", "a\x00b"])
def test_safe_result_filename_refuses_unusable_names(username):
    with pytest.raises(ValueError):
        safe_result_filename(username)


def test_report_filename_applies_the_prefix():
    assert report_filename("blue", "csv", "run1_") == "run1_blue.csv"


def test_report_filename_without_a_prefix():
    assert report_filename("blue", "txt") == "blue.txt"


def test_report_filename_reduces_a_traversing_username():
    assert report_filename("../../blue", "csv") == "blue.csv"


@pytest.mark.parametrize("prefix", ["sub/dir/x_", "sub\\dir\\x_", "/abs/x_"])
def test_report_filename_refuses_a_prefix_with_a_separator(prefix):
    with pytest.raises(ReportError):
        report_filename("blue", "csv", prefix)


def test_report_path_prefers_output():
    assert report_path("blue", "csv", output="custom.csv") == "custom.csv"


def test_report_path_joins_the_folder():
    assert report_path("blue", "csv", folderoutput="out") == os.path.join("out", "blue.csv")


def test_report_path_uses_prefix_inside_the_folder():
    assert report_path("blue", "xlsx", folderoutput="out", prefix="run1_") == os.path.join(
        "out", "run1_blue.xlsx"
    )


def test_report_path_in_the_current_directory():
    assert report_path("blue", "txt") == "blue.txt"


def test_ensure_folder_creates_nested_folders(tmp_path):
    target = tmp_path / "reports" / "2026" / "december"

    ensure_folder(str(target))

    assert target.is_dir()


def test_ensure_folder_without_a_folder_does_nothing(tmp_path):
    ensure_folder(None)
    ensure_folder("")

    assert list(tmp_path.iterdir()) == []


def test_ensure_folder_existing_folder_is_fine(tmp_path):
    ensure_folder(str(tmp_path))
    ensure_folder(str(tmp_path))

    assert tmp_path.is_dir()


# ---------------------------------------------------------------------------
# Format lookup
# ---------------------------------------------------------------------------


def test_writer_for_known_formats():
    assert isinstance(writer_for("txt"), TextReportWriter)
    assert isinstance(writer_for("csv"), CsvReportWriter)
    assert isinstance(writer_for("xlsx"), XlsxReportWriter)


def test_writer_for_unknown_format():
    with pytest.raises(ReportError, match="unknown report format"):
        writer_for("pdf")


def test_writer_extensions_match_their_keys():
    for extension, writer in reports.WRITERS.items():
        assert writer.extension == extension


# ---------------------------------------------------------------------------
# Text report
# ---------------------------------------------------------------------------


def test_text_report_lists_the_claimed_sites(mixed_results, tmp_path):
    path = tmp_path / "blue.txt"

    write_txt_report(str(path), "blue", mixed_results)

    assert path.read_text(encoding="utf-8") == (
        "https://example.com/blue\n"
        "Total Websites Username Detected On : 1\n"
    )


def test_text_report_lists_only_claimed_sites_even_with_print_all(mixed_results, tmp_path):
    path = tmp_path / "blue.txt"

    write_txt_report(str(path), "blue", mixed_results, print_all=True)

    body = path.read_text(encoding="utf-8")
    assert "free.example" not in body
    assert "unknown.example" not in body


def test_text_report_of_an_empty_run(tmp_path):
    path = tmp_path / "blue.txt"

    write_txt_report(str(path), "blue", {})

    assert path.read_text(encoding="utf-8") == "Total Websites Username Detected On : 0\n"


def test_text_report_counts_every_claimed_site(tmp_path):
    results = {
        "A": result("A", QueryStatus.CLAIMED, "https://a.example/blue"),
        "B": result("B", QueryStatus.CLAIMED, "https://b.example/blue"),
        "C": result("C", QueryStatus.AVAILABLE, "https://c.example/blue"),
    }
    path = tmp_path / "blue.txt"

    write_txt_report(str(path), "blue", results)

    body = path.read_text(encoding="utf-8").splitlines()
    assert body[0] == "https://a.example/blue"
    assert body[1] == "https://b.example/blue"
    assert body[-1] == "Total Websites Username Detected On : 2"


# ---------------------------------------------------------------------------
# CSV report
# ---------------------------------------------------------------------------


def test_csv_report_header_and_row(mixed_results, tmp_path):
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "blue", mixed_results)

    rows = read_csv_rows(path)
    assert rows[0] == list(COLUMNS)
    assert rows[1] == [
        "blue",
        "Found",
        "https://example.com",
        "https://example.com/blue",
        "Claimed",
        "200",
        "0.01",
    ]
    assert len(rows) == 2


def test_csv_report_with_print_all_lists_every_site(mixed_results, tmp_path):
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "blue", mixed_results, print_all=True)

    rows = read_csv_rows(path)
    assert [row[1] for row in rows[1:]] == ["Found", "Free", "Unknown"]
    assert rows[3][4] == "Unknown"


def test_csv_report_leaves_the_response_time_empty_when_there_is_none(mixed_results, tmp_path):
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "blue", mixed_results, print_all=True)

    rows = read_csv_rows(path)
    assert rows[3][6] == ""


def test_csv_report_neutralises_formula_triggers(tmp_path):
    results = {"=cmd": result("=cmd", QueryStatus.CLAIMED, "https://example.com/blue")}
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "=blue", results)

    rows = read_csv_rows(path)
    assert rows[1][0] == "'=blue"
    assert rows[1][1] == "'=cmd"


def test_csv_report_keeps_control_characters_out_of_nothing(tmp_path):
    """CSV is plain text, so a control character is written as it is."""
    results = {"Site": result("Site", QueryStatus.CLAIMED, "https://example.com/a\x08b")}
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "blue", results)

    assert "a\x08b" in path.read_text(encoding="utf-8")


def test_csv_report_of_an_empty_run_is_the_header(tmp_path):
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "blue", {})

    assert read_csv_rows(path) == [list(COLUMNS)]


def test_csv_report_writes_one_row_per_line(tmp_path):
    results = {
        "A": result("A", QueryStatus.CLAIMED),
        "B": result("B", QueryStatus.CLAIMED),
    }
    path = tmp_path / "blue.csv"

    write_csv_report(str(path), "blue", results)

    assert len(path.read_text(encoding="utf-8").splitlines()) == 3


# ---------------------------------------------------------------------------
# XLSX report
# ---------------------------------------------------------------------------


def test_xlsx_report_columns_and_values(mixed_results, tmp_path):
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "blue", mixed_results)

    sheet = read_xlsx(path)
    assert [cell.value for cell in sheet[1]] == list(COLUMNS)
    assert sheet.cell(row=2, column=1).value == "blue"
    assert sheet.cell(row=2, column=2).value == "Found"
    assert sheet.cell(row=2, column=3).value == '=HYPERLINK("https://example.com")'
    assert sheet.cell(row=2, column=4).value == '=HYPERLINK("https://example.com/blue")'
    assert sheet.cell(row=2, column=5).value == "Claimed"
    assert sheet.cell(row=2, column=6).value == 200
    assert sheet.cell(row=2, column=7).value == 0.01
    assert sheet.max_row == 2


def test_xlsx_report_leaves_the_url_empty_for_a_rejected_username(tmp_path):
    results = {"Illegal": result("Illegal", QueryStatus.ILLEGAL, url_user="", http_status="")}
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "blue", results, print_all=True)

    sheet = read_xlsx(path)
    assert sheet.cell(row=2, column=4).value in (None, "")


def test_xlsx_report_strips_illegal_characters_from_text(tmp_path):
    results = {"Site": result("Site", QueryStatus.CLAIMED)}
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "blue\x08", results)

    sheet = read_xlsx(path)
    assert sheet.cell(row=2, column=1).value == "blue"


def test_xlsx_report_escapes_formula_triggers_in_text(tmp_path):
    results = {"=cmd": result("=cmd", QueryStatus.CLAIMED)}
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "=blue", results)

    sheet = read_xlsx(path)
    assert sheet.cell(row=2, column=1).value == "'=blue"
    assert sheet.cell(row=2, column=2).value == "'=cmd"


def test_xlsx_report_leaves_the_response_time_empty_when_there_is_none(mixed_results, tmp_path):
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "blue", mixed_results, print_all=True)

    sheet = read_xlsx(path)
    assert sheet.cell(row=4, column=7).value in (None, "")


def test_xlsx_report_is_readable_by_pandas(tmp_path):
    results = {"A": result("A", QueryStatus.CLAIMED)}
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "blue", results)

    frame = pd.read_excel(path)
    assert list(frame.columns) == list(COLUMNS)
    assert frame.loc[0, "name"] == "A"


def test_xlsx_report_of_an_empty_run_has_the_header(tmp_path):
    path = tmp_path / "blue.xlsx"

    write_xlsx_report(str(path), "blue", {})

    sheet = read_xlsx(path)
    assert [cell.value for cell in sheet[1]] == list(COLUMNS)
    assert sheet.max_row == 1


# ---------------------------------------------------------------------------
# Atomic writing
# ---------------------------------------------------------------------------


def test_write_file_creates_the_report(tmp_path, mixed_results):
    path = tmp_path / "blue.csv"
    rows = rows_from_results("blue", mixed_results, print_all=True)

    write_file(str(path), "csv", rows)

    assert path.is_file()
    assert len(read_csv_rows(path)) == 4


def test_write_file_leaves_no_temporary_files_behind(tmp_path, mixed_results):
    path = tmp_path / "blue.csv"

    write_file(str(path), "csv", rows_from_results("blue", mixed_results))

    assert sorted(item.name for item in tmp_path.iterdir()) == ["blue.csv"]


def test_write_file_keeps_the_previous_report_when_the_write_fails(tmp_path, mixed_results, monkeypatch):
    path = tmp_path / "blue.csv"
    path.write_text("previous report\n", encoding="utf-8")

    class Exploding(CsvReportWriter):
        def write(self, handle, rows):
            handle.write("partial row,")
            raise OSError("disk full")

    monkeypatch.setitem(reports.WRITERS, "csv", Exploding())

    with pytest.raises(OSError, match="disk full"):
        write_file(str(path), "csv", rows_from_results("blue", mixed_results))

    assert path.read_text(encoding="utf-8") == "previous report\n"
    assert [item.name for item in tmp_path.iterdir()] == ["blue.csv"]


def test_write_file_reports_an_unknown_format(tmp_path):
    with pytest.raises(ReportError, match="unknown report format"):
        write_file(str(tmp_path / "blue.pdf"), "pdf", [])


def test_write_file_writes_utf8_text(tmp_path, mixed_results):
    path = tmp_path / "blue.csv"
    rows = rows_from_results("ünïcode", mixed_results)

    write_file(str(path), "csv", rows)

    assert "ünïcode" in path.read_text(encoding="utf-8")


def test_write_file_overwrites_an_existing_report(tmp_path, mixed_results):
    path = tmp_path / "blue.csv"
    path.write_text("stale\n", encoding="utf-8")

    write_file(str(path), "csv", rows_from_results("blue", mixed_results))

    assert read_csv_rows(path)[0] == list(COLUMNS)


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def test_write_reports_writes_every_requested_format(mixed_results, tmp_path):
    summary = write_reports(
        formats=["txt", "csv", "xlsx"],
        username="blue",
        results=mixed_results,
        folderoutput=str(tmp_path),
    )

    assert summary.ok is True
    assert [item.extension for item in summary.written] == ["txt", "csv", "xlsx"]
    assert sorted(item.name for item in tmp_path.iterdir()) == ["blue.csv", "blue.txt", "blue.xlsx"]


def test_write_reports_creates_the_folder(mixed_results, tmp_path):
    folder = tmp_path / "reports" / "nested"

    summary = write_reports(
        formats=["csv"], username="blue", results=mixed_results, folderoutput=str(folder)
    )

    assert summary.ok is True
    assert (folder / "blue.csv").is_file()


def test_write_reports_counts_the_rows_it_wrote(mixed_results, tmp_path):
    summary = write_reports(
        formats=["csv"], username="blue", results=mixed_results, print_all=True
    )

    assert summary.written == [WrittenReport(path="blue.csv", extension="csv", rows=3)]


def test_write_reports_keeps_going_when_one_format_fails(mixed_results, tmp_path, monkeypatch):
    class Exploding(CsvReportWriter):
        def write(self, handle, rows):
            raise OSError("permission denied")

    monkeypatch.setitem(reports.WRITERS, "csv", Exploding())

    summary = write_reports(
        formats=["txt", "csv"], username="blue", results=mixed_results, folderoutput=str(tmp_path)
    )

    assert [item.extension for item in summary.written] == ["txt"]
    assert summary.failed == [
        FailedReport(path=str(tmp_path / "blue.csv"), extension="csv", reason="permission denied")
    ]
    assert summary.ok is False
    assert (tmp_path / "blue.txt").is_file()
    assert not (tmp_path / "blue.csv").exists()


def test_write_reports_uses_the_prefix(mixed_results, tmp_path):
    summary = write_reports(
        formats=["csv"],
        username="blue",
        results=mixed_results,
        folderoutput=str(tmp_path),
        prefix="run1_",
    )

    assert summary.written[0].path == str(tmp_path / "run1_blue.csv")


def test_write_reports_refuses_a_prefix_with_a_separator(mixed_results, tmp_path):
    with pytest.raises(ReportError):
        write_reports(
            formats=["csv"],
            username="blue",
            results=mixed_results,
            folderoutput=str(tmp_path),
            prefix="sub/x_",
        )


def test_write_reports_with_no_formats_does_nothing(mixed_results, tmp_path):
    summary = write_reports(formats=[], username="blue", results=mixed_results, folderoutput=str(tmp_path))

    assert summary == ReportSummary()
    assert summary.ok is True
    assert list(tmp_path.iterdir()) == []


def test_summary_defaults():
    summary = ReportSummary()

    assert summary.written == []
    assert summary.failed == []
    assert summary.ok is True
