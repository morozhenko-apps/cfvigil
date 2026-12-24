#!/usr/bin/env python3
"""Read exact native AppStream metadata in immutable candidate bundles."""
import argparse
from pathlib import Path
import subprocess
from xml.etree import ElementTree

from linux_archive import METADATA_SOURCE, SEMVER, read_payload, verify_input
from linux_package_conformance import verify_appimage_metadata, verify_appstream


def verify(output: Path, version: str) -> None:
    if not SEMVER.fullmatch(version) or not output.is_dir() or output.is_symlink():
        raise ValueError("Invalid candidate metadata inputs")
    metadata = METADATA_SOURCE.read_bytes()
    verify_appstream(metadata, "CFVigil")
    releases = ElementTree.fromstring(metadata).findall("releases/release")
    if not releases or releases[0].get("version") != version:
        raise ValueError("AppStream release version differs from candidate")
    subprocess.run(["appstreamcli", "validate", "--no-net", "--strict", "--pedantic", str(METADATA_SOURCE)], check=True)
    deb = output / f"cfvigil_{version}_amd64.deb"
    verify_input(deb, version)
    read_payload(deb)
    verify_appimage_metadata(output / f"CFVigil-{version}-linux-x64.AppImage", "CFVigil", metadata)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    verify(args.output, args.version)
