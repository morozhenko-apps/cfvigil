# CFVigil engineering contract

## Release contract

- Follow [the Release Contract](docs/RELEASE_CONTRACT.md) for all authorized releases and release pipeline changes. It supersedes legacy manual changelog/journal requirements; preserve mandatory packaging metadata and existing product-specific gates.

## Branch lifecycle and current development baseline

- Keep the full canonical `AGENTS.md` in `dev` only. In `main` (or `master` where applicable), retain the short release-branch entrypoint that directs agents to the latest `origin/dev:AGENTS.md`. During every authorized release merge, resolve changes or conflicts in `AGENTS.md` deliberately and verify that the release branch still contains only its entrypoint; never overwrite the canonical development guide with the entrypoint when synchronizing branches. This is a documentation rule, not authorization to promote changes or dispatch CI/deployment.

- Before starting each task or resuming interrupted work, fetch the remote refs and read the current agent instructions, relevant contracts, source and backlog from `origin/dev`. Treat it as the authoritative development baseline; do not rely on stale local refs or the release branch. If the remote baseline cannot be verified, report the limitation and do not assume it is current.
- For new implementation, testing, refactoring or documentation work, create a dedicated task branch from the verified latest `origin/dev`. Reuse an existing task branch only for its own unfinished work; reconcile concurrent changes without overwriting them. This workflow takes precedence over older direct-to-dev guidance. Merge into `dev` only within the authorized scope; promote `dev` to the release branch only with explicit owner approval.
- Never delete, force-push or rewrite `main`, `master`, `dev`, `staging`, `release/*`, the default branch or other permanent/protected branches. Never use blanket branch deletion or change repository protection settings as routine cleanup.
- After an authorized successful merge, fetch the actual remote state and verify that the task's complete intended changes are integrated, including squash/rebase merges. Confirm that the temporary branch belongs to the task, has no additional unmerged commits or local changes, is not used by another worktree/agent or dependent branch, and has no open PR. Only then delete its remote and local refs where available (without force); an already-deleted ref is acceptable. If safe deletion cannot be verified or completed, retain the branch and report why. Do not delete unrelated branches.
- Branch cleanup is part of task completion after integration, not permission to merge, push, publish or delete unmerged work. Preserve existing approval, testing, CI, security and release gates. Report remaining cleanup blockers concisely; do not create a cleanup journal.

## Read first

- [Product](docs/PRODUCT.md)
- [Documentation index](docs/README.md)
- [Delivery](docs/DELIVERY.md)
- [Distribution](docs/DISTRIBUTION.md)
- [Roadmap](docs/ROADMAP_TO_1_0.md)
- [QA matrix](docs/qa/MODE_B_MATRIX.md)


This file defines the current rules for coding agents. Do not append dated task diaries, personal environment details, CI run histories or private deployment instructions here.

## Product boundary

CFVigil is a read-only desktop companion for monitoring Cloudflare Workers and Pages. The compact tray card shows counts and opens an upward-expanding, searchable resource list. Status must come from the latest relevant attempt: running overrides an older failure; only verified success is green; missing or stale evidence is unknown. Worker execution-error and zone-level WAF spikes are separate, evidence-based incidents. Zone security activity must not be attributed to an unrelated Worker. No Cloudflare mutations or synthetic uptime claims.

Keep application credentials in the OS credential store and ordinary settings/history in local per-user storage. Never expose tokens in the UI, logs, tests or diagnostics. Do not assume uninstalling a binary removes OS keyring entries.

## Source workflow

- Work on `dev`; inspect the latest head before writing. Do not force-push, rewrite other changes, update `main` or create release tags without the owner's explicit authorization.
- Read the relevant product and technical contract before changing behavior. Document the intent and rollback boundary before an architectural change.
- Keep code and documentation in **separate commits**. Prefer small, maintainable fixes rather than workarounds.
- Run focused diagnostics when necessary. Run the stable suite once, at the final validation gate.
- CI runs by an **explicit marker** only after the code changes are finished. If CI or an external build is started, **do not poll it**. Report the run URL and exact pending validation, then stop; continue after a completion event or the owner's next instruction.
- Documentation-only edits must not trigger build markers or gratuitous CI. Existing code-level required checks remain authoritative.
- Do not edit or consume the owner's other products, machines, runners, secrets or cloud settings as part of CFVigil work.

