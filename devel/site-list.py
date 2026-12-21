#!/usr/bin/env python
"""Generate the list of supported sites (output/sites.mdx) and sort data.json.

Names starting with a digit come first, the rest follow alphabetically without
regard to case. Paths do not depend on the current working directory.

With --check nothing is written: the script only verifies that every entry has
what the list needs, and reports whether data.json is sorted.
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = REPO_ROOT / "sherlock_project" / "resources" / "data.json"
OUTPUT_DIR = REPO_ROOT / "output"

DEFAULT_ENCODING = "utf-8"
SCHEMA_KEY = "$schema"


def site_sort_key(name: str) -> tuple:
    # The name itself is the last tie-breaker, so the order never depends on
    # the order of the input.
    return (not name[:1].isdigit(), name.casefold(), name)


def sort_data(data: dict) -> dict:
    """Return data with $schema first, then the sites in order."""
    return {name: data[name] for name in sorted(data, key=lambda name: (name != SCHEMA_KEY, site_sort_key(name)))}


def find_problems(data: dict) -> list:
    """Return a message for each entry that cannot be listed."""
    problems = []
    for name, info in data.items():
        if name == SCHEMA_KEY:
            continue
        if not isinstance(info, dict):
            problems.append(f"{name}: expected an object")
        elif not isinstance(info.get("urlMain"), str) or not info["urlMain"].strip():
            problems.append(f"{name}: missing or invalid urlMain")
    return problems


def render_sites_mdx(sites: dict) -> str:
    lines = [
        "---",
        "title: 'List of supported sites'",
        "sidebarTitle: 'Supported sites'",
        "icon: 'globe'",
        f"description: 'Sherlock currently supports **{len(sites)}** sites'",
        "---",
        "",
    ]
    for name, info in sites.items():
        is_nsfw = "**(NSFW)**" if info.get("isNSFW") else ""
        lines.append(f"1. [{name}]({info['urlMain']}) {is_nsfw}")
    return "\n".join(lines) + "\n"


def write_atomically(path: Path, content: str) -> None:
    """Replace path in one step, so an interrupted run leaves no partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates files only the owner can read, so keep the usual mode.
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with open(descriptor, "w", encoding=DEFAULT_ENCODING) as file:
            file.write(content)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify data.json without writing any file")
    parser.add_argument("--data-file", type=Path, default=DATA_PATH, help="data.json to read and sort")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR, help="folder for sites.mdx")
    args = parser.parse_args(argv)

    data = json.loads(args.data_file.read_text(encoding=DEFAULT_ENCODING))

    problems = find_problems(data)
    if problems:
        print("Cannot list these sites:", *problems, sep="\n  ", file=sys.stderr)
        return 1

    sorted_data = sort_data(data)
    if args.check:
        if list(data) != list(sorted_data):
            print(f"{args.data_file} is not sorted.", file=sys.stderr)
            return 1
        print(f"{args.data_file} is sorted and complete.")
        return 0

    sites = {name: info for name, info in sorted_data.items() if name != SCHEMA_KEY}
    write_atomically(args.output_dir / "sites.mdx", render_sites_mdx(sites))
    # Fields within an entry are sorted by name.
    content = json.dumps(
        {name: dict(sorted(info.items())) if isinstance(info, dict) else info for name, info in sorted_data.items()},
        indent=2,
    )
    write_atomically(args.data_file, content + "\n")

    print("Finished updating supported site listing!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
