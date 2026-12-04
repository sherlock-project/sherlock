"""Sherlock Export Module

Writes query results to files (txt, csv, xlsx, json, html).

Every writer takes the ``results`` dictionary returned by
:func:`sherlock_project.sherlock.sherlock` and never touches the network.
"""

from __future__ import annotations

import csv
import html
import json
import os
from collections import Counter
from datetime import datetime, timezone
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from sherlock_project.result import QueryStatus

CSV_HEADER = [
    "username",
    "name",
    "url_main",
    "url_user",
    "exists",
    "http_status",
    "response_time_s",
]


def output_path(username: str, extension: str, folder: str | None = None,
                explicit: str | None = None) -> str:
    """Build the path of an output file.

    ``explicit`` wins when given; otherwise ``<folder>/<username>.<extension>``
    (the folder is created if needed), or ``<username>.<extension>`` in the
    current directory.
    """
    if explicit:
        return explicit
    filename = f"{username}.{extension}"
    if folder:
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, filename)
    return filename


def iter_rows(username: str, results: dict, only_found: bool) -> Iterable[list[Any]]:
    """Yield one CSV-style row per site, optionally only claimed ones."""
    for site, data in results.items():
        status = data["status"].status
        if only_found and status != QueryStatus.CLAIMED:
            continue
        query_time = data["status"].query_time
        yield [
            username,
            site,
            data.get("url_main", ""),
            data.get("url_user", ""),
            str(status),
            data.get("http_status", ""),
            "" if query_time is None else query_time,
        ]


def write_txt(path: str, results: dict) -> int:
    """Write found profile URLs, one per line, plus a total. Returns the total."""
    found = 0
    with open(path, "w", encoding="utf-8") as file:
        for data in results.values():
            if data["status"].status == QueryStatus.CLAIMED:
                found += 1
                file.write(data["url_user"] + "\n")
        file.write(f"Total Websites Username Detected On : {found}\n")
    return found


def write_csv(path: str, username: str, results: dict, only_found: bool) -> None:
    with open(path, "w", newline="", encoding="utf-8") as report:
        writer = csv.writer(report)
        writer.writerow(CSV_HEADER)
        writer.writerows(iter_rows(username, results, only_found))


