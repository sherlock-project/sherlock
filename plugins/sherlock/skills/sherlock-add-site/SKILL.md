---
name: sherlock-add-site
description: Add or update a Sherlock site target in sherlock_project/resources/data.json. Use when contributing a new network, choosing errorType detection, setting url/urlProbe/regexCheck/username_claimed, or validating the manifest schema.
---

# Add a Sherlock site target

New sites live in `sherlock_project/resources/data.json` and must satisfy `sherlock_project/resources/data.schema.json`. Project guide: https://sherlockproject.xyz/adding-sites and https://sherlockproject.xyz/contribute.

## Before you edit

1. Confirm the site exposes a **stable per-username URL** (or an unauthenticated probe URL).
2. Search `data.json` and `docs/removed-sites.md` so you are not re-adding a removed or duplicate target.
3. Prefer opening a feature discussion first for large behavioral changes; for site entries, PRs with tests are the norm.

## Required fields

Each target key is a human-readable site name. Required properties:

| Field | Meaning |
| --- | --- |
| `url` | Profile URL template; `{}` is replaced with the username |
| `urlMain` | Site home URL |
| `errorType` | Detection method: `status_code`, `message`, or `response_url` (string or array of those) |
| `username_claimed` | A username known to exist (used by tests) |

Strongly expected for CI/tests (documented as needed for tests to pass):

- `username_unclaimed` — a username that does **not** exist

Optional but common:

- `regexCheck` — regex of allowed usernames (invalid → `Illegal`)
- `urlProbe` — alternate URL/API used only for existence checks (still unauthenticated)
- `errorMsg` — required when `errorType` includes `message` (string or array)
- `errorCode` — optional HTTP code(s) for `status_code` detection
- `errorUrl` — required when `errorType` includes `response_url`
- `headers` / `request_payload` / `request_method` — customize the probe (`GET` default; `POST`/`HEAD`/`PUT` allowed)
- `isNSFW` — `true` to hide unless the user passes `--nsfw`
- `tags` — string or array of tags
- `__comment__` — human note only; not parsed by Sherlock

## Detection methods

Pick the **most reliable** method that works:

### `status_code` (preferred)

Claimed profiles return success; unclaimed return a distinct status (often 404).

```json
"BuzzFeed": {
  "errorType": "status_code",
  "url": "https://buzzfeed.com/{}",
  "urlMain": "https://buzzfeed.com/",
  "username_claimed": "blue",
  "username_unclaimed": "noonewouldeverusethis77"
}
```

### `message`

Both claimed and unclaimed may return 200; detect absence via error text in the body (`errorMsg`). Fragile if the site copy changes.

```json
"Reddit": {
  "errorMsg": "Sorry, nobody on Reddit goes by that name.",
  "errorType": "message",
  "headers": {
    "accept-language": "en-US,en;q=0.9"
  },
  "url": "https://www.reddit.com/user/{}",
  "urlMain": "https://www.reddit.com/",
  "username_claimed": "blue"
}
```

### `response_url`

Absence is detected by comparing the final URL to `errorUrl` (redirect-away pattern).

```json
"Avizo": {
  "errorType": "response_url",
  "errorUrl": "https://www.avizo.cz/",
  "url": "https://www.avizo.cz/{}/",
  "urlMain": "https://www.avizo.cz/",
  "username_claimed": "blue"
}
```

Use `urlProbe` when the public profile URL is unreliable but an API/HTML probe works, e.g. Instagram-style entries that probe a mirror while keeping the canonical `url` for display.

## Validate locally

```bash
# Schema (offline)
python -m pytest tests/test_manifest.py -q

# Probe only the new site against claimed + clearly fake names
sherlock --local --site "Your Site Name" known_claimed_user
sherlock --local --site "Your Site Name" noonewouldeverusethis7

# Optional: dump bodies while tuning message/status detection
sherlock --local --site "Your Site Name" --dump-response noonewouldeverusethis7
```

Also run the broader suite before a PR (from contribute docs / `tox`):

```bash
tox -e offline
# or
python -m pytest -m "not online" -q
```

## Contribute workflow

1. Add the JSON entry (keep keys alphabetically consistent with surrounding style).
2. Ensure `username_claimed` / `username_unclaimed` are accurate.
3. Manually verify no false positive (fake user reported claimed) and no false negative (real user reported available).
4. Do not remove flaky sites without cause; prefer fixing detection or documenting removal in `docs/removed-sites.md`.
5. Submit a PR against `sherlock-project/sherlock` with a clear description of the detection method and test usernames.
