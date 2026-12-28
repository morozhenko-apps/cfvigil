# CFVigil distribution guarantees

This is a technical contract for safe distribution, not a log of individual builds or a guide to private account configuration.

## Artifacts

The release version is consistent across the Rust package, its lockfile and the Tauri bundle. Versioned Linux DEB and AppImage installers and the Windows installer are kept as immutable public artifacts; each has a matching SHA-256 checksum. The same Linux DEB is used for direct download and for the signed APT repository. No duplicate installer is stored in an APT pool.

Release files are grouped by **platform only**. Linux's flat APT index and signed metadata live next to its DEB. A small `latest.json` document points download clients to the approved immutable files instead of maintaining second copies with `latest` filenames. The optional addition of another desktop platform follows the same principle.

## Native AppStream metadata

Ship one upstream `com.morozhenko.cfvigil.metainfo.xml` for native software-center discovery with the next DEB/AppImage candidate. Preserve the existing application identity, `CFVigil.desktop`, executable and truthful tray-led read-only functionality. A release version bump must update the corresponding AppStream release entry. Keep the latest AppStream entry, Cargo lock, bundle version and release notes aligned; fixtures that read current metadata must use the current candidate version, not a historic version. Validate the component offline, compare actual bundle bytes without executing the AppImage, and propagate the exact metadata and mode to the derived TAR.GZ/RPM and eligible downstream recipes. Existing published bytes and legacy archive verification remain unchanged; no Flathub manifest, store submission, new supported platform, or Snap runtime acceptance is implied.

Reference the approved English deployment-history and incident-filter captures
through their direct, immutable original-capture PNG URLs in the upstream
AppStream component. The deployment history is the default screenshot. Keep the
capture versions and dimensions truthful, review any replacements against
actual UI changes, and preserve the screenshot block through the generic
export. This enriches future reviewed native packages and does not change or
republish an existing release or establish confined runtime acceptance.

A separate opt-in generic desktop metadata export is available via
`python3 scripts/export_desktop_metadata.py --output <new-staging-directory>`.
It derives the reverse-DNS desktop filename, icon names and AppStream launchable
from the same current source component ID, bundled icon PNGs and release
metadata. The export validates the source identity, current release entry and
actual icon dimensions and preserves the existing source metadata except for
the launchable reference. Use it as mutually exclusive downstream packaging
input only, not as an additional installed launcher alongside the native
packages. The output contains metadata only, not binaries, installer or store
submission files. The existing native packaging and app launch, tray and
autostart behavior remain unchanged. No channel availability or approval is
implied.

## Additional Linux format candidates

The existing marker-gated development package job builds DEB and AppImage
once and derives an x86_64 TAR.GZ and RPM from the same checksum-verified DEB.
The archive includes the original binary, launcher, icon and Tauri-bundled
private GStreamer asset plugin, Apache LICENSE and NOTICE, and a rootless
launcher that exposes the private plugin directory. The RPM uses the canonical `cf-vigil`
package identity, keeps exact application bytes and automatic versioned ELF
requirements, and installs the license and notice without package scriptlets.
Use the shared offline package conformance reader and fixtures. Verify the
exact payload, including README and notice bytes, and add all four descriptors to the
unpublished candidate inventory; upload only those files and checksums for
one day. Unexpected content, missing dependencies or changed bytes fail closed.

This is not a new official delivery target. The current public manifest and
protected publication pipeline remain unchanged. The hosted development
candidate job checks native install, loader/symbol dependencies, same-version
reinstall and removal in pinned Fedora 45 and openSUSE Tumbleweed containers.
Only the verified unsigned local candidate is exempt from a local signature
check; repository signature checks remain enabled. A failed distro transaction
blocks acceptance but retains already verified candidate files for one day.
Graphical launch and a real previous-version upgrade remain separate gates. Revert the candidate-only implementation and
its contract independently; existing DEB/AppImage and APT delivery are retained.