def is_web_url(url: Any) -> bool:
    """True only for http(s) URLs: the only ones safe to make clickable."""
    if not isinstance(url, str) or not url:
        return False
    try:
        return urlsplit(url).scheme.lower() in ("http", "https")
    except ValueError:
        return False


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _excel_text(value: Any) -> Any:
    """Keep spreadsheet text from being read as a formula.

    Site names come from a manifest that may be remote, and usernames from
    the command line: a value such as '=cmd|...' must stay plain text.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _excel_link(url: Any) -> Any:
    """A HYPERLINK formula for http(s) URLs, plain (neutralised) text otherwise."""
    if not url:
        return ""
    if not is_web_url(url):
        return _excel_text(url)
    # Inside an Excel string literal a double quote is written twice; without
    # this a quote in the URL could close the string and inject a formula.
    return '=HYPERLINK("{}")'.format(url.replace('"', '""'))


def write_xlsx(path: str, username: str, results: dict, only_found: bool) -> None:
    # pandas is heavy to import: only pay for it when an xlsx is requested.
    import pandas as pd

    rows = [
        [_excel_link(cell) if CSV_HEADER[i] in ("url_main", "url_user") else _excel_text(cell)
         for i, cell in enumerate(row)]
        for row in iter_rows(username, results, only_found)
    ]
    frame = pd.DataFrame(rows, columns=CSV_HEADER)
    frame.to_excel(path, sheet_name="sheet1", index=False)


def build_report(username: str, results: dict) -> dict[str, Any]:
    """Machine-readable summary of one username search (all statuses kept)."""
    entries = []
    for site, data in results.items():
        result = data["status"]
        http_status = data.get("http_status")
        entries.append({
            "site": site,
            "url_main": data.get("url_main"),
            "url_user": data.get("url_user") or None,
            "status": str(result.status),
            "http_status": http_status if isinstance(http_status, int) else None,
            "response_time_s": None if result.query_time is None else round(result.query_time, 3),
            "context": result.context,
        })
    counts = Counter(entry["status"] for entry in entries)
    return {
        "username": username,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {str(s): counts.get(str(s), 0) for s in QueryStatus},
        "results": entries,
    }


def write_json(path: str, username: str, results: dict) -> None:
    with open(path, "w", encoding="utf-8") as file:
        json.dump(build_report(username, results), file, ensure_ascii=False, indent=2)
        file.write("\n")


_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sherlock report: {username}</title>
<style>
:root {{ color-scheme: light dark; --bg:#fff; --fg:#1b1b1f; --muted:#666; --line:#e3e3e8; --ok:#137333; --warn:#b06000; --bad:#b3261e; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#121214; --fg:#e8e8ec; --muted:#9a9aa3; --line:#2a2a30; --ok:#6dd58c; --warn:#f2b45a; --bad:#f28b82; }} }}
body {{ margin:0; padding:24px 16px; background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, sans-serif; }}
main {{ max-width:960px; margin:0 auto; }}
h1 {{ font-size:22px; margin:0 0 4px; }} .muted {{ color:var(--muted); }}
.stats {{ display:flex; flex-wrap:wrap; gap:8px; margin:16px 0 24px; }}
.stat {{ border:1px solid var(--line); border-radius:8px; padding:8px 12px; min-width:90px; }}
.stat b {{ display:block; font-size:20px; }}
table {{ width:100%; border-collapse:collapse; }} th, td {{ text-align:left; padding:6px 8px; border-bottom:1px solid var(--line); vertical-align:top; }}
td.url {{ word-break:break-all; }} a {{ color:inherit; }}
.Claimed {{ color:var(--ok); }} .WAF, .Unknown {{ color:var(--warn); }} .Available, .Illegal {{ color:var(--muted); }}
details {{ margin-top:24px; }} summary {{ cursor:pointer; }}
</style>
</head>
<body><main>
<h1>Sherlock report: {username}</h1>
<div class="muted">Generated {generated_at} &middot; {total} sites checked</div>
<div class="stats">{stats}</div>
<h2>Accounts found ({found})</h2>
{found_table}
<details><summary>All other results ({others})</summary>
{other_table}
</details>
<p class="muted">A match means the profile URL answered like an existing account. Verify each one by hand before relying on it.</p>
</main></body></html>
"""


def _table(entries: list[dict[str, Any]]) -> str:
    if not entries:
        return '<p class="muted">None.</p>'
    rows = []
    for e in entries:
        url = e["url_user"]
        if is_web_url(url):
            link = f'<a href="{html.escape(url)}" rel="noopener noreferrer">{html.escape(url)}</a>'
        else:
            # A manifest can be loaded from a remote URL: never turn a
            # javascript:, data: or other scheme into a clickable link.
            link = html.escape(url or "")
        detail = e["context"] or (f"HTTP {e['http_status']}" if e["http_status"] else "")
        rows.append(
            f'<tr><td>{html.escape(e["site"])}</td><td class="url">{link}</td>'
            f'<td class="{html.escape(e["status"])}">{html.escape(e["status"])}</td>'
            f'<td class="muted">{html.escape(str(detail))}</td></tr>'
        )
    return ("<table><thead><tr><th>Site</th><th>Profile</th><th>Status</th><th>Detail</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>")


def write_html(path: str, username: str, results: dict) -> None:
    """Write a self-contained, offline HTML report (no external assets)."""
    report = build_report(username, results)
    entries = sorted(report["results"], key=lambda e: e["site"].lower())
    found = [e for e in entries if e["status"] == str(QueryStatus.CLAIMED)]
    others = [e for e in entries if e["status"] != str(QueryStatus.CLAIMED)]
    stats = "".join(
        f'<div class="stat"><b>{count}</b><span class="muted">{html.escape(name)}</span></div>'
        for name, count in report["summary"].items()
    )
    page = _HTML_TEMPLATE.format(
        username=html.escape(username),
        generated_at=html.escape(report["generated_at"]),
        total=len(entries),
        stats=stats,
        found=len(found),
        found_table=_table(found),
        others=len(others),
        other_table=_table(others),
    )
    with open(path, "w", encoding="utf-8") as file:
        file.write(page)
