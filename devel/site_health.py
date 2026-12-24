"""Daily health check for the sites in data.json.

    check   Query every site and write the verdicts to a JSON file.
    report  Compare the verdicts with earlier days, manage one issue per
            site, and prepare moves between data.json and quarantine.json.

`check` contacts the sites and needs no credentials. `report` never contacts
them and needs only the standard library and an authenticated `gh`.
"""

import argparse
import datetime
import json
import random
import re
import string
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "sherlock_project/resources/data.json"
QUARANTINE = ROOT / "devel/quarantine.json"
LABEL = "health check"

OK = "ok"
INCONCLUSIVE = "inconclusive"
FALSE_POSITIVE = "false positive"
FALSE_NEGATIVE = "false negative"
USERNAME_MISSING = "username missing"
QUARANTINED_KINDS = (FALSE_POSITIVE, FALSE_NEGATIVE)

THRESHOLD = 3  # Days in a row before a result is acted on
MAX_NEW_ISSUES = 5  # Per run
RANDOM_USERNAMES = 3  # All of them must be "found" to call it a false positive
# Above these shares the runner or Sherlock is the likely problem, not the sites
MAX_FAILING = 0.25
MAX_INCONCLUSIVE = 0.5


# --- check ---------------------------------------------------------------


def random_username(pattern):
    """Return a username that almost certainly does not exist, valid for the site."""
    for length in (16, 14, 12, 10, 20, 8, 6):
        for alphabet in (
            string.ascii_lowercase + string.digits,
            string.ascii_lowercase,
            string.digits,
        ):
            for _ in range(5):
                name = random.choice(alphabet) + "".join(
                    random.choices(alphabet, k=length - 1)
                )
                if not pattern or re.search(pattern, name):
                    return name
    import rstr

    return min(
        (rstr.xeger(pattern) for _ in range(20)), key=lambda name: abs(len(name) - 16)
    )


def query(name, info, username):
    from sherlock_project.notify import QueryNotify
    from sherlock_project.sherlock import sherlock

    result = sherlock(username, {name: info}, QueryNotify(), timeout=30)[name]
    return {
        "username": username,
        "status": result["status"].status.name,
        "http": result["http_status"],
    }


def refused(answer):
    """Tell whether the site turned the request away (login, block, rate limit...).

    Sherlock can read such an answer as "found" or "not found", but it says
    nothing about the username.
    """
    code = answer["http"]
    # 202 is what several bot checks answer while the browser solves a challenge
    return (
        not isinstance(code, int)
        or code == 202
        or code >= 500
        or (400 <= code < 500 and code not in (404, 410))
    )


def classify(claimed, randoms, error_type):
    """Turn the answers for the claimed and the random usernames into a verdict."""
    if any(refused(answer) for answer in [claimed, *randoms]):
        return INCONCLUSIVE
    unknown_user = next((r for r in randoms if r["status"] == "AVAILABLE"), None)
    if randoms and all(r["status"] == "CLAIMED" for r in randoms):
        return FALSE_POSITIVE
    if claimed["status"] == "AVAILABLE":
        if unknown_user is None:
            return INCONCLUSIVE
        # The site answers for this user exactly as for one that does not
        # exist, with an answer that means "no such user".
        same = claimed["http"] == unknown_user["http"]
        explicit = claimed["http"] in (200, 404, 410) or "response_url" in error_type
        return USERNAME_MISSING if same and explicit else FALSE_NEGATIVE
    if claimed["status"] == "CLAIMED" and unknown_user:
        return OK
    return INCONCLUSIVE


def check_site(name, info):
    try:
        claimed = query(name, info, info["username_claimed"])
        if claimed["status"] == "AVAILABLE":
            time.sleep(5)
            claimed = query(name, info, info["username_claimed"])
        randoms = []
        for _ in range(RANDOM_USERNAMES):
            randoms.append(query(name, info, random_username(info.get("regexCheck"))))
            if randoms[-1]["status"] != "CLAIMED":
                break
        verdict = classify(claimed, randoms, info["errorType"])
        return {"verdict": verdict, "claimed": claimed, "randoms": randoms}
    except Exception as error:  # One site must not stop the whole check
        return {"verdict": INCONCLUSIVE, "error": f"{type(error).__name__}: {error}"}


