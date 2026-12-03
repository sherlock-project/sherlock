# Sherlock agent plugin

Skills that teach coding agents how to run the `sherlock` CLI, add site
targets to `sherlock_project/resources/data.json`, and debug false
positives or negatives. Docs: https://sherlockproject.xyz/

## Install

Any agent that reads the marketplace at `.agents/plugins/marketplace.json`
can install the local `sherlock` plugin (path `./plugins/sherlock`).

Claude Code:

```sh
claude plugin marketplace add sherlock-project/sherlock
claude plugin install sherlock@sherlock
```

Codex: add `sherlock-project/sherlock` as a marketplace and enable
`sherlock@sherlock`.
