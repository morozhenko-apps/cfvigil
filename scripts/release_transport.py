#!/usr/bin/env python3
"""Freeze both required CFVigil candidate archives and version-bound notes."""
import argparse
import json
from pathlib import Path
import re
import unicodedata

from r2_release import VERSION, COMMIT, digest, platform_files, safe_file
from snap_release import snapshot as snap_snapshot

ID = re.compile(r"[1-9][0-9]{0,19}\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
PLATFORMS = ("linux", "windows")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def read_json(path, limit=65536):
    if safe_file(path) > limit:
        raise ValueError("Oversized metadata")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def notes_for(path, version):
    data = read_json(path, 8192)
    if not VERSION.fullmatch(version) or not isinstance(data, dict) or set(data) != {"version", "notes"} or data["version"] != version:
        raise ValueError("Release notes version mismatch")
    note = data["notes"]
    if not isinstance(note, str) or not 1 <= len(note) <= 500 or note.strip() != note:
        raise ValueError("Expected 1–500 Unicode characters without outer whitespace")
    if any(unicodedata.category(char) in {"Cc", "Cs"} and char != "\n" for char in note):
        raise ValueError("Invalid release note characters")
    return {"en": note}


def frozen(release, notes, version, revision, run_id, linux_id, windows_id, snap_enabled=None, snap_id=""):
    if (snap_enabled is not None and type(snap_enabled) is not bool) or (snap_enabled is not True and snap_id):
        raise ValueError("Invalid Snap release selection")
    if not VERSION.fullmatch(version) or not COMMIT.fullmatch(revision):
        raise ValueError("Invalid release source identity")
    ids = {"linux": linux_id, "windows": windows_id}
    if snap_enabled:
        ids["snap"] = snap_id
    if not all(isinstance(value, str) and ID.fullmatch(value) for value in (run_id, *ids.values())) or len(set(ids.values())) != len(ids):
        raise ValueError("Invalid release artifact identities")
    if release.is_symlink() or not release.is_dir() or {p.name for p in release.iterdir()} != set(ids):
        raise ValueError("Unexpected release platform directories")
    platforms = {}
    for platform in PLATFORMS:
        candidate = release / platform / "candidate.json"
        read_json(candidate)
        files = platform_files(release, platform, version, revision)
        files[platform + "/candidate.json"] = candidate
        platforms[platform] = {
            "artifact_id": ids[platform], "verified": True,
            "files": {name: {"size": safe_file(path), "sha256": digest(path)}
                      for name, path in sorted(files.items())},
        }
    if snap_enabled:
        platforms["snap"] = {"artifact_id": snap_id, "verified": True,
                             "files": snap_snapshot(release / "snap", version, revision)}
    return {
        "schema": 1, "product": "CFVigil", "tag": "v" + version, "version": version,
        "source_revision": revision, "run_id": run_id,
        "selected_targets": list(ids), "disabled_targets": ["snap"] if snap_enabled is False else [],
        "platforms": platforms, "notes": notes_for(notes, version),
        "destinations": {
            name: {"artifact_delivery": "pending", "metadata_delivery": "pending",
                   "baseline": None, "visibility": "unknown"}
            for name in ("r2", "github-release", "snap-store") if name != "snap-store" or snap_enabled
        },
    }


def write_manifest(path, state):
    with path.open("x", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, sort_keys=True)


def verify_manifest(path, expected_sha, state):
    if not SHA.fullmatch(expected_sha) or digest(path) != expected_sha or read_json(path) != state:
        raise ValueError("Frozen release manifest differs from exact candidate inputs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("notes", "create", "verify"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--notes", type=Path, default=Path("release/notes.json"))
    parser.add_argument("--release", type=Path)
    parser.add_argument("--revision")
    parser.add_argument("--run-id")
    parser.add_argument("--linux-id")
    parser.add_argument("--windows-id")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--sha")
    parser.add_argument("--snap-enabled", choices=("true", "false"))
    parser.add_argument("--snap-id", default="")
    args = parser.parse_args()
    try:
        if args.command == "notes":
            notes_for(args.notes, args.version)
            return 0
        state = frozen(args.release, args.notes, args.version, args.revision, args.run_id,
                       args.linux_id, args.windows_id,
                       None if args.snap_enabled is None else args.snap_enabled == "true", args.snap_id)
        if args.command == "create":
            write_manifest(args.manifest, state)
        else:
            verify_manifest(args.manifest, args.sha, state)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        parser.exit(2, "CFVigil release transport verification failed.\n")
    print("CFVigil release transport verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
