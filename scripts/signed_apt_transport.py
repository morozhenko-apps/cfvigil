#!/usr/bin/env python3
"""Freeze public signed APT metadata without transferring another DEB or key material."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from r2_release import VERSION, digest, safe_file, apt_files
from release_transport import SHA

FILES = ("InRelease", "Packages", "Packages.gz", "cfvigil-archive-keyring.gpg")
MAX_METADATA = 1024 * 1024


def snapshot_digest(root):
    if root.is_symlink() or not root.is_dir() or {p.name for p in root.iterdir()} != set(FILES):
        raise ValueError("Unexpected signed APT transport files")
    rows = {}
    for name in FILES:
        path = root / name
        size = safe_file(path)
        if size > MAX_METADATA:
            raise ValueError("Oversized signed APT metadata")
        rows[name] = {"size": size, "sha256": digest(path)}
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def freeze(apt, release, version, output):
    if not VERSION.fullmatch(version):
        raise ValueError("Invalid version")
    deb = release / "linux" / f"cfvigil_{version}_amd64.deb"
    apt_files(apt, deb, version)
    output.mkdir(mode=0o700)
    for name in FILES:
        shutil.copyfile(apt / name, output / name)
    return snapshot_digest(output)


def restore(snapshot, release, version, expected, output):
    if not VERSION.fullmatch(version) or not SHA.fullmatch(expected) or snapshot_digest(snapshot) != expected:
        raise ValueError("Frozen signed APT metadata mismatch")
    deb = release / "linux" / f"cfvigil_{version}_amd64.deb"
    safe_file(deb)
    output.mkdir(mode=0o700)
    for name in FILES:
        shutil.copyfile(snapshot / name, output / name)
    shutil.copyfile(deb, output / deb.name)
    apt_files(output, deb, version)
    if snapshot_digest(snapshot) != expected:
        raise ValueError("Signed APT transport changed during restoration")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("freeze", "restore"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--apt", required=True, type=Path)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--sha")
    args = parser.parse_args()
    try:
        if args.command == "freeze":
            print("sha256=" + freeze(args.apt, args.release, args.version, args.snapshot))
        else:
            restore(args.snapshot, args.release, args.version, args.sha, args.apt)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        parser.exit(2, "CFVigil signed APT transport verification failed.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
