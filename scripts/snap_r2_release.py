"""Dormant signed-pair R2 publisher source; no credential loading or CLI.

A separately approved writer must provide a restricted R2 client on an isolated
runner after reader activation. No protected workflow invokes this module yet.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

from copr_release_admission import read_api
from public_release_manifest import MAX_BYTES, SNAP_PAIR, append_snap_pair, parse
from r2_release import (BASE, digest, safe_file, exact_public_stream, object_head,
                        pointer_bytes, upload, verify_descriptor)
from snap_release_admission import verify_inputs, verify_pair, verify_signed_install, run_command


def require(condition, category):
    if not condition:
        raise ValueError(category)


def public_pointer(stream):
    with stream(BASE + "latest.json") as response:
        raw = response.read(MAX_BYTES + 1)
    require(0 < len(raw) <= MAX_BYTES, "public-pointer-size")
    return raw


def publish_pair(client, release_run_id, unsigned_folder, manifest_file, signed_folder,
                 revision, scratch, *, api=read_api, public_stream=exact_public_stream,
                 run=run_command):
    """Verify provider and signed install before any R2 mutation, append both or neither.

    This is not a provider credential boundary or an externally callable writer.
    Caller owns an isolated runner and a separately authorized serialized write.
    """
    require(scratch.is_dir() and not scratch.is_symlink(), "scratch-directory")
    pointer = lambda product: public_pointer(public_stream)
    public, _, frozen = verify_inputs(release_run_id, unsigned_folder, manifest_file,
                                      api=api, pointer=pointer)
    verified = verify_pair(signed_folder, frozen, revision, run=run)
    verify_signed_install(signed_folder, revision, public["version"], run=run)
    # Freeze private and public pointer bytes before any write, even on retry.
    initial = object_head(client, "latest.json")
    prior_raw = pointer_bytes(client, initial, MAX_BYTES)
    require(prior_raw is not None and parse(prior_raw, "CFVigil") == public
            and public_pointer(public_stream) == prior_raw, "pointer-snapshot")
    version = public["version"]
    paths = (signed_folder / f"cfvigil_{revision}.snap", signed_folder / f"cfvigil_{revision}.assert")
    relative = (f"linux/cfvigil_{version}_amd64.snap", f"linux/cfvigil_{version}_amd64.assert")
    descriptors = []
    for key, file, name, checked in zip(SNAP_PAIR, paths, relative, (verified["snap"], verified["assertion"])):
        require(safe_file(file) == checked["size"] and digest(file) == checked["sha256"], "verified-pair-changed")
        descriptors.append(dict(zip(("platform", "arch", "flavor", "format"), key)) |
                           {"url": BASE + name, "size": checked["size"], "sha256": checked["sha256"]})
    amended = append_snap_pair(prior_raw, descriptors)
    # Revalidate every retained immutable descriptor, not just pointer metadata.
    for item in public["files"]:
        verify_descriptor(client, item, public_stream=public_stream)
    if amended == public:
        require(pointer_bytes(client, initial, MAX_BYTES) == prior_raw and
                public_pointer(public_stream) == prior_raw, "pointer-changed-on-reconciliation")
        return {"status": "already-verified", "version": version, "commit": public["commit"]}
    # Unreachable stale pointer artifacts are not advertised. Existing mismatched
    # bytes fail closed; an interrupted first upload is reused, never overwritten.
    # Preflight both existing immutable destinations before the first write.
    for name, descriptor in zip(relative, descriptors):
        if object_head(client, name) is not None:
            verify_descriptor(client, descriptor, public_stream=public_stream)
    for file, name, descriptor in zip(paths, relative, descriptors):
        require(safe_file(file) == descriptor["size"] and digest(file) == descriptor["sha256"],
                "verified-pair-changed")
        upload(client, name, file, True)
        verify_descriptor(client, descriptor, public_stream=public_stream)
    require(public_pointer(public_stream) == prior_raw, "public-pointer-changed")
    with tempfile.TemporaryDirectory(prefix="snap-pointer-", dir=scratch) as temporary:
        final = Path(temporary) / "latest.json"
        final_bytes = (json.dumps(amended, indent=2, sort_keys=True) + "\n").encode()
        require(len(final_bytes) <= MAX_BYTES, "amended-pointer-size")
        final.write_bytes(final_bytes)
        upload(client, "latest.json", final, False, expected_latest=initial)
        require(public_pointer(public_stream) == final_bytes, "amended-pointer-readback")
    return {"status": "verified", "version": version, "commit": public["commit"]}
