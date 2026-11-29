# Verification and release

CFVigil separates four independent gates:

1. **Source:** stable JavaScript, Python and Rust tests, including provider, security, localization and distribution contracts.
2. **Packages:** Linux DEB/AppImage and Windows NSIS built from one reviewed revision, with verified metadata and per-file SHA-256.
3. **Native:** real Windows and Linux install, tray, Settings, keyring, upgrades and uninstall checks.
4. **Publication:** approved version tag on the exact reviewed `main` commit, protected signing environment and verified public downloads.

Do not treat a successful package build as proof of native integration or a public artifact as verified before checksum readback. Commit-specific CI results belong in GitHub Actions, not in documentation.

See [product](PRODUCT.md), [desktop smoke](NATIVE_MACHINE_GATE.md), [QA matrix](qa/MODE_B_MATRIX.md) and [distribution](DISTRIBUTION.md).

## Compatible native dependency maintenance

Compatible Cargo lock maintenance preserves manifests, application code, enabled
features, IPC/auth/storage contracts, CI and release identities. Cargo may unify
broad supported transitive ranges onto already locked parser/Windows packages;
review these graph changes and require the complete exact-source Preflight.
No forced major or ignored advisory is permitted. Revert the scoped lock commit
and re-audit for rollback.

The selected patch graph has zero RustSec vulnerability records. Upstream
maintenance, glib unsoundness and yanked-package warnings remain unresolved;
a successful audit exit does not establish complete security acceptance.
The additional local formatting diagnostic fails on inherited source formatting;
this lock-only change does not repair or conceal it. The existing Preflight
remains the source gate; native compilation/tests are not locally established.
Start CI only after final changes, record its exact source privately and stop
without polling until a completion event or owner instruction. Packaging, native
installation and publication remain independent. Installed clients need rebuilt
binaries to receive these dependency changes; no publication is authorized.

Final graph review found compatible non-yanked replacements: async-executor
1.14.1. Plan: select those patches through existing parent requirements,
review the resulting lock delta and repeat only the affected audit before
the still-unexecuted final source Preflight. No application contract changes.