The native RPM transaction runs on GitHub-hosted dev candidates and the exact-version tag-push release workflow after main-head admission; arbitrary branches, mismatched tags and non-release tag workflows remain refused. RPM and signed COPR native acceptance use the canonical fixed, Fedora-release-signed 45-1.4 x86_64 OCI archive helper, verify its exact release checksum and image config, and run only that verified local image without registry fallback. Keep the existing Fedora major, signatures, RPM checks and separate Tumbleweed gate. Review and synchronize approved new signed image bytes through [Security's distribution plan](https://github.com/morozhenko-apps/security/blob/dev/plans/DISTRIBUTION.md); archive admission is not proof of package installation.

The same admitted archive and checksum feed local COPR and OBS source-RPM recipes and the AUR package recipe. Validate the real source RPM and exact source inventory, the AUR package staging, and the isolated native Arch install, reinstall, ownership and removal. The common recipe readers retain historical archive compatibility and propagate the current upstream AppStream bytes exactly. Recipe verification is offline/prepublication; no provider credentials, submission or release pointer changes are introduced. Revert the candidate recipe gates independently of the established DEB/AppImage and APT delivery.

## Signed Linux repository

APT consumes a flat `./` repository with `Packages`, `Packages.gz`, a signed `InRelease` and a public keyring. The indexes must reference exactly the validated DEB. Their SHA-256 entries, gzip contents, package identity, architecture and binary checksums must be consistent. Missing metadata, mismatched signatures or package identity failures stop publication; signature enforcement is never bypassed.

The signing workflow imports only an appropriate signing subkey, not a full private primary key. Private key provisioning, account credentials and emergency rotation procedures belong in the owner's private operational records, **not in this public repository**.

## Confined Snap credential pilot

A separate Linux-only `snap-portal` build feature uses libsecret (minimum
system version 0.20.5) with the per-application Secret portal. Build it only
for a strictly confined Snap; the standard DEB, AppImage and Windows
credential integrations and identities stay unchanged. The Snap launcher
must select the encrypted file backend, keep its data in the Snap's
revision-independent private data directory, and reject libsecret test
overrides. The Snap needs the desktop portal interface, not unrestricted
password-manager access. Missing or unavailable portal storage remains an
explicit credential error; no plaintext or host keyring fallback and no
automatic migration of native credentials. A user connects afresh inside
the Snap. Confirm writes and removal by readback and preserve the existing
fail-closed account switch. This feature is not an enabled delivery target:
source checks are separate from an actual confined build, portal isolation,
upgrade, removal, and store acceptance. An isolated Ubuntu 24.04 candidate
workflow builds the locked desktop source with `snap-portal`, stages only the
verified x86_64 executable and approved app assets, and packs a strictly
confined core24 development Snap. The candidate version comes from the same
checked Cargo/Tauri metadata. The packer verifies the final metadata,
permitted interfaces and exact staged bytes before producing a one-day
unsigned package/checksum artifact. The workflow accepts only deliberate
updates to `ci/run-snap-candidate.txt` on `dev` or manual dispatch for `dev`
when the dispatch trigger is available. The job rejects every other ref;
choose one trigger per candidate instead of starting duplicate builds. The
GNOME extension creates one configure
hook for desktop font integration; accept only its desktop plug and specific
font command chain, and reject other hooks and all slots. No store credentials, upload or release
manifest are involved. The launcher scopes HOME and XDG configuration to
the revision user directory so the existing opt-in login registration creates
the `CFVigil.desktop` file consumed by snapd; snapd starts the confined
command wrapper, never the unconfined binary. Credential data stays in the
revision-independent private directory. The disposable Ubuntu 24.04 GNOME
Wayland pilot verified strict AppArmor confinement, native-home isolation,
installed launcher, tray card and settings, protected credential store and
readback after sign-in, actual confined autostart, same-version local revision
replacement, explicit disconnect and purge. A desktop without an available
login keyring failed closed. The unsigned 1.1.0 to 1.1.1 developer-candidate
upgrade (1.1.1 source revision `6748d219`) also passed in a disposable Ubuntu
24.04.5 GNOME Wayland guest with enforced AppArmor: installed launcher and tray,
protected credential persistence and readback, autostart of the upgraded
revision after normal login, explicit disconnect, autostart opt-out and purge
preserving the native settings and credential-store sentinel. With networking
disabled, unavailable provider data stayed unknown. The same 1.1.1 candidate passed an additional isolated GNOME Wayland and
X11 check: a missing login keyring refused connection without writing a
credential or retaining a configured account; explicit cancellation of the
locked-keyring prompt reported unavailable credentials. With the login
keyring available, a synthetic credential was created, replaced and read
back after process restart. The revision-independent encrypted file remained
owner-only and contained neither plaintext fixture value; an independent
native credential sentinel remained unchanged during replacement. The X11
session confirmed tray activation, unknown offline counts, Settings and
explicit disconnect; purge removed the app-owned data. This qualifies only
the tested unsigned packages, not subsequent source revisions, signed Store
installation or live provider monitoring.

## Confined Flatpak client capability

The optional Linux-only `flatpak-portal` build feature targets the existing
reverse-DNS application identity. It is mutually exclusive with `snap-portal`
and absent from the normal native builds. Verify the application identity from
the sandbox-provided `/.flatpak-info` and its private XDG data, configuration
and cache paths before starting the confined client. Select libsecret's
per-application encrypted file backend before initializing the app and reject
host-service selection and test overrides. Reuse verified credential writes
and erasure; keep the Flatpak, Snap and native storage identities distinct.
Missing, locked or refused credentials fail closed; no automatic migration or
fallback to the native vault. The standard desktop and Snap paths retain their
existing credential and login-start behavior.

The Flatpak package requests login startup through the XDG Background portal
only when the user explicitly selects a change in Settings. The portal does
not expose a current registration getter. Leave unchanged is the default,
not an assumed off state. The request uses the installed desktop entry,
requires a matched, typed response from the exact portal request, and only
confirms the requested immediate outcome. Denial, cancellation, timeout or
malformed replies do not imply success. The last accepted request is not a
persistent or current-state guarantee; external permission changes remain
unknown. Native and Snap retain the existing registration readback and
checkbox. Account changes remain serialized independently of a Flatpak
permission prompt; monitoring should not wait on that prompt.

The Flatpak build uses the existing StatusNotifier library's confined mode
without acquiring a generated well-known bus name. Its registered unique bus
connection identifies the tray; the watcher must actually accept the item and
its menu/activation callbacks. No broad session bus or cross-application name
ownership is required. Native and Snap retain their existing registration.
An absent or incompatible watcher remains a runtime acceptance blocker, not
proof of successful startup.

Verify both confined build features independently and the ordinary native
build, including exact package identity, credential errors and replacement,
explicit startup actions, unchanged drafts, request correlation and response
classification. Actual installed Flatpak acceptance requires a disposable
desktop: no native data or credential access, an available Secret portal and
explicit refusal/unavailable cases, persisted encrypted credential operations
across restart, real Wayland/X11 interaction, granted/denied/absent Background
portal behavior, actual login startup and opt-out, package refresh/removal.
Source gates do not establish this runtime acceptance. No Flathub manifest,
submission, publication or new supported delivery channel is part of this
client feature. Revert the isolated capability independently of native
and Snap distribution.

### Local installed acceptance (2026-12-27)

Source `57cc62e39787478e3e90ab5110c309c03dbf71c4` passed a locked,
offline release build in GNOME SDK 51 (x86_64, Rust 1.100.1), with
GTK Layer Shell 0.8.2 built from its upstream source. The installed binary
SHA-256 was
`8f25d2159593780bc42331dacb1d446fb9bf111efedc9201a603fa6d13b4bed9`.
A disposable Ubuntu 24.04.5 GNOME Wayland session accepted the confined
unique-name tray registration, activation and Settings menu. Runtime
library resolution, package identity and private XDG paths passed;
the native configuration and Secret Service were inaccessible from the
sandbox, and independent synthetic native sentinels remained unchanged.

The actual Secret portal stored and replaced synthetic credentials in an
owner-only encrypted file, with masked readback across restart and login.
Canceling the locked keyring prompt, and separately disabling the Secret
portal in the disposable desktop, produced unavailable status without
modifying the encrypted file. Restoring the portal and unlocking recovered
the stored credential. Explicit disconnect cleared the account. The
Background portal left startup untouched on an ordinary Apply, registered
the canonical desktop launch on explicit opt-in, launched one client and
tray on the next login, and removed registration on opt-out; a second
login confirmed no automatic launch. An explicit denied request reported
not approved, and an absent portal reported unverified; neither created
a startup entry. GNOME also terminated the tray-only client when the
foreground Settings window closed under denied background permission,
as required by desktop policy; do not bypass that policy.

Local OSTree replacement from
`e435e6ff123099eaa3c5d7fd5cc6cec5affc0560dfe94ecc24fe08b5fb5e14da`
to `5af59cf913bcae5f661ddb8b859cf5a12a62423b35ddb59b1d95ac764f4a9f24`
retained the same binary and private credential state. Uninstall with
data deletion removed the local app and private state; the fixture's
portal permission and synthetic portal-master item were explicitly
cleared and native sentinels were verified unchanged. This establishes
the local Wayland case only. X11 Flatpak, actual Cloudflare credentials or
provider calls, Store packaging and Flathub acceptance remain unverified.

## Protected Snap release preparation

The reviewed `release/snap.json` selects Snap for the authorized 1.1.1
release. Selection does not publish or deliver anything by itself. Before
creating the release tag on the exact reviewed main revision, require the
protected read-only Edge credential and inventory preflight to succeed.
When selected, the tag-only
protected release builds a distinct locked `snap-portal` variant with stable
grade and strict confinement, using the same staged assets and metadata
checks as the development pilot. The aggregate gate must verify the exact
package, checksum, release source and immutable artifact identity; an enabled
Snap build failure blocks the aggregate gate. Native R2 delivery remains
independent of store acceptance and never uploads the unsigned Snap. The
separate read-only store admission lane binds the temporary stable-grade
package and frozen manifest to the completed successful protected tag release,
exact public native pointer and immutable source. Native cleanup retains only
those exact Snap inputs when selected, for one-day expiry or separately
verified store acceptance. No store credential, submission or promotion is
part of this preparation. No official Snap direct download is advertised.
Before enabling direct delivery, an independently downloaded Store package and
assertion set must match the admitted package bytes and trusted signed revision;
verify installation with normal signature enforcement in an isolated runtime.
The approved schema-2 reader contract admits `snap` and `snap-assert` only as
an exact coupled CFVigil x64 pair. The assertion companion is not a default
installer or installation-count event. The separate publisher source verifies
signed revision, signed installation, all retained immutable file bytes, the
exact prior native pointer, and both pair files before conditionally appending
the pair as the final commit point. An already accepted exact pair is
read-only; partial, stale, conflicting or concurrent pointer changes fail closed.
Keep this source dormant until the readers have been deployed and the owner
separately approves the protected Store and R2 writer roles. Before enabling
Store delivery, a separately authorized edge writer must reconcile the
provider inventory against the exact admitted release package and reject
conflicting or ambiguous prior submissions. The source-only Edge admission
classifier binds the retained package SHA-256, SHA3-384, size, version,
strict core24/amd64 identity and authenticated Store revision inventory. Require
complete bounded revision and latest/edge observations, a stable snapshot
across readback, and exact matching signed package/assertions before reporting
Edge pair verification. Same-version conflicting bytes, multiple revisions,
newer versions, partial inventory, stale pointer or changed observations fail
closed. A missing matching revision after a possible or unverified submission
never authorizes another upload. A proven absence and no previous submission
is only a first-submission candidate for separate owner review. Existing
matching pending, rejected or not-on-Edge revisions are distinct read-only
outcomes; none triggers a retry or promotion. Keep the classifier independent
of the provider client. A separate main-only protected Edge workflow admits a
completed tag release, verifies a short-lived package- and Edge-scoped Store
credential, and reads all revision history and the current channel map before
and immediately before submission. Accept only a complete UTC expiry timestamp
from authenticated Store whoami (including the API's timezone-less UTC form)
that is still valid and no more than seven days ahead; malformed, unknown,
non-UTC or expired timestamps fail closed. Read the unfiltered history endpoint
with its documented default maximum of 500 revisions; a successful shorter
page is exhausted, and a full page, error or malformed/inconsistent history
blocks admission. Do not query a nonexistent second page or assume missing
history is empty. Preflight diagnostics expose only fixed categories, never
raw provider errors, identities or credential contents. A fresh explicitly attested first attempt
requires no previous writer run for the release; any ambiguous previous attempt
is read-only. Serialize the workflow without cancellation, disable transport
retries, and permit a single exact-package upload to latest/edge only. An
uncertain upload is reconciled, never retried. Verify the resulting signed
pair and signature-enforced installation independently using the read-only
admission workflow. Credentials, provider identities and raw responses are
not release artifacts. The writer does not activate the Snap release selector,
stable publication or direct R2 delivery.
An expired frozen release input remains a blocker; reconcile the provider
instead of regenerating accepted bytes. Edge pair verification alone is not
a signed native installation result and must not promote stable. The signed-pair R2 writer requires the exact trusted Store revision,
retained frozen inputs and reader activation; read-only admission is not a
writer authorization. Version metadata and draft release notes may advance
without enabling either writer. Do not announce a Snap download or store
availability in native maintenance release notes until those independent
acceptance gates pass. Review the current AppStream release date and
version-bound notes before actual release authorization. Revert isolated Snap
release preparation independently of existing native formats.

## Publication boundaries

The normal release workflow runs only for the exact approved version tag on the reviewed main branch, within a protected approval environment. Candidates do not publish anything.

The publisher validates source provenance and both platform bundles before uploading. After uploading immutable files, it verifies every public response against expected length and SHA-256. It updates mutable APT indexes, commits signed `InRelease`, and updates `latest.json` **last**. A failure at any step must not produce a successful release receipt.

Public verification requests must identify the CFVigil release verifier with a descriptive `User-Agent`. They use ordinary unauthenticated GET requests and stream the complete response; a successful HTTP status alone never replaces length and SHA-256 verification. Client identification must not impersonate a browser or require disabling download security controls.

Temporary CI artifacts may be deleted only after the complete public readback receipt is verified. GitHub Releases carry explanatory metadata, not duplicated installers. The website must reject malformed or unavailable release pointers rather than invent a download URL.

The next authorized forward release uses common public manifest schema 2 with
exact DEB, AppImage, verified DEB-derived TAR.GZ and RPM, and NSIS installer
descriptors, including size and SHA-256. The tag release derives both additional
formats using the existing candidate builders, seals their exact inventory and
verifies native RPM transactions before its aggregate gate. Legacy schema 1 and
prior schema 2 without these formats remain read-only; never rewrite accepted
same-version metadata. Signed APT and package paths remain unchanged.

## Shared release transport

Preserve the tag-only protected environment, dedicated APT subkey, conditional
R2 writes and existing download paths. Both required native package lanes must
succeed before a read-only gate verifies the exact candidate IDs, package
bytes, checksums and version-bound English notes. One immutable temporary
manifest binds the tag, source revision, selected platforms, run ID and file
digests. Delivery rechecks that manifest before any provider mutation. Temporary
package and manifest transport expires after one day.

Use `release/notes.json` with the exact version and one English user-facing
note (1–500 Unicode characters). Keep existing installer/download links and
unsigned-Windows disclosure as separate mandatory distribution metadata.
Reconcile an existing text-only GitHub Release without overwriting conflicting
metadata. Cleanup is the final stage, after R2 public byte readback and GitHub
Release metadata readback; use exact run-owned IDs rather than artifact names
alone. Require all five published packages and their checksum sidecars in the
receipt, including Linux TAR.GZ and RPM; the producer-to-cleanup contract is
verified offline before release. A successful artifact DELETE can precede
GitHub's eventual run-list update. Confirm each exact artifact ID independently
with authenticated GET: only HTTP 404 proves absence. A fresh, fully validated
run listing may retain only the exact already-confirmed stale entries; any
remaining unconfirmed selected ID or identity mismatch fails cleanup. A 404
DELETE on retry is idempotent only after the same exact GET confirmation.
Never repeat a DELETE after its response, wait for an arbitrary listing delay,
or treat an inconclusive direct read as success. Keep signing keys, credentials
and diagnostic files out of transport.
Verify offline manifest, retry, metadata and cleanup refusal cases before
accepting the workflow changes; native and live provider acceptance remain
separate. Signing and publication run in separate protected jobs. Transfer only the four public signed APT metadata files with exact digest and artifact ID; restore the already verified DEB locally without transferring a duplicate. Retry only against the original frozen snapshot; a committed same-version pointer requires exact readback without writes, and conflicting or newer provider state blocks publication. If temporary inputs have expired, do not regenerate accepted release bytes; reconcile the provider and escalate unresolved state before another authorized release. Roll back only the scoped source changes, not published assets.

## Failed-publication recovery

Before retrying a failed publication, retain the original platform archives and establish whether the failure affected builds, upload or public verification. Correct and regression-test the failed publisher contract before starting another publication. Complete builds need not be repeated while their original archives remain available and their source provenance is still valid.

A job re-run uses its original source revision, so a later publisher correction does not enter that re-run automatically. Running corrected recovery code must preserve the approved artifact version, source revision, signatures, public readback and cleanup gates. It must not silently move an existing release tag, promote another commit to main or grant a development branch access to the protected signing environment. A recovery route that changes those authorization boundaries requires a separate owner decision before implementation or execution.

The one-off recovery workflow is retired after accepted publication and is
retained in Git history. Its temporary signing-environment exception must also
be absent. Do not carry that development-branch authority into normal mainline
publication. A future recovery must receive its own reviewed plan and keep
original archive identities, signatures, exact-byte readback, final pointer and
receipt-gated cleanup. No historical failure permits weakening these controls.

## Limits of verification

Passing source tests does not prove that a native installer is usable. A successful package build does not by itself establish operating-system integration, Windows code signing, a working APT upgrade or public download availability. These have their own acceptance checks.

This document intentionally excludes bucket names, account identifiers, credential inventories, local secret paths and per-run deployment reports. The actual workflow and publisher source are the executable implementation of this contract.

## Atomic publication safety

The publisher uses per-object conditional PutObject.
Absent objects require If-None-Match; mutable replacements require the exact
previous ETag. Snapshot latest.json before changing APT metadata and compare
that original snapshot at final promotion. Any conflict stops without a receipt
or deletion authority; it is never retried as an unconditional overwrite.
Keep immutable same-byte reuse, bounded streamed readback, signatures, mainline
admission and published release identity. Offline storage-contract tests must
exercise intervening creators/replacements, malformed/missing ETags, denied
reads, stale latest snapshots, corrupt bytes and stopped final receipts.
Source verification does not prove a new production publication; its live
readback and owner release approval remain separate gates.

Local readiness validates both permanent dev and main source identities and
requires their reviewed tips to match before tagging. It also inspects existing
release-environment controls. Equality cannot establish CI or owner approval;
required exact-source verification and tag authorization remain independent.

## CI toolchain maintenance

Scope: refresh maintained GitHub Actions implementations while preserving existing
permissions, triggers, runner routing, cache intent and release/publication gates.
JavaScript action internals use supported Node24; this is distinct from project Node.
Project development/build/test tooling targets exact Node26.13.0 LTS. Update
active pins and exact-version source guards together; compatible broader engine
floors and immutable historical receipts remain unchanged. Keep Linux libatomic
prerequisites where Node26 runs in a minimal container.

Maintained action targets:

- `Swatinem/rust-cache`: `v2.9.3` (`d1527c8f67ef9af357290475d4af4b0fab8f12e0`).
- `actions/checkout`: `v7.0.1` (`3d3c42e5aac5ba805825da76410c181273ba90b1`).
- `actions/download-artifact`: `v8.0.2` (`9000827ccba6bdab643e8b6fd33ac0654aef8333`).
- `actions/upload-artifact`: `v7.0.2` (`cf430e030ddbb5b0abf93d22962f4752f3646cd9`).

Milestones:

- [x] Read current source, agent/CI owners, permanent refs and concurrent work.
- [x] Record scope, compatibility decisions, validation and rollback before code.
- [x] Apply scoped action/toolchain and directly related source-contract changes.
- [x] Execute applicable stable checks once at the final gate; report separate
  known-flaky/stability outcomes and unexecuted native/provider gates.
- [x] Record the final local source/verification boundary and remaining blockers.
- [ ] Complete exact-source remote CI and the separately authorized release process.

Planned validation:

- Parse all affected workflow YAML and verify maintained action SHA/runtime identities.
- Review diffs and preserve permissions, events, routing, signing/publication admission,
  artifact names/paths and existing non-Node SDK versions.
- `Existing source-contract suites: tests/test_ci_policy.py`.
- `node --test tests/*.test.mjs`.
- `python3 -m unittest discover -s tests -v (offline source/distribution contracts)`.

Risk and rollback: action majors may change auth/cache/artifact or build-wrapper
behavior; Node-major transitions require the existing tooling checks. Revert the
scoped executable commit and its documentation update separately if needed. This
maintenance does not authorize protected-branch promotion, tags, store upload,
runner changes or cloud deployment. Native/device/provider acceptance remains
independent of local checks. No architecture or application contract changes.

### Local execution outcome

Applicable local source/tooling gates completed successfully.
Remote CI, protected release-branch promotion, native/provider/store acceptance and production deployment are not established by this local execution.

Node26.13.0 with bundled npm11.20.0 was used. Non-Node SDK versions were preserved. Application dependency versions were preserved; any required test-tool compatibility correction is documented separately.

Executed commands (paths are relative to this repository; glob notation abbreviates the recorded expanded file list):

- `python3 -m unittest discover -s tests -v` — exit `0` (STABLE_SOURCE).
- `node --test 'tests/*.test.mjs'` — exit `0` (STABLE_NODE).

Publication boundary: dev maintenance may be shared with these exact outcomes. Failed gates block completion/release. Main/master, accepted tags, deployment configuration and store identities remain outside this maintenance publication. Rollback uses ordinary reverts of the separate executable commits and this documentation receipt.

## Independent COPR preparation

The product-owned `copr-release.yml` accepts an explicit completed protected
tag release run, verifies the canonical public schema 2 pointer and exact
published x86-64 TAR.GZ identity, and builds/reads back its source RPM. The
first stage is read-only except for a one-day Actions artifact containing the
verified SRPM, checksum and minimal prepared-not-submitted receipt. It cannot
publish to COPR or modify the primary release, and requires no provider
credentials. An existing legacy release or a release missing the verified
TAR.GZ must be refused, not reconstructed from a development candidate.

The separately protected first writer is manual and disabled by default. It
requires the reviewed main ref, explicit first-submit selection, an enabled
submission switch and the protected COPR environment. It consumes only the
exact prepared artifact ID and SRPM SHA, rechecks current release provenance and
an empty exact provider project, sends once and reads back the build identity.
An ambiguous submission is never retried automatically. The independent
read-only status step reports missing, pending, failed, built-unverified or
unknown; this is not repository visibility. COPR is not an enabled public
channel until provider repository readback and native acceptance succeed.
The protected submission reports the SHA-256 of the exact admitted SRPM
bytes together with the official release run and provider build ID. Preserve
that independently observed checksum for the separate read-only acceptance
run: rebuilding the source RPM later is not a substitute. Admit only the
same successful official tag release, exact succeeded provider build and
public provider source URL; verify the uploaded SRPM bytes against that
submission checksum. Verify the rebuilt repository RPM SHA-256 independently
from COPR and check the exact public signing-key fingerprint: the canonical
R2 binary RPM digest is not the COPR digest. In an isolated Fedora 45
container, verify signature, NEVRA and source identity, install and reinstall
the exact signed bytes via the specific DNF repository, check all owned files,
runtime loaders and removal, and retain synthetic owner data. No provider
credentials or writes are needed for acceptance; the check does not establish
GUI, previous-version upgrade or real-device acceptance. Fail closed if
provider state, package location, signing key or exact transaction bytes
cannot be verified.
COPR may delegate a public Fedora package URL to its Red Hat Pulp storage.
Allow one HTTPS 301/302/307/308 hop from the canonical CFVigil Fedora 45
package path to the exact corresponding packages.redhat.com public-copr
path. Its delegated artifact may redirect once to the exact COPR production
S3 host, with a UUID and hexadecimal artifact path matching the independently
observed SHA-256, and the exact nonempty five-field legacy signed query with
numeric expiry. A direct HTTP 200 is also allowed at either canonical/prefix
endpoint. Require HTTP 200 at the final approved URL; refuse any further
redirect, other origin, changed path or ambiguous Location header. Use GET
without credentials and never log the temporary signed URL or its query. The project key is
read directly from the canonical COPR origin without redirects. This does
not change the pinned binary checksum, signature, repository or NEVRA gates.

Routine updates of the already verified populated CFVigil project use the
independent workflow only after an exact successful tag-push release, with
current main, tag, repository, release metadata and the complete public
manifest reconciled. Preserve the separately disabled empty-only first
writer, its explicit first-attempt and prior-writer admission, and the
read-only verification lane. The distinct routine writer is default-off
and uses the existing protected COPR environment. Do not broaden provider
permissions or bypass review requirements. The owner must independently
pin the previously accepted public COPR key; missing or changed fingerprint
blocks updates before submission.

Admit only strict numeric upstream versions newer than every complete
provider build and current public package. Require fully paginated and
stable known project/build inventory, an existing succeeded baseline
matching the repository metadata, no pending, unresolved, same/newer,
conflicting or unexpected records, and exact Fedora target/network policy.
Recheck current release provenance and exact prepared SRPM hash before
the sole upload. Record the release run and prepared SRPM digest in the
authenticated writer job metadata and bounded intent receipt. An existing
attempt for the same release or incomplete reconciliation blocks another
POST. For earlier releases, a complete authenticated job inventory proving
that both writers were skipped is no-write evidence, even when Actions
reports aggregate success. A skipped upstream job or aggregate success
alone is not writer evidence. The upload is attempted exactly once, even
if the response is partial, lost or ambiguous. Bounded read-only inventory
comparison against the complete pre-upload baseline may identify one new
build compatible with the returned identity. Missing, contradictory,
duplicate, foreign or unresolved records never establish no-write proof.

Read the signed package inventory from the canonical COPR metadata path
through the same bounded provider HTTPS storage chain; verify compressed
and uncompressed primary SHA-256, exact version and source/binary identity,
and reject other origins and unexpected records. An upload or succeeded
provider build is not publication. Verify exact returned build and uploaded
source digest, current repository binary digest and the previously pinned
signing key, then run the existing CFVigil install, reinstall, loader,
owned-file, removal and synthetic data acceptance. A bounded read-only wait
may end pending; later verification is read-only and never restarts upload.

If reconciliation cannot finish in the original run, a separate
credential-free verification selects the exact failed writer and provider
build. Re-derive release identity and expected SRPM digest from the writer's
authenticated run/job metadata; verify through the same provider and native
gates. The completed native job binds the failed writer, release, build and
source/binary digests. A later update may proceed only with a unique
matching trusted successful receipt and no writer in the verification run.
A skipped, failed, cancelled, mismatched, replayed or foreign receipt never
clears an unresolved writer. No historical exception or new durable receipt
store is required. Only provider success plus public/native acceptance
indicates verified delivery.

A separately approved one-time catch-up for the current previously published
release may use the exact original successful tag run only after delivery-only changes
are promoted to main. It is not a general historical release or manual retry
lane. Refuse an unrelated source change between the published tag and main;
unreleased application or sandbox work must not be promoted merely to
activate delivery. Until the separate owner-approved publication and
environment gates are satisfied, the source candidate performs no provider
write. Expect and reconcile enabled stores independently against their
actual versions; a missing workflow, failed build or delayed provider
acceptance is not implicit success. Preserve the verified direct hub and
existing signing. See the [common distribution
contract](https://github.com/morozhenko-apps/security/blob/dev/docs/RELEASE_CONTRACT.md#multi-channel-distribution-and-public-download-metadata).
