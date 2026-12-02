---
name: sherlock-username-search
description: Run Sherlock to find where a username exists across 400+ social networks. Use when searching usernames, exporting CSV/XLSX/txt results, limiting sites, using Docker/pipx, proxies, NSFW filtering, or {?} username variants.
---

# Sherlock username search

Sherlock (`sherlock-project`) checks whether a username is claimed on hundreds of sites. Official docs: https://sherlockproject.xyz/usage and https://sherlockproject.xyz/installation.

## Install or run

Prefer an official method:

```bash
pipx install sherlock-project
sherlock --version
```

Alternatives from the docs/README:

- `pip install --user sherlock-project` or `uv` in place of `pipx`
- `docker run --rm -t sherlock/sherlock user123`
- Fedora: `dnf install sherlock-project`
- From a clone: `python3 -m sherlock_project user123` or `pipx install -e .`

Entry point (see `pyproject.toml`): `sherlock = sherlock_project.sherlock:main`.

Docker note: stdout works out of the box; to persist a results file, mount a volume and pass `-o` inside the container, e.g.:

```bash
docker run --rm -t -v "$PWD/results:/opt/sherlock/results" \
  sherlock/sherlock -o /opt/sherlock/results/user123.txt user123
```

## Basic searches

```bash
sherlock user123
sherlock user1 user2 user3
```

By default Sherlock prints found (claimed) accounts. NSFW sites are skipped unless `--nsfw` is set.

## Useful flags (current CLI)

| Flag | Purpose |
| --- | --- |
| `--site SITE` | Limit to one site; repeat the flag for multiple sites (case-insensitive match) |
| `-o` / `--output FILE` | Single-username result file path (cannot combine with `-fo`) |
| `-fo` / `--folderoutput DIR` | Per-username files under a folder (multi-user) |
| `--txt` | Write a `.txt` list of claimed profile URLs (default name `{username}.txt`) |
| `--csv` | Write `{username}.csv` |
| `--xlsx` | Write an Excel workbook |
| `--print-all` | Also print sites where the username was not found |
| `--print-found` | Print found sites (default on) |
| `-p` / `--proxy URL` | e.g. `socks5://127.0.0.1:1080` |
| `--timeout SECONDS` | Request timeout (default 60) |
| `--nsfw` | Include sites marked `isNSFW` in the manifest |
| `--local` / `-l` | Use packaged `sherlock_project/resources/data.json` instead of the live manifest |
| `-j` / `--json PATH_OR_URL_OR_PR` | Custom manifest file/URL, or a GitHub PR number for that PR's `data.json` |
| `--ignore-exclusions` | Do not apply the upstream false-positive exclusion list |
| `--browse` / `-b` | Open claimed profile URLs in the default browser |
| `--no-color` | Disable ANSI colors |
| `-v` / `--verbose` | Extra debug metrics |
| `--dump-response` | Dump HTTP response bodies (debugging; prefer with `--site`) |

`--output` and `--folderoutput` cannot be used together. `--output` requires exactly one username.

## Username variants with `{?}`

If a username contains `{?}`, Sherlock expands it to three queries by substituting `_`, `-`, and `.`:

```bash
sherlock "john{?}doe"
# checks john_doe, john-doe, john.doe
```

## Site list source

Without `--local` or `--json`, Sherlock loads the live target list from `https://data.sherlockproject.xyz` (see `MANIFEST_URL` in `sherlock_project/sites.py`) so installs stay current. Use `--local` when working offline or testing the in-repo manifest.

## Output status meanings

Results use `QueryStatus` in `sherlock_project/result.py`:

- `Claimed` — username appears taken
- `Available` — not detected
- `Unknown` — request/error while checking
- `Illegal` — failed site `regexCheck`
- `WAF` — blocked by a WAF (e.g. Cloudflare)

## Workflow for agents

1. Confirm `sherlock` is on `PATH` (`sherlock --version`); install via `pipx` or Docker if missing.
2. Prefer scoped runs while iterating: `sherlock --site GitHub --site Reddit someuser`.
3. For deliverable reports, add `--csv` and/or `--txt` (and `-fo results` for multiple users).
4. Respect ethics and law: only investigate usernames the user is authorized to check; do not scrape or harass.
5. For full site coverage and flags, point humans at https://sherlockproject.xyz/sites and `sherlock --help`.
