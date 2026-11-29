# Verification and release

CFVigil separates four independent gates:

1. **Source:** stable JavaScript, Python and Rust tests, including provider, security, localization and distribution contracts.
2. **Packages:** Linux DEB/AppImage and Windows NSIS built from one reviewed revision, with verified metadata and per-file SHA-256.
3. **Native:** real Windows and Linux install, tray, Settings, keyring, upgrades and uninstall checks.
4. **Publication:** approved version tag on the exact reviewed `main` commit, protected signing environment and verified public downloads.

Do not treat a successful package build as proof of native integration or a public artifact as verified before checksum readback. Commit-specific CI results belong in GitHub Actions, not in documentation.

See [product](PRODUCT.md), [desktop smoke](NATIVE_MACHINE_GATE.md), [QA matrix](qa/MODE_B_MATRIX.md) and [distribution](DISTRIBUTION.md).

## Compatible native dependency maintenance

Plan before lock changes: update only affected compatible transitive patches
selected by existing Cargo requirements. Preserve manifests, enabled features,
application code, IPC/auth/storage contracts, CI and release identities. Review
all lock deltas and advisory paths; no exclusions or forced major migrations.
Keep upstream maintenance/unsoundness warnings visible when no compatible fix
is available.

After the final lock edit, run formatting and a locked graph audit, then the
existing complete source Preflight gate once. Native installation, packaging
and publication retain their separate acceptance. Start CI only after code
is ready, record its exact source and stop without polling until a supported
completion event or owner instruction. Roll back the scoped lock commit with
an ordinary revert and re-audit. Installed clients require rebuilt binaries
to receive these dependency changes; this work does not publish them.
