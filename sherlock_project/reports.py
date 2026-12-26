"""Report writers for Sherlock results.

The three report formats used to be three functions in ``sherlock.py``, each
with its own idea of which rows belong in the report, which characters are
safe in a cell, and what happens when the write fails. This module gives them
one row model, one path resolution and one set of cell rules, so a change in
one format cannot drift from the others.

Every file is written atomically: the rows go to a temporary file in the
destination directory and are moved into place with :func:`os.replace`. A
failure part way through therefore leaves the previous report intact instead
of a truncated one, and a crash cannot leave a half-written workbook behind.

Public names that ``sherlock.py`` used to define are re-exported from here, so
callers that import them from the module keep working.
"""

from __future__ import annotations

import csv
import os
import tempfile
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import pandas as pd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from sherlock_project.result import QueryStatus


#: Column names of the CSV and XLSX reports, in order. They are part of the
#: output contract: tools read these files by column name.
COLUMNS: tuple[str, ...] = (
    "username",
    "name",
    "url_main",
    "url_user",
    "exists",
    "http_status",
    "response_time_s",
)

#: Names Windows reserves for devices. A file called ``CON`` or ``COM1`` (with
#: or without an extension) addresses the device instead of a file there.
WINDOWS_DEVICE_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)

#: Characters a spreadsheet program treats as the start of a formula.
FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


class ReportError(ValueError):
    """A report cannot be planned or written as asked."""


# ---------------------------------------------------------------------------
# Cell sanitising
# ---------------------------------------------------------------------------


def xml_safe(value):
    """Remove characters that are illegal in XLSX (XML 1.0) content.

    Usernames and site data can contain control characters which openpyxl
    writes verbatim, producing a spreadsheet that Excel cannot open. Strip them
    so the report stays readable. Non-string values pass through unchanged.
    """
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


#: Historical name of :func:`xml_safe`, kept for callers and tests.
xlsx_safe = xml_safe


def spreadsheet_safe(value):
    """Neutralize spreadsheet formula injection (OWASP recommendation).

    Cells whose text begins with one of ``= + - @`` or a tab/carriage return
    are interpreted as formulas when the report is opened in a spreadsheet
    program. Prefix such text with an apostrophe so it stays literal.
    """
    if isinstance(value, str) and value.startswith(FORMULA_TRIGGERS):
        return "'" + value
    return value


def xlsx_cell(value):
    """Make a plain-text XLSX cell value safe: legal XML, not a formula."""
    return spreadsheet_safe(xml_safe(value))


def xlsx_hyperlink(url):
    """Build a HYPERLINK formula for a URL, or plain text when there is none.

    Double quotes inside the URL (e.g. from an unusual username) would
    otherwise terminate the formula's string literal and corrupt the cell. A
    site that rejected the username has no profile URL at all, and
    ``=HYPERLINK("")`` is not a valid formula: the cell shows ``#VALUE!``
    instead of staying empty.
    """
    if not url:
        return ""
    safe_url = xml_safe(url).replace('"', '""')
    return f'=HYPERLINK("{safe_url}")'


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportRow:
    """One site's result, as a report row.

    Built from the dictionary :func:`sherlock_project.sherlock.sherlock`
    returns, so the writers never reach into the query result structure
    themselves.
    """

    username: str
    site: str
    url_main: str
    url_user: str
    status: QueryStatus
    http_status: object = ""
    response_time: float | None = None
    context: str | None = None

    @property
    def exists(self) -> str:
        """The status as the report spells it (``Claimed``, ``Available``...)."""
        return str(self.status)

    @property
    def claimed(self) -> bool:
        return self.status is QueryStatus.CLAIMED


def row_from_result(username: str, site: str, result: dict) -> ReportRow:
    """Build a :class:`ReportRow` from one site's entry in the results dict."""
    query_result = result["status"]
    return ReportRow(
        username=username,
        site=site,
        url_main=result.get("url_main") or "",
        url_user=result.get("url_user") or "",
        status=query_result.status,
        http_status=result.get("http_status", ""),
        response_time=query_result.query_time,
        context=query_result.context,
    )