def load_sites():
    """Quarantined sites are checked too, to notice when they recover."""
    data = json.loads(DATA.read_text(encoding="utf-8"))
    data.pop("$schema", None)
    quarantine = json.loads(QUARANTINE.read_text(encoding="utf-8"))
    return data, quarantine


def check(args):
    data, quarantine = load_sites()
    sites = {**{name: item["entry"] for name, item in quarantine.items()}, **data}
    if args.sites:
        sites = {name: sites[name] for name in args.sites.split(",")}
    with ThreadPoolExecutor(args.workers) as pool:
        results = dict(zip(sites, pool.map(check_site, sites, sites.values())))
    Path(args.results).write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(dict(Counter(r["verdict"] for r in results.values())))
    for name, result in results.items():
        if result["verdict"] not in (OK, INCONCLUSIVE):
            print(f"{result['verdict']}: {name}")


# --- report --------------------------------------------------------------


def implausible(results):
    """Return why the results as a whole cannot be trusted, or None."""
    counts = Counter(r["verdict"] for r in results.values())
    total = len(results) or 1
    if counts[INCONCLUSIVE] / total > MAX_INCONCLUSIVE:
        return f"{counts[INCONCLUSIVE]} of {total} sites gave no usable answer"
    failing = total - counts[OK] - counts[INCONCLUSIVE]
    if failing / total > MAX_FAILING:
        return f"{failing} of {total} sites look broken at once"
    return None


def update_state(state, results, data, quarantine, open_issues, today):
    """Record today's verdicts in `state` and return the issue changes to make."""
    actions = []
    for name in [n for n in state if n not in data and n not in quarantine]:
        if state.pop(name)["issue"] in open_issues:
            actions.append(("close", name, "The site is no longer in the site list."))

    for name, result in results.items():
        verdict = result["verdict"]
        entry = state.get(name)
        if verdict == INCONCLUSIVE or (name not in data and name not in quarantine):
            continue
        if entry is None:
            if verdict == OK and name not in quarantine:
                continue
            entry = state[name] = {
                "kind": None,
                "bad": 0,
                "good": 0,
                "issue": None,
                "reported": None,
                "last": None,
            }
        if entry["last"] == today:  # A second run on the same day is not another day
            continue
        entry["last"] = today

        if verdict == OK:
            entry["bad"] = 0
            entry["good"] += 1
            if entry["good"] >= THRESHOLD and name in data:
                if entry["issue"] in open_issues:
                    actions.append(
                        (
                            "close",
                            name,
                            f"The site passed {THRESHOLD} daily checks in a row.",
                        )
                    )
                del state[name]
            continue

        entry["good"] = 0
        entry["bad"] = entry["bad"] + 1 if entry["kind"] == verdict else 1
        entry["kind"] = verdict
        if (
            entry["issue"]
            and entry["bad"] >= THRESHOLD
            and entry["reported"] != verdict
        ):
            entry["reported"] = verdict
            if entry["issue"] in open_issues:
                actions.append(
                    ("comment", name, f"The daily result is now: **{verdict}**.")
                )

    ready = [n for n, e in state.items() if e["bad"] >= THRESHOLD and not e["issue"]]
    ready.sort(
        key=lambda n: (state[n]["kind"] not in QUARANTINED_KINDS, -state[n]["bad"])
    )
    actions += [("open", name, None) for name in ready[:MAX_NEW_ISSUES]]
    return actions


def plan_moves(state, data, quarantine, open_issues):
    """Return the sites to quarantine and the sites to restore.

    Closing an issue by hand dismisses it, so that site is left alone.
    """
    out = [
        n
        for n, e in state.items()
        if n in data
        and e["issue"] in open_issues
        and e["reported"] in QUARANTINED_KINDS
        and e["good"] < THRESHOLD
    ]
    back = [
        n
        for n, e in state.items()
        if n in quarantine and n not in data and e["good"] >= THRESHOLD
    ]
    return sorted(out), sorted(back)


