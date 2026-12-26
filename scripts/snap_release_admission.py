#!/usr/bin/env python3
"""Read-only provider admission for exact protected CFVigil Snap release inputs."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess

from copr_release_admission import admit, read_api, read_pointer
from r2_release import BASE, digest, safe_file
from public_release_manifest import registry
from snap_release import package_name, read_json, snapshot

REPOSITORY = "morozhenko-apps/cfvigil"
ARTIFACTS = {"cfvigil-release-snap", "cfvigil-release-manifest"}
REVISION = re.compile(r"[1-9][0-9]{0,15}\Z")
SNAP_ID = re.compile(r"[A-Za-z0-9]{32}\Z")


def require(condition, category):
    if not condition:
        raise ValueError(category)


def select(release_run_id, *, api=read_api, pointer=read_pointer):
    raw, public, _ = admit("CFVigil", REPOSITORY, release_run_id, api=api, pointer=pointer)
    listing = api(f"repos/{REPOSITORY}/actions/runs/{release_run_id}/artifacts?per_page=100")
    require(isinstance(listing, dict) and type(listing.get("total_count")) is int
            and type(listing.get("artifacts")) is list
            and listing["total_count"] == len(listing["artifacts"]) <= 100, "artifact-inventory")
    chosen = {}
    for artifact in listing["artifacts"]:
        require(isinstance(artifact, dict), "artifact-entry")
        name = artifact.get("name")
        if name not in ARTIFACTS:
            continue
        source = artifact.get("workflow_run") or {}
        identity = artifact.get("id")
        require(name not in chosen and type(identity) is int and identity > 0
                and artifact.get("expired") is False and source.get("id") == int(release_run_id)
                and source.get("head_sha") == public["commit"], "artifact-provenance")
        chosen[name] = identity
    require(set(chosen) == ARTIFACTS and len(set(chosen.values())) == 2, "artifact-selection")
    return raw, public, chosen


def verify_inputs(release_run_id, folder, frozen_file, *, api=read_api, pointer=read_pointer):
    raw, public, chosen = select(release_run_id, api=api, pointer=pointer)
    state = read_json(frozen_file)
    require(type(state) is dict and type(state.get("schema")) is int and state["schema"] == 1 and state.get("product") == "CFVigil"
            and state.get("version") == public["version"] and state.get("tag") == public["tag"]
            and state.get("source_revision") == public["commit"] and state.get("run_id") == release_run_id
            and state.get("selected_targets") == ["linux", "windows", "snap"]
            and state.get("disabled_targets") == [] and set(state.get("destinations", {})) ==
            {"r2", "github-release", "snap-store"}, "frozen-release-identity")
    platforms = state.get("platforms", {})
    require(type(platforms) is dict and set(platforms) == {"linux", "windows", "snap"}, "frozen-platforms")
    # The current public native pointer must be the exact frozen protected
    # native package set, not just another pointer with the same tag and SHA.
    required, optional, _ = registry("CFVigil", public["version"], None)
    native_registry = required | {key: path for key, path in optional.items() if key[-1] in {"tar.gz", "rpm"}}
    observed = {}
    for item in public["files"]:
        key = tuple(item[field] for field in ("platform", "arch", "flavor", "format"))
        if key[-1] in {"snap", "snap-assert"}:
            continue
        require(key in native_registry, "native-pointer-selection")
        relative = native_registry[key]
        native = platforms[item["platform"]]
        require(native.get("verified") is True and re.fullmatch(r"[1-9][0-9]{0,19}", native.get("artifact_id", ""))
                and item["url"] == BASE + relative and native["files"].get(relative) ==
                {"size": item["size"], "sha256": item["sha256"]}, "native-pointer-provenance")
        observed[key] = True
    require(set(observed) == set(native_registry), "native-pointer-selection")
    expected = {"artifact_id": str(chosen["cfvigil-release-snap"]), "verified": True,
                "files": snapshot(folder, public["version"], public["commit"])}
    require(platforms["snap"] == expected and platforms["snap"].get("verified") is True
            and all(type(item["size"]) is int for item in platforms["snap"]["files"].values()),
            "frozen-snap-input")
    require(pointer("CFVigil") == raw, "release-pointer-changed")
    return public, chosen, expected["files"]["snap/" + package_name(public["version"])]


def assertion_headers(raw, expected_type):
    """Read bounded headers from trusted snapd output, not raw assertion signatures."""
    require(type(raw) is str and 0 < len(raw) <= 1024 * 1024, "assertion-size")
    result = {}
    for line in raw.split("\n\n", 1)[0].splitlines():
        if line.startswith(" "):
            continue  # nested fields are not used in the admission decision
        key, separator, value = line.partition(": ")
        require(separator and re.fullmatch(r"[a-z][a-z0-9-]*", key) and key not in result,
                "assertion-headers")
        result[key] = value
    require(result.get("type") == expected_type, "assertion-type")
    return result


def run_command(args):
    result = subprocess.run(args, capture_output=True, timeout=120, check=False)
    require(result.returncode == 0 and len(result.stdout) <= 1024 * 1024, "snapd-verification")
    return result.stdout.decode("utf-8")


def verify_pair(folder, frozen_package, revision, *, run=run_command, expected_snap_id=None):
    """Match immutable bytes and authenticated revision, using snapd's trust store.

    This is not a native signed-install result or authority to write R2.
    Caller must use an isolated runner; snap ack changes only its local trust DB.
    """
    require(isinstance(revision, str) and REVISION.fullmatch(revision), "store-revision")
    require(expected_snap_id is None or
            (isinstance(expected_snap_id, str) and SNAP_ID.fullmatch(expected_snap_id)), "store-snap-identity")
    package = folder / f"cfvigil_{revision}.snap"
    assertion = folder / f"cfvigil_{revision}.assert"
    require(folder.is_dir() and not folder.is_symlink() and
            {path.name for path in folder.iterdir()} == {package.name, assertion.name}, "store-pair-inventory")
    require(safe_file(package) == frozen_package["size"] and digest(package) == frozen_package["sha256"]
            and safe_file(assertion) <= 1024 * 1024, "store-pair-bytes")
    with package.open("rb") as stream:
        sha3 = base64.urlsafe_b64encode(hashlib.file_digest(stream, "sha3_384").digest()).decode("ascii")
    bundle = b"\n\n" + assertion.read_bytes().strip(b"\n") + b"\n\n"
    run(["sudo", "snap", "ack", str(assertion)])
    trusted_revision = run(["snap", "known", "snap-revision", f"snap-sha3-384={sha3}"])
    record = assertion_headers(trusted_revision, "snap-revision")
    snap_id = record.get("snap-id", "")
    require(record.get("snap-sha3-384") == sha3 and record.get("snap-size") == str(frozen_package["size"])
            and record.get("snap-revision") == revision and SNAP_ID.fullmatch(snap_id)
            and (expected_snap_id is None or snap_id == expected_snap_id), "signed-revision-identity")
    trusted_declaration = run(["snap", "known", "snap-declaration", "series=16", f"snap-id={snap_id}"])
    declaration = assertion_headers(trusted_declaration, "snap-declaration")
    require(declaration.get("snap-id") == snap_id and declaration.get("snap-name") == "cfvigil"
            and declaration.get("series") == "16", "signed-package-identity")
    # A previously trusted database entry alone is not evidence that the file
    # destined for direct delivery contains the matching authenticated assertion.
    for trusted in (trusted_revision, trusted_declaration):
        require(b"\n\n" + trusted.encode("utf-8").strip(b"\n") + b"\n\n" in bundle,
                "trusted-assertion-missing-from-pair")
    return {"revision": revision, "snap": frozen_package,
            "assertion": {"size": safe_file(assertion), "sha256": digest(assertion)}}


def verify_signed_install(folder, revision, version, *, run=run_command):
    """Signature-enforced local installation on a disposable Ubuntu runner only."""
    require(isinstance(revision, str) and REVISION.fullmatch(revision), "store-revision")
    require(run(["snap", "debug", "confinement"]).strip() == "strict", "native-confinement")
    def installed_rows():
        rows = [line.split() for line in run(["snap", "list"]).splitlines()]
        return [row for row in rows if row and row[0] == "cfvigil"]
    require(not installed_rows(), "preexisting-snap-installation")
    package = folder / f"cfvigil_{revision}.snap"
    installed = False
    try:
        try:
            run(["sudo", "snap", "install", str(package)])
            installed = True
        except BaseException:
            # Reconcile a potentially accepted local install before cleanup;
            # never remove a preexisting or ambiguous installation.
            rows = installed_rows()
            if rows:
                require(len(rows) == 1 and rows[0][1:3] == [version, revision], "ambiguous-native-installation")
                installed = True
            raise
        rows = installed_rows()
        require(len(rows) == 1 and len(rows[0]) >= 6 and rows[0][1:3] == [version, revision]
                and not {"classic", "devmode", "dangerous"}.intersection(rows[0][-1].split(',')),
                "signed-native-installation")
    finally:
        if installed:
            run(["sudo", "snap", "remove", "--purge", "cfvigil"])
            require(not installed_rows(), "signed-native-cleanup")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--signed-folder", type=Path)
    parser.add_argument("--store-revision")
    parser.add_argument("--signed-install", action="store_true")
    args = parser.parse_args()
    try:
        require(bool(args.folder) == bool(args.manifest) and
                bool(args.signed_folder) == bool(args.store_revision) and
                (not args.signed_install or bool(args.signed_folder)), "arguments")
        if args.folder:
            public, _, frozen = verify_inputs(args.run_id, args.folder, args.manifest)
            if args.signed_folder:
                pair = verify_pair(args.signed_folder, frozen, args.store_revision)
                if args.signed_install:
                    verify_signed_install(args.signed_folder, args.store_revision, public["version"])
                print(json.dumps({"version": public["version"], "pair": pair,
                                  "signed_install_verified": args.signed_install}, sort_keys=True))
            else:
                print(json.dumps({"version": public["version"], "package": frozen}, sort_keys=True))
        else:
            require(not args.signed_folder, "arguments")
            _, _, artifacts = select(args.run_id)
            print(json.dumps(artifacts, sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        parser.exit(2, "Protected Snap admission refused.\n")


if __name__ == "__main__":
    main()
