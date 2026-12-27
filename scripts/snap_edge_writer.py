#!/usr/bin/env python3
"""First Edge submission only. No stable promotion, retry or R2 writes."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess

from copr_release_admission import read_api, read_pointer
from public_release_manifest import unique_pairs
from snap_edge_admission import normalize_inventory, reconcile_edge
from snap_release import package_name
from snap_release_admission import REPOSITORY, SNAP_ID, require, verify_inputs

DASHBOARD = "https://dashboard.snapcraft.io"
CHANNEL = "latest/edge"
CREDENTIAL = "SNAPCRAFT_STORE_CREDENTIALS"
ACL = {"package_access", "package_push", "package_release"}
WORKFLOW = ".github/workflows/snap-edge.yml"
TITLE = "CFVigil Edge first submission "
MAX_JSON = 1024 * 1024
MAX_REVISIONS = 500
# Emit only these fixed categories in read-only preflight, not exception text
# or raw Store responses. The submit path retains its uncertainty warning.
PREFLIGHT_CATEGORIES = {
    "edge-main-only", "edge-preflight-args", "store-credential-missing",
    "store-credential-scope", "store-expiry-missing", "store-expiry-null",
    "store-expiry-malformed", "store-expiry-non-utc", "store-expiry-expired",
    "store-expiry-over-bound", "store-identity", "store-channel-map",
    "store-history-bound", "store-history-revision", "store-history-detail",
    "store-channel-revision", "store-channel-map-incomplete",
    "store-channel-identity", "store-edge-nonstandard", "store-inventory-changed",
    "store-read-path", "store-read-whoami-status", "store-read-channel-map-status",
    "store-read-history-status", "store-read-revision-status", "store-response-size",
}
RUN_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
REVISION_FIELDS = ("revision", "version", "sha3-384", "size", "grade",
                   "confinement", "base", "architectures", "status")


def require_identity(value):
    require(type(value) is str and SNAP_ID.fullmatch(value), "store-identity")
    return value


def validate_scope(raw, snap_id, *, now):
    require(type(raw) is dict and type(raw.get("permissions")) is list
            and len(raw["permissions"]) == len(ACL) and set(raw["permissions"]) == ACL
            and raw.get("packages") == [snap_id]
            and raw.get("channels") == [CHANNEL], "store-credential-scope")
    require("expires" in raw, "store-expiry-missing")
    expires = raw["expires"]
    require(expires is not None, "store-expiry-null")
    require(type(expires) is str and len(expires) <= 40
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                             r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?", expires),
            "store-expiry-malformed")
    try:
        expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("store-expiry-malformed") from None
    # The Store API declares UTC only. Snapcraft appends Z to the raw whoami
    # timestamp; the complete timezone-less provider form is also explicitly UTC.
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    require(expiry.utcoffset() == timedelta(0) and not expires.endswith("-00:00"),
            "store-expiry-non-utc")
    require(now < expiry, "store-expiry-expired")
    require(expiry <= now + timedelta(days=7), "store-expiry-over-bound")


def read_inventory(get, *, now):
    scope = get("/api/v2/tokens/whoami")
    view = get("/api/v2/snaps/cfvigil/channel-map")
    require(type(view) is dict and type(view.get("snap")) is dict
            and view["snap"].get("name") == "cfvigil" and view["snap"].get("private") is False
            and view["snap"].get("default-track") in (None, "latest")
            and type(view.get("channel-map")) is list and type(view.get("revisions")) is list
            and type(view["snap"].get("channels")) is list
            and sum(c.get("name") == CHANNEL and c.get("track") == "latest"
                    and c.get("risk") == "edge" and c.get("branch") is None
                    for c in view["snap"]["channels"]) == 1, "store-channel-map")
    snap_id = require_identity(view["snap"].get("id"))
    validate_scope(scope, snap_id, now=now)
    # The documented default is the maximum page size. A successful short
    # page is exhausted; a full page is not evidence of complete history.
    # Never filter architectures: a conflicting non-amd64 revision is a blocker.
    endpoint = f"/dev/api/snaps/{snap_id}/history"
    history = get(endpoint)
    require(type(history) is list and len(history) < MAX_REVISIONS, "store-history-bound")
    revisions = {}
    for entry in history:
        number = entry["revision"]
        require(type(number) is int and 0 < number < 10**16 and number not in revisions,
                "store-history-revision")
        detail = get(f"/api/v2/snaps/cfvigil/revisions/{number}")["revision"]
        require(detail["revision"] == number and detail["version"] == entry["version"],
                "store-history-detail")
        revisions[number] = {field: detail[field] for field in REVISION_FIELDS}
    related_ids = set()
    for related in view["revisions"]:
        number = related["revision"]
        require(number not in related_ids and number in revisions
                and all(related[field] == revisions[number][field]
                    for field in ("version", "size", "sha3-384", "architectures", "confinement", "grade", "base")),
                "store-channel-revision")
        related_ids.add(number)
    require(related_ids == {row["revision"] for row in view["channel-map"]},
            "store-channel-map-incomplete")
    edge = None
    seen = set()
    for row in view["channel-map"]:
        key = (row["channel"], row["architecture"])
        require(key not in seen and row["revision"] in revisions
                and row["architecture"] == "amd64", "store-channel-identity")
        seen.add(key)
        if key == (CHANNEL, "amd64"):
            require(row.get("expiration-date") is None
                    and type(row.get("progressive")) is dict
                    and all(v is None for v in row["progressive"].values()),
                    "store-edge-nonstandard")
            edge = row["revision"]
    observation = {"snap_name": "cfvigil", "snap_id": snap_id, "complete": True,
                   "revisions": list(revisions.values()), "edge_revision": edge}
    normalize_inventory(observation)
    return observation


def first_attempt(api, release_id, current_id, head, *, attempt):
    require(RUN_ID.fullmatch(release_id) and RUN_ID.fullmatch(current_id)
            and attempt == "1" and re.fullmatch(r"[a-f0-9]{40}", head), "edge-run-identity")
    listing = api(f"repos/{REPOSITORY}/actions/workflows/snap-edge.yml/runs?per_page=100")
    runs = listing["workflow_runs"]
    require(type(runs) is list and type(listing["total_count"]) is int
            and listing["total_count"] == len(runs) <= 100, "edge-writer-history")
    title = TITLE + release_id
    matched = [r for r in runs if r["display_title"] == title]
    require(len(matched) == 1, "edge-previous-or-ambiguous-attempt")
    record = matched[0]
    require(record["id"] == int(current_id) and record["run_attempt"] == 1
            and record["event"] == "workflow_dispatch" and record["head_branch"] == "main"
            and record["head_sha"] == head and record["path"].split("@", 1)[0] == WORKFLOW
            and record["head_repository"]["full_name"].lower() == REPOSITORY,
            "edge-writer-run")
    main = api(f"repos/{REPOSITORY}/git/ref/heads/main")
    require(main["ref"] == "refs/heads/main" and main["object"]["type"] == "commit"
            and main["object"]["sha"] == head, "edge-main-changed")


def submit_first(release_id, folder, manifest, *, api, pointer, inventory, upload, guard):
    guard()
    decision = reconcile_edge(release_id, folder, manifest, api=api, pointer=pointer,
                              read_inventory=inventory, prior_attempt="never-attempted")
    require(decision["status"] == "first-submission-candidate", "edge-not-first-submission")
    guard()
    # Re-admit after the history check, immediately before the single send.
    require(reconcile_edge(release_id, folder, manifest, api=api, pointer=pointer,
                           read_inventory=inventory, prior_attempt="never-attempted") == decision,
            "edge-input-changed")
    # Do not infer prior-attempt state from absence after the upload boundary.
    package = folder / package_name(decision["version"])
    try:
        upload(package)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return reconcile_edge(release_id, folder, manifest, api=api, pointer=pointer,
                          read_inventory=inventory, prior_attempt="possible-attempt")


def client_reader():
    # The supported Canonical client supplies and binds the exported macaroon;
    # neither token nor provider response is logged or written to disk.
    from craft_store import UbuntuOneStoreClient, endpoints

    require(bool(os.environ.get(CREDENTIAL)), "store-credential-missing")
    os.environ["CRAFT_STORE_RETRIES"] = "0"
    client = UbuntuOneStoreClient(base_url=DASHBOARD,
        storage_base_url="https://upload.apps.ubuntu.com", auth_url="https://login.ubuntu.com",
        endpoints=endpoints.U1_SNAP_STORE, application_name="cfvigil-edge",
        user_agent="CFVigil-EdgeVerifier/1.0", environment_auth=CREDENTIAL,
        ephemeral=True, file_fallback=False)

    def get(path):
        if path == "/api/v2/tokens/whoami":
            endpoint = "whoami"
        elif path == "/api/v2/snaps/cfvigil/channel-map":
            endpoint = "channel-map"
        elif re.fullmatch(r"/dev/api/snaps/[A-Za-z0-9]{32}/history", path):
            endpoint = "history"
        elif re.fullmatch(r"/api/v2/snaps/cfvigil/revisions/[1-9][0-9]{0,15}", path):
            endpoint = "revision"
        else:
            raise ValueError("store-read-path")
        with client.request("GET", DASHBOARD + path, headers={"Accept": "application/json"},
                            timeout=(10, 30), allow_redirects=False, stream=True) as response:
            require(response.status_code == 200, f"store-read-{endpoint}-status")
            raw = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                raw.extend(chunk)
                require(len(raw) <= MAX_JSON, "store-response-size")
        return json.loads(raw, object_pairs_hook=unique_pairs)
    return get


def upload_once(package):
    # Snapcraft's supported CLI uploads and requests only Edge, then waits for
    # the Store processing result. A timeout is uncertain, not retry authority.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG", "LC_ALL",
                                     "XDG_RUNTIME_DIR") if k in os.environ}
    env[CREDENTIAL] = os.environ[CREDENTIAL]
    env["CRAFT_STORE_RETRIES"] = "0"
    result = subprocess.run(["/snap/bin/snapcraft", "upload", str(package), "--release", CHANNEL],
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=600, check=False)
    require(result.returncode == 0, "edge-upload-result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    try:
        require(os.environ.get("GITHUB_REF") == "refs/heads/main"
                and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
                and os.environ.get("GITHUB_REPOSITORY", "").lower() == REPOSITORY, "edge-main-only")
        get = client_reader()
        inventory = lambda: read_inventory(get, now=datetime.now(timezone.utc))
        if args.preflight:
            require(not (args.run_id or args.folder or args.manifest), "edge-preflight-args")
            require(normalize_inventory(inventory()) == normalize_inventory(inventory()), "store-inventory-changed")
            print("Store read-only credential and inventory preflight passed.")
            return
        require(args.run_id and args.folder and args.manifest, "edge-submit-args")
        require(os.environ.get("CONFIRM_FIRST_SUBMISSION") == "true", "edge-explicit-first-attempt")
        def guard():
            first_attempt(read_api, args.run_id, os.environ["GITHUB_RUN_ID"],
                os.environ["GITHUB_SHA"], attempt=os.environ["GITHUB_RUN_ATTEMPT"])
            public, _, _ = verify_inputs(args.run_id, args.folder, args.manifest)
            require(public["commit"] == os.environ["GITHUB_SHA"], "edge-release-source")
        result = submit_first(args.run_id, args.folder, args.manifest, api=read_api,
                              pointer=read_pointer, inventory=inventory, upload=upload_once, guard=guard)
        print(json.dumps({key: result[key] for key in ("version", "status", "revision",
                                                       "signed_install_verified")}))
        require(result["status"] == "edge-pair-required", "edge-readback-pending")
    except Exception as error:
        if args.preflight:
            category = (error.args[0] if type(error) is ValueError and len(error.args) == 1
                        and type(error.args[0]) is str and error.args[0] in PREFLIGHT_CATEGORIES
                        else "store-preflight-refused")
            parser.exit(2, f"Protected Edge read-only preflight refused: {category}.\n")
        parser.exit(2, "Protected Edge gate refused or submission is uncertain; reconcile, never retry.\n")


if __name__ == "__main__":
    main()