def marker(name):
    return f"<!-- site-health: {json.dumps(name)} -->"


def describe(answer):
    return f"| `{answer['username']}` | {answer['status'].lower()} | {answer['http']} |"


def issue_text(name, info, entry, result):
    kind = entry["kind"]
    title = {
        FALSE_POSITIVE: f"False positive: {name}",
        FALSE_NEGATIVE: f"False negative: {name}",
        USERNAME_MISSING: f"Claimed username not found: {name}",
    }[kind]
    meaning = {
        FALSE_POSITIVE: "Sherlock reports random usernames as existing on this site.",
        FALSE_NEGATIVE: "Sherlock does not find the claimed username, and the site answers "
        "differently than for a username that does not exist.",
        USERNAME_MISSING: "The site answers for the claimed username as if it does not exist. The account "
        "may be deleted or renamed. A site that moved or hid its profiles looks the same.",
    }[kind]
    fix = (
        "If the account is gone, set `username_claimed` in `data.json` to one that exists. "
        "If it still exists, the detection needs fixing."
        if kind == USERNAME_MISSING
        else "The site is proposed for quarantine in a pull request. Fix the detection, or remove the site if it cannot be fixed."
    )
    rows = "\n".join(describe(a) for a in [result["claimed"], *result["randoms"]])
    body = f"""{meaning} This happened on {entry["bad"]} daily checks in a row.

| Username | Sherlock's answer | HTTP status |
|---|---|---|
{rows}

The first row is the claimed username, the others are random.

- Site: {info["urlMain"]}
- Claimed profile: {info["url"].replace("{}", info["username_claimed"])}

### What to do

1. Check from a normal connection, since some sites only misbehave for GitHub's servers:
   `sherlock --local --site "{name}" {result["claimed"]["username"]} {result["randoms"][0]["username"]}`
2. {fix}
3. If it works for you, close this issue. The site is then left alone until it has recovered and failed again.

This issue closes itself after {THRESHOLD} good daily checks in a row.

{marker(name)}
"""
    return title, body


def entry_spans(text):
    """Yield (key, start, end) for each top-level member, without reformatting the file."""
    decoder = json.JSONDecoder()
    position = text.index("{") + 1
    while True:
        start = re.compile(r"[\s,]*").match(text, position).end()
        if text[start] == "}":
            return
        key, position = decoder.raw_decode(text, start)
        position = re.compile(r"\s*:\s*").match(text, position).end()
        _, position = decoder.raw_decode(text, position)
        yield key, start, position


def remove_entry(text, name):
    spans = list(entry_spans(text))
    index = next(i for i, span in enumerate(spans) if span[0] == name)
    if index + 1 < len(spans):
        return text[: spans[index][1]] + text[spans[index + 1][1] :]
    return text[: spans[index - 1][2]] + text[spans[index][2] :]


def insert_entry(text, name, info):
    block = json.dumps({name: info}, indent=2, ensure_ascii=False)[1:-1].strip()
    spans = [span for span in entry_spans(text) if span[0] != "$schema"]
    after = next((span for span in spans if span[0].casefold() > name.casefold()), None)
    if after:
        return text[: after[1]] + block + ",\n  " + text[after[1] :]
    return text[: spans[-1][2]] + ",\n  " + block + text[spans[-1][2] :]


