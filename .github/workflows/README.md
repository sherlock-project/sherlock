# Workflows

`actions.lock` records the commit of every action these workflows use
([workflow dependency lockfiles](https://docs.github.com/en/actions/concepts/security/workflow-dependency-lockfiles)).
After adding a workflow or changing a `uses:` line, update it with the
[gh-actions-lock](https://docs.github.com/en/actions/how-tos/secure-your-work/lock-workflow-dependencies)
extension (`gh extension install github/gh-actions-lock`, then `gh actions-lock`
at the repository root) and commit it with the workflow change.