## Packaging and release

Linux DEB, AppImage and Windows NSIS use one canonical version and identity. The DEB also serves the signed flat APT index; do not publish duplicates of versioned installers. A release requires an owner-approved tag at the reviewed `main` HEAD, protected signing credentials, complete platform checks and publicly verified checksums before temporary archives can be deleted. Release pipeline code is the executable source of truth.

The one-off publication recovery is retired after accepted publication. Keep its
source/evidence in Git history; do not promote or recreate the temporary branch,
workflow or signing-environment exception as a standing release path. Future
recovery needs a reviewed plan preserving original artifact provenance, signatures,
public readback, cleanup receipts and immutable published identities.

Never infer release acceptance from source tests alone. Real machine acceptance, security of user data and the release approval are separate gates. Never publish packages, create tags, change production storage or weaken signing gates without explicit owner approval.

## Documentation boundaries

- `README.md` is **user-facing**: why the app exists, what it does, how to report problems and its license. No build status, draft translations, platform promises, CI, storage topology or deployment credentials.
- `docs/PRODUCT.md` describes behavior and invariants; `docs/DISTRIBUTION.md` explains generic release guarantees; `docs/qa/MODE_B_MATRIX.md` defines acceptance requirements. Other docs cover focused development topics.
- Keep docs short and current. Never paste terminal output, full failure investigations, commit/run ledgers, private directory paths, hostnames, cloud account IDs, private bucket names, signing fingerprints or GitHub environment secret inventories. These belong in private operational records, if needed.
- Public source and Git history remain visible. Removing private operational details from Markdown does **not** erase earlier commits or conceal implementation visible in code and workflows.
- Existing bug and improvement Issue Forms accept feedback; unsolicited outside PRs are not accepted. Forks remain permitted under Apache 2.0.

## Completion

Summarize actual changes, verified checks and remaining limitations. Never claim an unrun test passed or promise to resume an external operation without a supported scheduler.

## Repository hygiene and publication rules

- AGENTS.md is the sole repository-wide agent instruction file. Do not create AGENT.md, another agent guide or duplicate handbook. Keep only enduring instructions and links here; no task progress, historical checkpoints, release receipts, test counts, commit lists, CI run IDs, consumed approvals or infrastructure inventories. Technical contracts, durable decisions, current open risks and minimal acceptance evidence belong in their canonical topic owners.

- Never generate full repository dumps, rolling snapshots or copies of ignored/local state for routine handoffs. Preserve necessary product fixtures, provenance and release evidence without copying raw agent work logs or creating a report per run.

- Keep provider metadata to necessary logical roles, required configuration variable names and concise acceptance outcomes. Do not duplicate account/project/resource/deployment identifiers, audience values, service identities, private topology, personal paths or credential custody details in docs, comments, examples, commits, ordinary logs, attachments or replies. Preserve required executable configuration without duplication. Use existing approved restricted custody for indispensable sensitive evidence; never request secret values or private identifiers in chat, create unapproved credentials or broaden permissions to bypass missing access.

- For operational telemetry and diagnostics, collect only the minimum necessary bounded, redacted event categories, status and aggregate evidence. Do not emit raw sensitive payloads, private identifiers, credentials or arbitrary provider/exception bodies in ordinary logs. Preserve authorized product data, necessary test evidence and required security audit controls; report actual redaction gaps rather than hiding failures.

These rules bind agents, contributors and automated processes. Preserve existing
engineering, Mode A/Mode B, architecture, testing and release requirements.

