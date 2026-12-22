#!/usr/bin/env python3
"""Build a reproducible unpublished Linux archive from a verified DEB payload."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

SEMVER = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")

def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

PLUGIN_PATH = "usr/lib/CFVigil/gstreamer-1.0/libgsttauriasset.so"
PAYLOAD = {
    "usr/bin/cfvigil": 0o755,
    PLUGIN_PATH: 0o644,
    "usr/share/applications/CFVigil.desktop": 0o644,
    "usr/share/icons/hicolor/256x256/apps/cfvigil.png": 0o644,
}
DIRECTORIES = {str(parent) for name in PAYLOAD for parent in Path(name).parents if str(parent) != "."}
MAX_DEB_BYTES = 350 * 1024 * 1024
MAX_PAYLOAD_BYTES = 350 * 1024 * 1024
REQUIRED_DEPS = ("libgtk-layer-shell0", "libayatana-appindicator3-1", "libwebkit2gtk-4.1-0", "libgtk-3-0")
LAUNCHER = b'''#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
GST_PLUGIN_PATH_1_0="$ROOT/usr/lib/CFVigil/gstreamer-1.0${GST_PLUGIN_PATH_1_0:+:$GST_PLUGIN_PATH_1_0}"
export GST_PLUGIN_PATH_1_0
exec "$ROOT/usr/bin/cfvigil" "$@"
'''


def verify_input(deb: Path, version: str) -> tuple[str, str]:
    if not SEMVER.fullmatch(version) or deb.name != f"cfvigil_{version}_amd64.deb":
        raise ValueError("Unexpected DEB name or version")
    sidecar = deb.with_name(deb.name + ".sha256")
    if (deb.is_symlink() or not deb.is_file() or not 0 < deb.stat().st_size <= MAX_DEB_BYTES
            or sidecar.is_symlink() or not sidecar.is_file() or sidecar.stat().st_size > 256):
        raise ValueError("Missing or invalid DEB/checksum")
    sha = digest(deb)
    if sidecar.read_text(encoding="ascii") != f"{sha}  {deb.name}\n":
        raise ValueError("DEB checksum mismatch")
    for key, expected in (("Package", "cf-vigil"), ("Version", version), ("Architecture", "amd64")):
        value = subprocess.check_output(["dpkg-deb", "-f", str(deb), key], text=True).strip()
        if value != expected:
            raise ValueError(f"Unexpected DEB {key}")
    deps = subprocess.check_output(["dpkg-deb", "-f", str(deb), "Depends"], text=True).strip()
    if (not deps or len(deps) > 1024 or any(ord(char) < 32 or ord(char) > 126 for char in deps)
            or any(not re.search(r"(?:^|,\s*)" + re.escape(dep) + r"(?:\s*\([^)]*\))?(?:\s*,|$)", deps)
                   for dep in REQUIRED_DEPS)):
        raise ValueError("Unexpected DEB runtime dependencies")
    return deps, sha


def read_payload(deb: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    # Do not extract untrusted paths or execute any package content.
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(deb)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            assert process.stdout is not None
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                for member in archive:
                    name = member.name.removeprefix("./").rstrip("/")
                    if name in seen or len(seen) > 64:
                        raise ValueError("Duplicate or excessive DEB members")
                    seen.add(name)
                    if member.isdir() and name in DIRECTORIES | {".", ""} and member.size == 0:
                        continue
                    if (name not in PAYLOAD or not member.isfile() or member.mode & 0o7000
                            or member.size <= 0 or member.size > MAX_PAYLOAD_BYTES - total):
                        raise ValueError("Unsafe or unexpected DEB payload member (path, type, mode or size)")
                    if bool(member.mode & 0o111) != bool(PAYLOAD[name] & 0o111):
                        raise ValueError("Unexpected executable mode")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ValueError("Missing payload bytes")
                    with stream:
                        data = stream.read(member.size + 1)
                    if len(data) != member.size:
                        raise ValueError("Truncated DEB payload")
                    total += len(data)
                    files[name] = data
            # Drain the bounded archive output after end-of-archive framing.
            if process.stdout.read(10241).strip(b"\0") or process.stdout.read(1):
                raise ValueError("Unexpected trailing DEB data")
        except BaseException:
            process.kill()
            raise
        if process.wait() != 0:
            raise ValueError("DEB extraction failed")
    if files.keys() != PAYLOAD.keys():
        raise ValueError("Incomplete DEB payload")
    for name in ("usr/bin/cfvigil", PLUGIN_PATH):
        data = files[name]
        if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\x3e\x00":
            raise ValueError("Non-amd64 ELF payload")
    if files[PLUGIN_PATH][16:18] != b"\x03\x00":
        raise ValueError("Tauri asset plugin is not an ELF shared object")
    desktop = files["usr/share/applications/CFVigil.desktop"].decode("utf-8").splitlines()
    if [line for line in desktop if line.startswith("Name=")] != ["Name=CFVigil"] or [line for line in desktop if line.startswith("Icon=")] != ["Icon=cfvigil"] or [line for line in desktop if line.startswith("Exec=")] not in (
        ["Exec=cfvigil"], ["Exec=/usr/bin/cfvigil"]
    ):
        raise ValueError("Unexpected desktop launcher")
    if not files["usr/share/icons/hicolor/256x256/apps/cfvigil.png"].startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid icon payload")
    return files


def build(deb: Path, version: str, output: Path, license_file: Path) -> Path:
    deps, expected_sha = verify_input(deb, version)
    files = read_payload(deb)
    if digest(deb) != expected_sha:
        raise ValueError("DEB changed while reading payload")
    root = f"CFVigil-{version}-linux-x64"
    if not output.is_dir() or output.is_symlink():
        raise ValueError("Output must be an existing real directory")
    dest = output / (root + ".tar.gz")
    side = dest.with_name(dest.name + ".sha256")
    if dest.exists() or dest.is_symlink() or side.exists() or side.is_symlink():
        raise ValueError("Refusing to overwrite archive or checksum")
    license_bytes = license_file.read_bytes()
    if not 0 < len(license_bytes) <= 64 * 1024:
        raise ValueError("Invalid license")
    readme = (f"CFVigil {version} Linux amd64 archive\n\n"
              f"Requires compatible system runtime libraries: {deps}.\n"
              "Extract and run ./run-cfvigil from the archive directory. Close any existing instance first.\n"
              "No system package is installed. The usr tree supports downstream package recipes.\n"
              "User settings are shared with the installed application; removal of this archive does not remove them.\n").encode("utf-8")
    notice_bytes = license_file.with_name("NOTICE").read_bytes()
    if not 0 < len(notice_bytes) <= 64 * 1024:
        raise ValueError("Invalid notice")
    entries = {name: (data, PAYLOAD[name]) for name, data in files.items()}
    entries.update({"LICENSE": (license_bytes, 0o644), "NOTICE": (notice_bytes, 0o644), "README.txt": (readme, 0o644), "run-cfvigil": (LAUNCHER, 0o755)})
    with tempfile.TemporaryDirectory(prefix=".archive-", dir=output) as temp:
        staged = Path(temp) / dest.name
        with staged.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
                for name, (data, mode) in sorted(entries.items()):
                    info = tarfile.TarInfo(f"{root}/{name}")
                    info.size, info.mode, info.mtime, info.uid, info.gid = len(data), mode, 0, 0, 0
                    archive.addfile(info, io.BytesIO(data))
        staged_side = Path(temp) / side.name
        staged_side.write_text(f"{digest(staged)}  {dest.name}\n", encoding="ascii")
        # Exclusive, same-filesystem links avoid replacing any existing output.
        dest.hardlink_to(staged)
        try:
            side.hardlink_to(staged_side)
        except BaseException:
            dest.unlink()
            raise
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deb", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = build(args.deb, args.version, args.output, Path(__file__).resolve().parents[1] / "LICENSE")
        print(result.name)
    except (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"Linux archive refused: {error}\n")


if __name__ == "__main__":
    main()
