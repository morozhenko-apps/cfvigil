"""Dormant, provider-independent CFVigil Edge reconciliation gate.

No CLI, credentials, Store requests, upload, release, or R2 mutations. A future
protected caller must provide complete authenticated readback and verified
previous-attempt history; this gate alone cannot authorize an upload.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

from public_release_manifest import MAX_BYTES
from r2_release import VERSION, digest, safe_file
from snap_release import package_name
from snap_release_admission import REVISION, SNAP_ID, require, verify_inputs, verify_pair

SHA3 = re.compile(r"[a-f0-9]{96}\Z")
STATUSES = {"Published", "Unpublished", "ManualReviewPending", "NeedsInformation",
            "AutomaticallyRejected", "Rejected"}
PRIOR_STATES = {"never-attempted", "possible-attempt", "unknown"}
MAX_REVISIONS = 500


def version_key(value):
    require(type(value) is str and len(value) <= 64 and VERSION.fullmatch(value), "store-version")
    return tuple(map(int, value.split(".")))


def revision_number(value):
    require(type(value) is int and REVISION.fullmatch(str(value)), "store-revision")
    return value


@dataclass(frozen=True)
class Revision:
    revision: int
    version: str
    sha3: str
    size: int
    grade: str
    confinement: str
    base: str | None
    status: str


@dataclass(frozen=True)
class StoreObservation:
    snap_id: str
    revisions: tuple[Revision, ...]
    edge_revision: int | None


def normalize_inventory(raw):
    """Validate the bounded complete normalized observation, not raw credentials.

    The authenticated reader must establish pagination completeness and the
    current latest/edge AMD64 mapping before constructing this internal input.
    Extra architectures are outside the pilot contract, not silently dropped.
    """
    require(type(raw) is dict and set(raw) == {"snap_name", "snap_id", "complete", "revisions", "edge_revision"}
            and raw["snap_name"] == "cfvigil" and raw["complete"] is True
            and type(raw["snap_id"]) is str and SNAP_ID.fullmatch(raw["snap_id"])
            and type(raw["revisions"]) is list and len(raw["revisions"]) <= MAX_REVISIONS,
            "store-inventory")
    revisions = {}
    fields = {"revision", "version", "sha3-384", "size", "grade", "confinement", "base", "architectures", "status"}
    for item in raw["revisions"]:
        require(type(item) is dict and set(item) == fields, "store-revision-record")
        number = revision_number(item["revision"])
        version_key(item["version"])
        require(number not in revisions and type(item["sha3-384"]) is str and SHA3.fullmatch(item["sha3-384"])
                and type(item["size"]) is int and 0 < item["size"] <= 350 * 1024 * 1024
                and item["architectures"] == ["amd64"]
                and type(item["grade"]) is str and item["grade"] in {"stable", "devel"}
                and type(item["confinement"]) is str and item["confinement"] in {"strict", "classic", "devmode"}
                and (item["base"] is None or (type(item["base"]) is str and re.fullmatch(r"core[0-9]{2}", item["base"])))
                and type(item["status"]) is str and item["status"] in STATUSES,
                "store-revision-record")
        revisions[number] = Revision(number, item["version"], item["sha3-384"], item["size"],
                                     item["grade"], item["confinement"], item["base"], item["status"])
    edge = raw["edge_revision"]
    if edge is not None:
        revision_number(edge)
        require(edge in revisions and revisions[edge].status == "Published", "store-edge-map")
    return StoreObservation(raw["snap_id"], tuple(revisions[n] for n in sorted(revisions)), edge)


def candidate_sha3(package: Path, frozen):
    """Independently recheck the admitted immutable bytes and derive Store hash."""
    expected_size = safe_file(package)
    require(type(frozen) is dict and type(frozen.get("size")) is int
            and frozen["size"] == expected_size, "edge-frozen-package-size")
    sha256, sha3, size = hashlib.sha256(), hashlib.sha3_384(), 0
    with package.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(chunk)
            require(size <= expected_size, "edge-frozen-package-size")
            sha256.update(chunk)
            sha3.update(chunk)
    require(size == expected_size and sha256.hexdigest() == frozen.get("sha256"), "edge-frozen-package-bytes")
    return sha3.hexdigest()


def classify(version, size, sha3, inventory: StoreObservation, prior_attempt):
    """Only a read-only disposition; never a decision to send or promote."""
    wanted = version_key(version)
    require(type(size) is int and 0 < size <= 350 * 1024 * 1024
            and type(sha3) is str and SHA3.fullmatch(sha3), "edge-candidate-identity")
    require(type(prior_attempt) is str and prior_attempt in PRIOR_STATES, "edge-prior-attempt")
    matches = []
    for item in inventory.revisions:
        require(version_key(item.version) <= wanted, "store-newer-version")
        require(item.sha3 != sha3 or item.version == version, "store-conflicting-digest")
        if item.version == version:
            matches.append(item)
    require(len(matches) <= 1, "store-ambiguous-version")
    if not matches:
        return {"status": "first-submission-candidate" if prior_attempt == "never-attempted"
                else "submission-uncertain", "revision": None}
    item = matches[0]
    require(item.sha3 == sha3 and item.size == size and item.grade == "stable"
            and item.confinement == "strict" and item.base == "core24", "store-conflicting-version")
    if item.status in {"ManualReviewPending", "NeedsInformation"}:
        status = "review-pending"
    elif item.status in {"AutomaticallyRejected", "Rejected"}:
        status = "revision-rejected"
    elif inventory.edge_revision == item.revision:
        status = "edge-pair-required"
    else:
        status = "revision-not-edge"
    return {"status": status, "revision": str(item.revision)}


def reconcile_edge(release_run_id, unsigned_folder, manifest_file, *, api, pointer,
                   read_inventory, prior_attempt="unknown", signed_folder=None, run=None):
    """Compose exact frozen transport admission, stable provider readback and pair proof.

    All I/O is supplied by the separately trusted caller. `run` is required
    only to verify signed bytes with snapd on an isolated runner. No signed
    installation or delivery authority is claimed by this result.
    """
    first_pointer = None

    def unchanged_pointer(product):
        nonlocal first_pointer
        value = pointer(product)
        require(type(value) is bytes and 0 < len(value) <= MAX_BYTES, "edge-pointer-record")
        if first_pointer is None:
            first_pointer = value
        require(first_pointer == value, "edge-pointer-changed")
        return value

    public, _, frozen = verify_inputs(release_run_id, unsigned_folder, manifest_file,
                                      api=api, pointer=unchanged_pointer)
    version = public["version"]
    package = unsigned_folder / package_name(version)
    sha3 = candidate_sha3(package, frozen)
    before = normalize_inventory(read_inventory())
    result = classify(version, frozen["size"], sha3, before, prior_attempt)
    pair = None
    if signed_folder is not None:
        require(result["status"] == "edge-pair-required" and callable(run), "edge-pair-not-admitted")
        pair = verify_pair(signed_folder, frozen, result["revision"], run=run,
                           expected_snap_id=before.snap_id)
    require(normalize_inventory(read_inventory()) == before, "edge-inventory-changed")
    require(candidate_sha3(package, frozen) == sha3, "edge-frozen-package-changed")
    unchanged_pointer("CFVigil")
    if pair is not None:
        for suffix, descriptor in (("snap", pair["snap"]), ("assert", pair["assertion"])):
            path = signed_folder / f"cfvigil_{result['revision']}.{suffix}"
            require(safe_file(path) == descriptor["size"] and digest(path) == descriptor["sha256"], "edge-pair-changed")
        result = result | {"status": "edge-pair-verified", "pair": pair}
    return {"version": version, "package": frozen, "snap_sha3_384": sha3,
            "signed_install_verified": False, **result}
