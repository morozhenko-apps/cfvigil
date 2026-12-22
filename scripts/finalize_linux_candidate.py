#!/usr/bin/env python3
"""Extend the unpublished Linux candidate inventory after verified extra packages."""
import argparse
import json
from pathlib import Path
import re
import tempfile

from linux_archive import MAX_DEB_BYTES, SEMVER, digest


def descriptor(output: Path, name: str) -> dict:
    path = output / name
    side = output / (name + ".sha256")
    if (path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_DEB_BYTES
            or side.is_symlink() or not side.is_file() or side.stat().st_size > 256):
        raise ValueError("Missing or invalid candidate file")
    sha = digest(path)
    if side.read_text(encoding="ascii") != f"{sha}  {name}\n":
        raise ValueError("Candidate checksum mismatch")
    return {"name": name, "sha256": sha, "size": path.stat().st_size}


def finalize(output: Path, version: str, commit: str) -> None:
    if not SEMVER.fullmatch(version) or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid candidate identity")
    if output.is_symlink() or not output.is_dir():
        raise ValueError("Invalid candidate directory")
    manifest = output / "candidate.json"
    if manifest.is_symlink() or not manifest.is_file() or not 0 < manifest.stat().st_size <= 8192:
        raise ValueError("Invalid candidate manifest")
    names = [f"cfvigil_{version}_amd64.deb", f"CFVigil-{version}-linux-x64.AppImage",
             f"CFVigil-{version}-linux-x64.tar.gz", f"cf-vigil-{version}-1.x86_64.rpm"]
    expected_paths = {"candidate.json"} | set(names) | {name + ".sha256" for name in names}
    if {p.name for p in output.iterdir()} != expected_paths:
        raise ValueError("Unexpected or incomplete candidate inventory")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    expected = {"schema": 1, "product": "CFVigil", "version": version,
                "platform": "linux-amd64", "release": False, "commit": commit,
                "files": [descriptor(output, name) for name in names[:2]]}
    if not isinstance(raw, dict) or raw != expected or raw.get("release") is not False:
        raise ValueError("Original candidate provenance differs")
    expected["files"].extend(descriptor(output, name) for name in names[2:])
    with tempfile.TemporaryDirectory(prefix=".candidate-", dir=output) as temp:
        staged = Path(temp) / "candidate.json"
        staged.write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
        staged.replace(manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    finalize(args.output, args.version, args.commit)
