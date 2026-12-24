# CFVigil product contract

CFVigil is a read-only desktop companion for monitoring Cloudflare Workers and Pages. Supported platforms: Linux and Windows.

## Interface

The compact tray card contains five cells: successful, deploying, issues, resources, and hide. It has no duplicate application title. The resource list expands upward, with the bottom edge anchored; search appears between the list and card only while expanded. Each row contains a name, relative event age, status lamp and action to open its Cloudflare page. Long lists scroll; empty lists use their natural content height. Native Wayland geometry accepts the 92-pixel compact state and all measured expanded heights from 142 through 510 pixels, retaining the bottom and right anchors when search or content changes the height.

## Status

The [latest Workers Builds endpoint](https://developers.cloudflare.com/api/builds/latest/methods/get/) may return a preview build. Excluding that build does not prove that the serving production deployment is the latest relevant attempt: when production evidence is unavailable, the Worker remains unverified rather than healthy. This avoids extra polling requests and respects the shared API budget.

| Lamp | Meaning |
| --- | --- |
| Green | Latest relevant attempt verified successful |
| Yellow | Latest attempt queued, initializing or running |
| Red | Latest attempt failed, or a separately verified incident is active |
| Grey | Status unavailable, incomplete or unverified |

Pages statuses use **production** deployments, never Preview. Workers exclude explicitly identified pull-request Preview builds; uncertain provider evidence remains unverified. A newer running attempt supersedes an older failure, while a newer failure supersedes an older success. Deployment status is not a website uptime check.

Worker error spikes and zone-level WAF blocking spikes are independent observations. Only a verified non-spiking analytics result clears a Worker runtime incident, even if deployment status is unknown. Missing analytics cannot prove recovery; a WAF event cannot be attributed to an individual Worker without supporting evidence. Verified Worker deployment transitions retain an independent in-memory baseline even while the runtime incident overrides the displayed color. A new failed attempt and runtime recovery can therefore both produce events; unknown or unchanged attempts do not fabricate new events.

## Monitoring and local state

Cloudflare requests use one bounded, read-only polling loop and the account permissions granted by the user. Large catalogs rotate Worker and Pages deployment details within the shared call limit, reserving room for runtime and WAF analytics. Unchecked details remain unverified; restoring the same observed deployment does not create a new event. Independent provider failures do not erase verified information from other sources or create false success. Rate limits and disconnections preserve unknown states.

Settings are transactional: Cancel discards drafts; Apply changes only the selected fields. A newly configured account displays a pending-sync indicator until the initial request finishes or fails. A substantive connection or polling settings change cancels an outstanding obsolete scan before starting the next one; the same single scheduler and revision publication guard remain in force. Localized errors, notifications and searchable event history preserve actual provider outcomes. User-controlled language, polling interval and launch-at-login are supported.

The API token stays in the operating system credential store. Applying an empty account ID disconnects the current account. A switch or explicit token replacement first persists the disconnected state, invalidates the previous polling revision, clears the visible account data, and removes the old credential. Connecting another account requires an explicit new token; a credential left over after an interrupted disconnect is never reused. If writing the new token or account fails, the disconnected state remains and the next user can retry without restoring the previous account. If the disconnection cannot be persisted, disconnect in memory, attempt to remove the credential, do not start a new login, and explicitly report that durable sign-out failed. Local event history is scoped to the connected account; legacy history is moved to the account that was configured before the first upgrade, not imported into a new login. Preferences remain independent.

Windows upgrade and ordinary uninstall preserve local settings and credentials. Explicit **Delete application data** during Windows uninstall removes CFVigil user data and its credential; failures must be surfaced. Linux package removal does not automatically erase OS keyring entries.

The interface supports keyboard and screen-reader access, right-to-left layouts, localized labels and native window dragging. CFVigil does not deploy, edit Cloudflare configuration, track GitHub Actions or test site availability.

See [QA acceptance](qa/MODE_B_MATRIX.md) and [distribution contract](DISTRIBUTION.md).

## Catalog screenshots

Capture the checksum-verified Linux release in a disposable X11 session with
private application state, no host credential service, and external networking
disabled. Populate only fictional Workers and Pages names and representative
past deployment events using the recorded local history contract. The tray
catalog must display cached resources as unverified. A separate live-provider
scenario requires an authorized isolated account and actual provider results.

Capture the resource roster and search, then the native history and its
incident filter. Check the visible state before saving each frame. Keep the
capture date, release hash, synthetic fixture and reviewed exports outside Git.
Failed or superseded exports can be replaced from the previous reviewed bundle.

Run `bash scripts/capture_store_assets.sh /path/to/verified/cfvigil /path/to/new-output`
on Linux with user/network namespaces, D-Bus, Xvfb, Openbox, xcompmgr, X11
inspection utilities, Tesseract, and Python with D-Bus, PyGObject, Pillow
and PyAutoGUI. The runner opens the actual tray item and history window.
Select the primary English set for the catalog. Keep provider-specific upload
checks and Windows-native captures independent of the Linux replay.