def rows_from_results(
    username: str,
    results: dict,
    print_found: bool = True,
    print_all: bool = False,
) -> list[ReportRow]:
    """Build the report rows for one username.

    ``print_all`` keeps every site. Otherwise only the sites the username was
    found on are kept, which is the default the terminal output follows too.
    ``print_found`` is kept for the callers that pass it; a report with
    neither set is empty.
    """
    rows = []
    for site, result in results.items():
        row = row_from_result(username, site, result)
        if not print_all and not (print_found and row.claimed):
            continue
        rows.append(row)
    return rows


def claimed_count(rows: Iterable[ReportRow]) -> int:
    """How many of these rows are sites the username was found on."""
    return sum(1 for row in rows if row.claimed)


# ---------------------------------------------------------------------------
# File names and paths
# ---------------------------------------------------------------------------


def safe_result_filename(username: str) -> str:
    """Reduce a username to a single, safe filename component.

    Result files are named after the username, so a username containing path
    separators (for example ``../poc`` or an absolute path) would otherwise
    make the result file escape the output folder. Both "/" and "\\" are
    treated as separators on every platform. ":" is replaced, because on
    Windows "D:name" points to another drive and "name:x" to an alternate data
    stream.

    Raises ValueError if nothing usable remains (e.g. "..", "." or "a/").
    """
    filename = username.replace("\\", "/").split("/")[-1].replace(":", "_")
    if filename in ("", ".", "..") or "\x00" in filename:
        raise ValueError(f"username {username!r} cannot be used to name a result file")
    return filename


def report_filename(username: str, extension: str, prefix: str = "") -> str:
    """Return the file name of a report for one username.

    The prefix is part of the name, not a path: a separator in it would be
    dropped when the name is reduced to one component, which would put the
    report somewhere other than where the caller asked for it.
    """
    if any(separator in prefix for separator in ("/", "\\")):
        raise ReportError(
            f"report prefix {prefix!r} must not contain a path separator"
        )
    return safe_result_filename(f"{prefix}{safe_result_filename(username)}.{extension}")


def report_path(
    username: str,
    extension: str,
    output: str | None = None,
    folderoutput: str | None = None,
    prefix: str = "",
) -> str:
    """Return the path of the result file for a username and report format.

    ``output`` names the file outright. Otherwise the file is named after the
    username, inside ``folderoutput`` when one is given and in the current
    directory when it is not.
    """
    if output:
        return output
    filename = report_filename(username, extension, prefix)
    if folderoutput:
        return os.path.join(folderoutput, filename)
    return filename


def ensure_folder(folder: str | None) -> None:
    """Create the output folder, if one was asked for."""
    if folder:
        os.makedirs(folder, exist_ok=True)


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------


class ReportWriter:
    """Base class for the report formats.

    A writer turns rows into bytes (or text) for one file. It does not decide
    where the file goes and it does not open it: :func:`write_file` owns the
    destination so every format gets the same atomic behaviour.
    """

    extension: str = ""
    binary: bool = False

    def write(self, handle, rows: Sequence[ReportRow]) -> None:
        raise NotImplementedError


class TextReportWriter(ReportWriter):
    """The plain text report: one profile URL per line, then a total.

    Only sites the username was found on have a URL worth printing, so the
    text report lists the claimed rows whatever ``--print-all`` says.
    """

    extension = "txt"

    def write(self, handle, rows) -> None:
        claimed = [row for row in rows if row.claimed]
        for row in claimed:
            handle.write(row.url_user + "\n")
        handle.write(f"Total Websites Username Detected On : {len(claimed)}\n")


class CsvReportWriter(ReportWriter):
    """The CSV report: one row per site, same columns as the XLSX report."""

    extension = "csv"

    def write(self, handle, rows) -> None:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow(
                [
                    spreadsheet_safe(row.username),
                    spreadsheet_safe(row.site),
                    spreadsheet_safe(row.url_main),
                    spreadsheet_safe(row.url_user),
                    row.exists,
                    row.http_status,
                    "" if row.response_time is None else row.response_time,
                ]
            )