def apply_moves(out, back, state, quarantine, today):
    text = DATA.read_text(encoding="utf-8")
    data = json.loads(text)
    for name in out:
        quarantine[name] = {
            "reason": state[name]["reported"],
            "issue": state[name]["issue"],
            "date": today,
            "entry": data[name],
        }
        text = remove_entry(text, name)
    for name in back:
        text = insert_entry(text, name, quarantine.pop(name)["entry"])
    json.loads(text)
    DATA.write_text(text, encoding="utf-8", newline="\n")
    ordered = dict(sorted(quarantine.items(), key=lambda item: item[0].casefold()))
    QUARANTINE.write_text(
        json.dumps(ordered, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def moves_text(out, back, state):
    lines = [
        "Prepared by the daily site health check. It is rebuilt every day, so edits to this branch are lost.",
        "",
    ]
    if out:
        lines += ["### Move to `devel/quarantine.json`", ""]
        lines += [
            f"- **{n}**: {state[n]['reported']}, see #{state[n]['issue']}" for n in out
        ] + [""]
    if back:
        lines += ["### Restore to `data.json`", ""]
        lines += [
            f"- **{n}**: passed {state[n]['good']} daily checks in a row" for n in back
        ] + [""]
    lines += [
        "**Before merging,** check the sites from a normal connection. Some only misbehave for GitHub's servers. "
        "To leave a site where it is, close its issue, and the next run drops it from here.",
        "",
        "Checks may not start by themselves on this pull request. Closing and reopening it starts them.",
    ]
    return "\n".join(lines) + "\n"


def gh(*args):
    return subprocess.run(
        ["gh", *args], check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ).stdout


def fetch_open_issues():
    """Return {number: body} for the open issues made by this check."""
    found = gh(
        "issue",
        "list",
        "--label",
        LABEL,
        "--state",
        "open",
        "--limit",
        "1000",
        "--json",
        "number,body",
    )
    return {issue["number"]: issue["body"] for issue in json.loads(found)}


def perform(action, name, text, state, issue_numbers, sites, results, dry_run):
    if action == "open":
        entry = state[name]
        title, body = issue_text(name, sites[name], entry, results[name])
        print(f"open issue: {title}")
        if dry_run:
            return
        labels = [LABEL] + (
            [entry["kind"]] if entry["kind"] in QUARANTINED_KINDS else []
        )
        url = gh(
            "issue",
            "create",
            "--title",
            title,
            "--body",
            body,
            *(f"--label={label}" for label in labels),
        )
        entry["issue"] = int(url.strip().rsplit("/", 1)[1])
        entry["reported"] = entry["kind"]
    else:
        number = issue_numbers[name]
        print(f"{action} issue #{number} ({name}): {text}")
        if dry_run:
            return
        if action == "close":
            gh("issue", "close", str(number), "--comment", text)
        else:
            gh("issue", "comment", str(number), "--body", text)


def report(args):
    results = json.loads(Path(args.results).read_text(encoding="utf-8"))
    problem = implausible(results)
    if problem:
        sys.exit(f"Not trusting this run, nothing was changed: {problem}.")

    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    state_file = Path(args.state)
    state = (
        json.loads(state_file.read_text(encoding="utf-8"))
        if state_file.exists()
        else {}
    )
    data, quarantine = load_sites()
    sites = {**{name: item["entry"] for name, item in quarantine.items()}, **data}
    open_issues = fetch_open_issues()

    # Adopt issues that an interrupted run opened but did not record.
    for name, entry in state.items():
        if entry["issue"] is None:
            entry["issue"] = next(
                (n for n, body in open_issues.items() if marker(name) in body), None
            )
            if entry["issue"]:
                entry["reported"] = entry["kind"]

    issue_numbers = {name: entry["issue"] for name, entry in state.items()}
    actions = update_state(state, results, data, quarantine, open_issues, today)
    try:
        for action, name, text in actions:
            perform(
                action, name, text, state, issue_numbers, sites, results, args.dry_run
            )
            if action == "open" and not args.dry_run:
                open_issues[state[name]["issue"]] = ""
    finally:
        if not args.dry_run:
            state_file.write_text(
                json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )

    out, back = plan_moves(state, data, quarantine, open_issues)
    print(f"quarantine: {out}\nrestore: {back}")
    if (out or back) and not args.dry_run:
        apply_moves(out, back, state, quarantine, today)
        Path(args.pr_body).write_text(moves_text(out, back, state), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("check")
    command.add_argument("--results", required=True)
    command.add_argument("--workers", type=int, default=20)
    command.add_argument(
        "--sites", help="Comma-separated site names, instead of every site"
    )
    command.set_defaults(run=check)
    command = commands.add_parser("report")
    command.add_argument("--results", required=True)
    command.add_argument("--state", required=True)
    command.add_argument("--pr-body", required=True)
    command.add_argument(
        "--dry-run", action="store_true", help="Only print what would be done"
    )
    command.set_defaults(run=report)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
