# AGENTS.md

The `dev` branch is the authoritative source of current development instructions, documentation, architecture, backlog and project status. This release-branch file is only an entrypoint.

- Before starting or resuming any task, fetch the remote refs and read `AGENTS.md` from the latest `origin/dev` (for example, `git show origin/dev:AGENTS.md`) and its referenced documents at the same development baseline.
- If the current remote instructions cannot be accessed or verified, report the blocker; do not rely on stale release-branch instructions.
- Follow the current development workflow, including task branches, verified merges and safe branch cleanup. Never delete or rewrite permanent branches, including `main`, `master`, `dev`, `staging` and `release/*`.
- Never promote development changes, trigger deployments or publish releases without explicit owner approval.
- During an authorized release merge, retain this short entrypoint in the release branch; resolve any conflict in this file deliberately. Keep full instructions only in `dev` and do not overwrite them with this entrypoint.
- Preserve all applicable security, testing, publication and release gates from the current development instructions. Do not copy development-only documentation into the release branch outside an authorized release.
