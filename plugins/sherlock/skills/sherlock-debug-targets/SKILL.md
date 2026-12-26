---
name: sherlock-debug-targets
description: Debug Sherlock false positives, false negatives, WAF blocks, and exclusions. Use when a site mis-detects usernames, tuning errorMsg/errorType, using --dump-response/--site/--json PR manifests, or working with the exclusions list.
---

# Debug Sherlock site targets

When Sherlock marks a real account `Available` (false negative) or a missing account `Claimed` (false positive), fix the probe definition in `sherlock_project/resources/data.json` or understand exclusions/WAF behavior before changing code.

Issue templates under `.github/ISSUE_TEMPLATE/` cover false-positive and false-negative reports.

## Reproduce tightly

Always scope to one site while debugging:

```bash
sherlock --local --site GitHub --dump-response someuser
sherlock --local --site Reddit --verbose someuser
```

- `--local` uses the repo's `sherlock_project/resources/data.json` (ignores live CDN manifest and skips exclusions — see `main()` when `args.local` sets `honor_exclusions=False`).
- Without `--local`, the live manifest at `https://data.sherlockproject.xyz` is used and the exclusions file may drop known-bad targets.

### Test a pull request's manifest

`--json` accepts a PR number; Sherlock resolves that PR head and loads its `data.json`:

```bash
sherlock --json 1234 --site "Some Site" blue
```

You can also pass a file path or raw JSON URL.

## Interpret statuses

From `sherlock_project/result.py`:

| Status | Typical cause |
| --- | --- |
| `Claimed` | Probe thinks the profile exists |
| `Available` | Probe thinks it does not |
| `Illegal` | Username failed that site's `regexCheck` |
| `WAF` | Response looks like a bot/WAF block |
| `Unknown` | Timeout, connection error, or unexpected failure |

False positives often mean `errorType`/`errorMsg`/`errorCode` no longer match the unclaimed response. False negatives often mean claimed pages changed (new soft-404 text, login wall, or probe URL).

## Tuning checklist

1. **Capture both sides** — dump or save responses for `username_claimed` and a gibberish unclaimed name.
2. **Prefer `status_code`** when unclaimed returns a distinct HTTP status; it is the most stable method (see https://sherlockproject.xyz/adding-sites).
3. **For `message`** — update `errorMsg` (string or list) to text that appears only on unclaimed/error pages. Avoid strings that also appear on claimed profiles.
4. **For `response_url`** — ensure `errorUrl` matches the final redirect target for missing users.
5. **Consider `urlProbe`** — if the public `url` is JS-heavy or blocked, point probes at a stable unauthenticated endpoint while keeping `url` as the user-facing profile link.
6. **Headers** — some sites need `Accept-Language` or similar (see Reddit's entry).
7. **NSFW** — if a site is missing from default runs, check `isNSFW` and retry with `--nsfw`.

## Exclusions

Upstream maintains a false-positive exclusion list:

`https://raw.githubusercontent.com/sherlock-project/sherlock/refs/heads/exclusions/false_positive_exclusions.txt`

(`EXCLUSIONS_URL` in `sherlock_project/sites.py`.)

- Default online runs honor exclusions (site removed from the scan).
- `--ignore-exclusions` keeps those sites (may increase false positives).
- `--site NAME` also acts as do-not-exclude / do-not-remove for NSFW filtering when you explicitly request a site.
- `--local` does not honor exclusions.

If a site is chronically wrong in production but hard to fix immediately, maintainers may exclude it on the `exclusions` branch rather than delete the JSON entry. Persistent failures may lead to removal documented in `docs/removed-sites.md`.

## Proxy and timeout issues

```bash
sherlock --site GitHub -p socks5://127.0.0.1:1080 --timeout 30 someuser
```

Timeouts and middleboxes surface as `Unknown`. WAF pages surface as `WAF` — fixing those usually needs a better `urlProbe` or accepting that the target cannot be checked reliably from datacenter IPs.

## After a fix

```bash
python -m pytest tests/test_manifest.py -q
sherlock --local --site "Fixed Site" "$CLAIMED"
sherlock --local --site "Fixed Site" "noonewouldeverusethis7"
tox -e offline
```

Include claimed/unclaimed evidence in the PR or issue so reviewers can re-check quickly.