class XlsxReportWriter(ReportWriter):
    """The XLSX report: one sheet, same columns as the CSV report.

    The two URL columns are written as HYPERLINK formulas so the cells are
    clickable; every other text cell is sanitised so it cannot be read as a
    formula or break the XML.
    """

    extension = "xlsx"
    binary = True

    def write(self, handle, rows) -> None:
        frame = pd.DataFrame(
            {
                "username": [xlsx_cell(row.username) for row in rows],
                "name": [xlsx_cell(row.site) for row in rows],
                "url_main": [xlsx_hyperlink(row.url_main) for row in rows],
                "url_user": [xlsx_hyperlink(row.url_user) for row in rows],
                "exists": [row.exists for row in rows],
                "http_status": [row.http_status for row in rows],
                "response_time_s": [
                    "" if row.response_time is None else row.response_time
                    for row in rows
                ],
            },
            columns=list(COLUMNS),
        )
        # Pass an open file, because pandas rejects file names without an
        # Excel extension and --output can be any name.
        frame.to_excel(handle, sheet_name="sheet1", index=False, engine="openpyxl")


#: Writers by the extension the CLI names them with.
WRITERS: dict[str, ReportWriter] = {
    writer.extension: writer
    for writer in (TextReportWriter(), CsvReportWriter(), XlsxReportWriter())
}


def writer_for(extension: str) -> ReportWriter:
    """Return the writer for a format name, or raise :class:`ReportError`."""
    try:
        return WRITERS[extension]
    except KeyError:
        raise ReportError(
            f"unknown report format {extension!r}; expected one of "
            f"{', '.join(sorted(WRITERS))}"
        ) from None


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WrittenReport:
    """One report that was written."""

    path: str
    extension: str
    rows: int


@dataclass(frozen=True)
class FailedReport:
    """One report that could not be written, and why."""

    path: str
    extension: str
    reason: str


@dataclass
class ReportSummary:
    """What happened to the reports of one username."""

    written: list[WrittenReport] = field(default_factory=list)
    failed: list[FailedReport] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed


def write_file(path: str, extension: str, rows: Sequence[ReportRow]) -> None:
    """Write one report to ``path``, atomically.

    The rows are written to a temporary file in the destination directory and
    moved into place once they are complete. An exception part way through
    leaves no temporary file behind and does not touch an existing report.
    """
    writer = writer_for(extension)
    directory = os.path.dirname(os.path.abspath(path)) or "."
    handle = None
    temporary_path = None
    try:
        file_descriptor, temporary_path = tempfile.mkstemp(
            prefix=".sherlock-report-", suffix=f".{extension}", dir=directory
        )
        if writer.binary:
            handle = os.fdopen(file_descriptor, "wb")
        else:
            handle = os.fdopen(file_descriptor, "w", encoding="utf-8", newline="")
        writer.write(handle, rows)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if handle is not None:
            handle.close()
        if temporary_path is not None and os.path.exists(temporary_path):
            try:
                os.unlink(temporary_path)
            except OSError:
                # A leftover temporary file is untidy, not a reason to fail the
                # report that was written successfully.
                pass


def write_reports(
    *,
    formats: Sequence[str],
    username: str,
    results: dict,
    output: str | None = None,
    folderoutput: str | None = None,
    prefix: str = "",
    print_found: bool = True,
    print_all: bool = False,
) -> ReportSummary:
    """Write every requested format for one username.

    A format that fails is recorded in the summary and the remaining formats
    are still written, so one unreadable destination does not cost the caller
    the other reports.
    """
    rows = rows_from_results(username, results, print_found, print_all)
    summary = ReportSummary()
    for extension in formats:
        path = report_path(username, extension, output, folderoutput, prefix)
        try:
            ensure_folder(folderoutput)
            write_file(path, extension, rows)
        except OSError as error:
            summary.failed.append(FailedReport(path, extension, str(error)))
            continue
        summary.written.append(WrittenReport(path, extension, len(rows)))
    return summary


# ---------------------------------------------------------------------------
# Compatible single-format helpers
# ---------------------------------------------------------------------------


def write_txt_report(result_file, username, results, print_found=True, print_all=False):
    """Write the text report. Kept for callers of the old function."""
    rows = rows_from_results(username, results, print_found, print_all)
    write_file(result_file, "txt", rows)


def write_csv_report(result_file, username, results, print_found=True, print_all=False):
    """Write the CSV report. Kept for callers of the old function."""
    rows = rows_from_results(username, results, print_found, print_all)
    write_file(result_file, "csv", rows)


def write_xlsx_report(result_file, username, results, print_found=True, print_all=False):
    """Write the XLSX report. Kept for callers of the old function."""
    rows = rows_from_results(username, results, print_found, print_all)
    write_file(result_file, "xlsx", rows)