- One subject has one canonical document. Update its current contract and status
  in place. Do not add session journals, intermediate reports, CI/run histories,
  command transcripts or duplicate handoffs. Create a document only for a distinct
  durable contract, decision or necessary instruction. Consolidate/remove obsolete
  material after preserving decisions, open risks, necessary reproduction evidence
  and live links/anchors; do not move unnecessary content into archive folders.
- Issues are a product backlog: one concrete defect or missing capability, impact,
  safe reproduction, expected/actual behavior, acceptance and current status.
  Closed Issues retain the problem, concise result and material verification limits.
  PRs describe the resulting change and relevant validation. Update only when the
  result changes; close completed/obsolete operational work without hiding defects.
- Never publish agent prompts/transcripts, owner operational requests, unnecessary
  internal architecture discussions, raw terminal/diagnostic logs, repeated CI
  histories, exhaustive commit/build lists or private maintenance/release procedures
  in Issues, PRs, comments or other public material.
- Review code/comments/config, documentation, Wiki, Issues, PRs, Discussions,
  commit messages, release notes, CI logs/artifacts, screenshots and attachments.
  Exclude personal machine/user names and paths, private addresses/device IDs,
  private or unrelated projects, runner/server/storage topology, cloud resource
  and account identifiers, credential names/custody details without a necessary
  public integration purpose, secret values, PII, sensitive diagnostics and
  instructions for exploiting unfixed vulnerabilities. Do not remove required
  runtime configuration as a documentation cleanup.
- Preserve public product URLs, supported platforms, necessary setup/development
  instructions, authorship, licensing, useful contributions and upstream attribution.
  Store necessary sensitive audit/operational evidence only in an approved private
  security record or restricted storage. Never store secret values in Git, even
  private Git. Keep only the smallest useful reproducibility evidence.
- Before every commit or external update, inspect actual text, staged diff and
  attachments for exposure, duplication, stale/unverified claims and unnecessary
  infrastructure references. Stop spreading an actual exposure and notify the
  owner without quoting secret values; identify required revocation/rotation.
- Cleanup authority covers only verified owner-authored unnecessary material.
  Preserve third-party reports, useful discussion and contributions; obtain separate
  permission before deleting/rewriting them. Preserve necessary conclusions in
  their canonical owner before removing comments, and retain referenced Issue IDs.
- Check historical edits, Git history, old CI logs/artifacts and release notes
  separately. Editing or closing current records does not erase old revisions,
  clones, caches or notifications. Record inaccessible/remaining surfaces. Never
  force-push, rewrite shared history or delete releases/tags without separate
  authorization. Verify authorship and exact scope before any authorized deletion.
- Hygiene never weakens implementation, tests/coverage, reproducibility, risk
  analysis, known limitations, artifact integrity or release gates. Source checks,
  compilation, tests, advisory results and actual runtime acceptance are separate
  evidence; never report an unexecuted gate as passed.
- Audit every applicable dependency stack, including runtime, development, tests,
  build, packaging, deployment, CI and retained legacy tools. Use current advisories;
  distinguish version matches from reachable product impact. Record dependency
  paths, severity, fixed versions, upgrade risks and regression requirements in the
  private security record. Apply scoped compatible fixes, update affected lockfiles
  and re-audit; do not use blind upgrades, unjustified overrides or hidden findings.
- Review architecture-relevant source risks and CI least privilege, Action pinning,
  untrusted execution, secrets and artifact integrity. Do not add periodic workflows,
  external services or automatic checks without authorization; never disable required
  protections for a green result. Prefer controlled local review at least monthly,
  before release, after material dependency/CI/architecture/security changes and on
  relevant advisories. Review cadence does not authorize scheduled automation.
- Keep dated scope, checked revisions, tools/versions, confirmed findings, fixes,
  residuals, verification limits and next actions in the existing approved private
  security record. Do not publish detailed audit findings or add a report per run.
  Completion requires the applicable stable gates and explicit current/historical
  coverage; disclose missing evidence and known flaky checks separately.
