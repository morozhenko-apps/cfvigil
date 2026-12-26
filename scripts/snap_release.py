#!/usr/bin/env python3
"""Freeze a verified stable-grade Snap for a protected release; no publication."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from r2_release import VERSION, COMMIT, digest, safe_file
from public_release_manifest import unique_pairs
from snap_candidate import verify

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "release/snap.json"


def require(condition, category):
    if not condition:
        raise ValueError(category)


def read_json(path, limit=65536):
    require(safe_file(path) <= limit, "snap-metadata-size")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)


def selected(path=CONFIG):
    value = read_json(path, 1024)
    require(type(value) is dict and set(value) == {"schema", "enabled"}
            and type(value["schema"]) is int and value["schema"] == 1
            and type(value["enabled"]) is bool, "snap-target-selection")
    return value["enabled"]


def package_name(version):
    require(isinstance(version, str) and VERSION.fullmatch(version), "snap-version")
    return f"cfvigil_{version}_amd64.snap"


def candidate_state(folder, version, commit):
    require(isinstance(commit, str) and COMMIT.fullmatch(commit), "snap-source")
    name = package_name(version)
    require(folder.is_dir() and not folder.is_symlink(), "snap-directory")
    package = folder / name
    return {"schema": 1, "product": "CFVigil", "version": version,
            "commit": commit, "platform": "linux-amd64", "format": "snap",
            "grade": "stable", "confinement": "strict", "signed": False,
            "files": [{"name": name, "size": safe_file(package), "sha256": digest(package)}]}


def seal(folder, project, version, commit):
    name = package_name(version)
    require(folder.is_dir() and not folder.is_symlink() and
            {path.name for path in folder.iterdir()} == {name}, "snap-package-inventory")
    require(verify(folder / name, project, "stable") == version, "snap-verify-version")
    state = candidate_state(folder, version, commit)
    with (folder / (name + ".sha256")).open("x", encoding="ascii") as stream:
        stream.write(f"{state['files'][0]['sha256']}  {name}\n")
    with (folder / "candidate.json").open("x", encoding="utf-8") as stream:
        json.dump(state, stream, sort_keys=True)
    snapshot(folder, version, commit)


def snapshot(folder, version, commit):
    name = package_name(version)
    expected = {name, name + ".sha256", "candidate.json"}
    require(folder.is_dir() and not folder.is_symlink() and
            {path.name for path in folder.iterdir()} == expected, "snap-artifact-inventory")
    state = candidate_state(folder, version, commit)
    actual = read_json(folder / "candidate.json")
    require(actual == state and type(actual.get("schema")) is int
            and actual.get("signed") is False and type(actual["files"][0]["size"]) is int,
            "snap-candidate-provenance")
    sidecar = folder / (name + ".sha256")
    require(safe_file(sidecar) <= 1024 and sidecar.read_text(encoding="ascii") ==
            f"{state['files'][0]['sha256']}  {name}\n", "snap-checksum-sidecar")
    return {"snap/" + file.name: {"size": safe_file(file), "sha256": digest(file)}
            for file in sorted(folder.iterdir())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("selected")
    packing = sub.add_parser("seal")
    packing.add_argument("--folder", type=Path, required=True)
    packing.add_argument("--project", type=Path, required=True)
    packing.add_argument("--version", required=True)
    packing.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        if args.operation == "selected":
            print("true" if selected() else "false")
        else:
            require(selected(), "snap-target-disabled")
            seal(args.folder, args.project, args.version, args.commit)
    except (ValueError, KeyError, TypeError, OSError):
        parser.exit(2, "Protected Snap preparation refused.\n")


if __name__ == "__main__":
    main()
