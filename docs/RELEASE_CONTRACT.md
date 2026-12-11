# Release Contract

This contract applies to every authorized product release or deployment. Read the current development baseline, owning product/operations documents and actual workflow before changing anything. It standardizes behavior, not platform tooling, and does not authorize release, deployment, provider changes, new credentials or infrastructure.

## Scope and preflight

- Freeze the exact source revision, release version, target platform/channel matrix, required artifacts, quality gates and platform-specific version/build numbers before execution. Preserve existing approval, test, signing, privacy and native acceptance gates.
- Distinguish supported, enabled and disabled targets. Disabled/unconnected targets are explicitly excluded from the current release, never silently reported as delivered, and kept ready for authorized activation. An enabled target with missing required inputs fails preflight; never silently disable it to pass a gate.
- Validate version monotonicity and uniqueness according to each destination, including store build numbers; validate release notes/locales, configuration, signing readiness and dependency/quality requirements. Do not expose secrets or private infrastructure.
- Documentation-only work does not authorize staging, release dispatch, version bumps, tags or deployment. Keep release changes separate from implementation; require explicit owner approval for release-branch promotion.

## Build, validate, gate, deliver, verify

1. Preflight.
2. Build all enabled targets, in parallel where independent, from the frozen source.
3. Validate all required artifacts and checks. Persist immutable artifacts with checksums and provenance; private temporary artifact storage is allowed before the gate, but delivery to destination stores or public channels is not.
4. Open a single aggregate Build/Quality Gate only when every required enabled target has succeeded. Failed, cancelled, missing or unexpected skipped jobs must not open it.
5. Deliver validated artifacts and user-facing release notes to enabled destinations using their supported APIs and platform-specific sequencing. Separate build from delivery jobs; use least privilege and avoid duplicate delivery. Upload independently after the gate where safe.
6. Verify acceptance of both artifacts and required metadata per destination. Delivery success is not store moderation, production publication or rollout approval. Do not initiate or monitor rollout beyond the authorized scope; read release visibility when preparing the next release where supported.

Keep successful builds immutable and reusable for failed delivery retries. Retry only the failed stage/job when transient failure occurs; verify checksums, exact revision and destination state before retrying. Reconcile ambiguous responses and already accepted uploads before repeating side effects. If artifacts are missing or invalid, rebuild and revalidate affected artifacts and the gate; never substitute different bytes under an accepted build identifier. When a store requires a new version/build after an accepted upload, allocate it per platform and validate it; never circumvent store uniqueness or force a duplicate. Partial delivery is a partial failure, not overall success. Do not roll back an accepted target or resubmit successful targets merely because another target failed.

## User-facing release notes

The releasing agent prepares release notes before starting the release. Generate them from the actual source delta, commit/PR history, relevant issues and previous delivered notes; verify against the resulting product behavior. Include only real user-visible features, fixes, UX, accessibility, stability or performance changes. Exclude reverted/unreleased features, implementation details, dependency inventories, internal IDs, infrastructure, sensitive diagnostics, exploitable security details and marketing filler. Use plain text, clear language and configured destination locales; maximum 500 Unicode characters per locale (or a stricter destination limit). Prefer concise prioritization over padding. No fabricated improvements. If no user-visible change exists, use a truthful brief note where mandatory, otherwise omit where allowed.

Use the latest confirmed user-visible release for each destination/channel as the baseline, not simply the latest tag or upload. On failed, rejected, superseded or unconfirmed prior delivery/publication, carry forward still-applicable changes until visibility is confirmed; if unknown, conservatively retain them without inventing publication state. Reuse identical notes for retries of the same version. For an emergency replacement/hotfix within 72 hours, combine still-relevant significant changes from the preceding release even if it was published, avoiding repetition and removed behavior; this is an internal policy, not a platform rule. Summarize/deduplicate within the character limit; preserve full factual source history in Git, not a manual notes queue. Use per-target notes if baselines or functionality differ.

The agent attaches the finalized localized notes to the release input. CI validates length, locale coverage and required metadata before delivery, and uploads/verifies the notes using the destination-specific sequence. Store notes and binary acceptance may be separate operations. Never claim notes were accepted merely because a binary upload succeeded.

## Minimal release state

Use a machine-generated release manifest in approved durable restricted release storage, independent of expiring CI logs/artifacts. Persist incrementally and reconcile on retry: exact source revision, version and platform build identifiers, enabled targets/channels, artifact digest and verification status, finalized notes by locale/target, baseline and visibility status when known, per-target artifact/metadata delivery states and minimal receipt/status needed for safe retry. Record unknown explicitly. Do not store credentials, raw provider responses, private identifiers beyond indispensable release correlation, topology or sensitive diagnostics. Use bounded retention appropriate to retry and release provenance. Do not invent storage or broaden permissions; report missing storage or verification as a blocker.

Git, PRs and existing owning documents are the history of development. Do not create or maintain a parallel manual CHANGELOG.md, pending-changes queue or release journal. Existing historical changelogs or mandatory packaging metadata must not be deleted; preserve required format-specific metadata and update it from the verified release notes when required. This contract supersedes legacy instructions to manually journal every change, not existing product-specific validation or packaging requirements.

## Adoption

For existing repositories, audit current workflows and destination contracts before implementation. Apply only relevant targets and preserve existing security, acceptance and deployment boundaries. Non-product repositories use applicable validation/delivery rules; user-facing notes and platform-specific gates are not applicable if there is no user-facing release. Record current implementation gaps in the existing owning operations/backlog document, not a new running journal. Do not claim compliance until the actual pipeline and relevant failure/retry cases have been verified.
