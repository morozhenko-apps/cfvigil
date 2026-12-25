"""Offline material preparation for COPR and OBS, not a store writer.

The caller supplies a frozen common manifest and an already accepted TAR.GZ
candidate. This module does not fetch manifests, activate optional formats,
submit builds, sign packages, or claim that a candidate is public.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import re
import tarfile

from public_release_manifest import BASE, MAX_BYTES, parse, registry
from linux_package_conformance import (MAX_APPSTREAM_BYTES, add_appstream_spec, appstream_path, verify_appstream)

PROFILES = {
    "RepoTicker": ("repoticker", "repoticker_version", "repoticker",
                   "repoticker.desktop",
                   "d0c84ff1e1fb960eb3abd358e65046f93d650943aaa62b79724da4f686da3b65"),
    "CFVigil": ("cf-vigil", "cfvigil_version", "CFVigil",
                "CFVigil.desktop",
                "76ab9f1b8a17b74f7c1fadf85080c64ca1a5f6a997f513b91d3bd5c0b8d80357"),
}
CHANNELS = {"copr": "1.copr%{?dist}", "obs": "1.obs%{?dist}"}
MAX_SPEC = 16 * 1024
MAX_ARCHIVE = 350 * 1024 * 1024


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_bounded(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("Invalid input file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("Input file exceeded limit")
    return data


def archive_inventory(path: Path, product: str, version: str) -> bool:
    package, _, appdir, desktop, _ = PROFILES[product]
    binary = "cfvigil" if package == "cf-vigil" else package
    root = f"{product}-{version}-linux-x64/"
    expected = {
        f"usr/bin/{binary}": 0o755,
        f"usr/lib/{appdir}/gstreamer-1.0/libgsttauriasset.so": 0o644,
        f"usr/share/applications/{desktop}": 0o644,
        f"usr/share/icons/hicolor/256x256/apps/{binary}.png": 0o644,
        f"run-{binary}": 0o755,
        "README.txt": 0o644, "LICENSE": 0o644, "NOTICE": 0o644,
    }
    legacy = set(expected)
    metadata = appstream_path(product)
    expected[metadata] = 0o644
    seen = set()
    total = 0
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if not member.name.startswith(root):
                raise ValueError("Invalid archive root")
            name = member.name[len(root):]
            if (name not in expected or name in seen or not member.isfile()
                    or member.mode != expected[name] or member.size <= 0
                    or member.size > MAX_ARCHIVE - total):
                raise ValueError("Invalid archive member")
            seen.add(name)
            total += member.size
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("Missing archive bytes")
            with stream:
                if name == metadata:
                    if member.size > MAX_APPSTREAM_BYTES:
                        raise ValueError("Oversized AppStream metadata")
                    data = stream.read(member.size + 1)
                    if len(data) != member.size:
                        raise ValueError("Truncated AppStream metadata")
                    verify_appstream(data, product)
                    continue
                prefix = stream.read(min(64, member.size))
                if name.startswith("usr/bin/") or name.endswith(".so"):
                    if len(prefix) < 64 or prefix[:6] != b"\x7fELF\x02\x01" or prefix[18:20] != b"\x3e\x00":
                        raise ValueError("Wrong executable architecture")
                if name.endswith(".png") and not prefix.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("Invalid icon")
                remaining = member.size - len(prefix)
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError("Truncated archive member")
                    remaining -= len(chunk)
    if seen not in (legacy, set(expected)):
        raise ValueError("Incomplete archive")
    return metadata in seen


def verify_source(product: str, version: str, archive: Path, item: dict) -> bool:
    name = f"{product}-{version}-linux-x64.tar.gz"
    if (archive.name != name or archive.is_symlink() or not archive.is_file()
            or archive.stat().st_size != item["size"] or digest(archive) != item["sha256"]):
        raise ValueError("Archive differs from frozen identity")
    have_metadata = archive_inventory(archive, product, version)
    if digest(archive) != item["sha256"]:
        raise ValueError("Archive changed during validation")
    return have_metadata


def manifest_source(product: str, frozen_manifest: bytes, archive: Path) -> tuple[str, str, dict, bool]:
    value = parse(frozen_manifest, product)
    items = [item for item in value["files"]
             if (item["platform"], item["arch"], item["flavor"], item["format"])
             == ("linux", "x64", "desktop", "tar.gz")]
    if len(items) != 1:
        raise ValueError("Frozen manifest has no TAR.GZ input")
    have_metadata = verify_source(product, value["version"], archive, items[0])
    return value["version"], value["commit"], items[0], have_metadata


def candidate_source(product: str, version: str, commit: str,
                     archive: Path) -> tuple[str, str, dict, bool]:
    """Bind the existing Linux-only candidate sidecar; no public pointer."""
    if product not in PROFILES or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid candidate product or source SHA")
    _, optional, limit = registry(product, version, None)
    canonical = optional[("linux", "x64", "desktop", "tar.gz")]
    name = canonical.rsplit("/", 1)[-1]
    if (archive.name != name or archive.is_symlink() or not archive.is_file()
            or not 0 < archive.stat().st_size <= limit):
        raise ValueError("Invalid candidate archive")
    side = read_bounded(archive.with_name(name + ".sha256"), 256)
    sha = side[:64].decode("ascii")
    if not re.fullmatch(r"[a-f0-9]{64}", sha) or side != f"{sha}  {name}\n".encode("ascii"):
        raise ValueError("Invalid candidate checksum sidecar")
    item = dict(platform="linux", arch="x64", flavor="desktop", format="tar.gz",
                url=BASE + product + "/" + canonical, sha256=sha, size=archive.stat().st_size)
    have_metadata = verify_source(product, version, archive, item)
    return version, commit, item, have_metadata


def prepare(product: str, channel: str, frozen_manifest: bytes,
            archive: Path, template: bytes) -> tuple[bytes, dict]:
    if product not in PROFILES or channel not in CHANNELS:
        raise ValueError("Unsupported product/channel")
    version, commit, item, have_metadata = manifest_source(product, frozen_manifest, archive)
    return render(product, channel, version, commit, item, template, "manifest_input", have_metadata)


def prepare_candidate(product: str, channel: str, version: str, commit: str,
                      archive: Path, template: bytes) -> tuple[bytes, dict]:
    if product not in PROFILES or channel not in CHANNELS:
        raise ValueError("Unsupported product/channel")
    version, commit, item, have_metadata = candidate_source(product, version, commit, archive)
    return render(product, channel, version, commit, item, template, "unpublished_candidate", have_metadata)


def render(product: str, channel: str, version: str, commit: str,
           item: dict, template: bytes, source_authority: str, have_metadata: bool) -> tuple[bytes, dict]:
    package, macro, _, _, template_sha = PROFILES[product]
    if not 0 < len(template) <= MAX_SPEC or hashlib.sha256(template).hexdigest() != template_sha:
        raise ValueError("Unreviewed RPM spec template")
    name = f"{product}-{version}-linux-x64.tar.gz"
    spec = template.decode("utf-8")
    if have_metadata:
        spec = add_appstream_spec(spec, product)
    fields = {
        f"Name: {package}\n": f"Name: {package}\n",
        f"Version: %{{{macro}}}\n": f"Version: {version}\n",
        "Release: 1\n": f"Release: {CHANNELS[channel]}\n",
        f"Source0: {product}-%{{version}}-linux-x64.tar.gz\n":
            f"Source0: {name}\nBuildRequires: coreutils\n",
        "%prep\n": f'%prep\necho "{item["sha256"]}  %{{SOURCE0}}" | sha256sum --check --status\n',
    }
    for old, new in fields.items():
        if spec.count(old) != 1:
            raise ValueError("Unexpected spec template field")
        spec = spec.replace(old, new)
    # Provider-assigned release metadata and signatures are independent; do
    # not treat a rendered recipe or a later build as direct artifact bytes.
    header = (
        f"# Offline {channel.upper()} recipe; source revision {commit}\n"
        f"# Source: https://github.com/morozhenko-apps/{product.lower()}/tree/{commit}\n"
        "# Input archive must accompany this spec. No publication is implied.\n"
    )
    rendered = (header + spec).encode("utf-8")
    receipt = {
        "schema": 1, "state": "prepared_not_submitted", "channel": channel,
        "product": product, "version": version, "commit": commit, "source_authority": source_authority,
        "source": item, "template_sha256": template_sha,
        "spec_sha256": hashlib.sha256(rendered).hexdigest(),
        "package": package, "requested_release": CHANNELS[channel],
    }
    return rendered, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", choices=PROFILES, required=True)
    parser.add_argument("--channel", choices=CHANNELS, required=True)
    authority = parser.add_mutually_exclusive_group(required=True)
    authority.add_argument("--manifest", type=Path)
    authority.add_argument("--candidate-version")
    parser.add_argument("--candidate-commit")
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if not args.output.is_dir() or args.output.is_symlink():
            raise ValueError("Output must be an existing real directory")
        template = read_bounded(args.template, MAX_SPEC)
        if args.manifest is not None:
            if args.candidate_commit is not None:
                raise ValueError("Manifest and candidate authority are mutually exclusive")
            data, receipt = prepare(args.product, args.channel, read_bounded(args.manifest, MAX_BYTES),
                                    args.archive, template)
        else:
            if args.candidate_commit is None:
                raise ValueError("Candidate source SHA is required")
            data, receipt = prepare_candidate(args.product, args.channel, args.candidate_version,
                                              args.candidate_commit, args.archive, template)
        spec = args.output / f"{receipt['package']}.spec"
        report = args.output / f"{receipt['package']}.{args.channel}.json"
        if spec.exists() or spec.is_symlink() or report.exists() or report.is_symlink():
            raise ValueError("Refusing to overwrite recipe or receipt")
        with tempfile.TemporaryDirectory(prefix=".channel-recipe-", dir=args.output) as directory:
            staged_spec, staged_report = Path(directory) / spec.name, Path(directory) / report.name
            staged_spec.write_bytes(data)
            staged_report.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            staged_spec.chmod(0o644)
            staged_report.chmod(0o644)
            spec.hardlink_to(staged_spec)
            try:
                report.hardlink_to(staged_report)
            except BaseException:
                spec.unlink()
                raise
        print(spec.name)
    except (ValueError, OSError, tarfile.TarError) as error:
        parser.exit(1, f"RPM channel recipe refused: {error}\n")


if __name__ == "__main__":
    main()
