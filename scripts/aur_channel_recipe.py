"""Offline AUR -bin recipe preparation for accepted desktop TAR.GZ inputs.

No AUR account access, network requests, .SRCINFO fabrication, or publication.
The caller must verify package-name availability and the live immutable source
before any separately authorized submission.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import tarfile

from public_release_manifest import MAX_BYTES
from linux_package_conformance import appstream_path
from rpm_channel_recipe import candidate_source, manifest_source, read_bounded

# These names were checked against the public Arch x86_64 package index.
# Provider-side dependency resolution and native installation remain required.
PROFILES = {
    "RepoTicker": {
        "binary": "repoticker", "appdir": "repoticker",
        "desktop": "repoticker.desktop",
        "description": "Lightweight Git and GitHub Actions tray companion",
        "depends": ("gtk3", "gtk-layer-shell", "libayatana-appindicator",
                    "webkit2gtk-4.1", "gstreamer", "gst-plugins-base", "git"),
    },
    "CFVigil": {
        "binary": "cfvigil", "appdir": "CFVigil",
        "desktop": "CFVigil.desktop",
        "description": "Cloudflare deployment and incident monitoring",
        "depends": ("gtk3", "gtk-layer-shell", "libayatana-appindicator",
                    "webkit2gtk-4.1", "gstreamer", "gst-plugins-base"),
    },
}


def prepare(product: str, frozen_manifest: bytes, archive: Path) -> tuple[bytes, dict]:
    if product not in PROFILES:
        raise ValueError("Unsupported AUR product")
    version, commit, item, have_metadata = manifest_source(product, frozen_manifest, archive)
    return render(product, version, commit, item, "manifest_input", have_metadata)


def prepare_candidate(product: str, version: str, commit: str, archive: Path) -> tuple[bytes, dict]:
    if product not in PROFILES:
        raise ValueError("Unsupported AUR product")
    version, commit, item, have_metadata = candidate_source(product, version, commit, archive)
    return render(product, version, commit, item, "unpublished_candidate", have_metadata)


def render(product: str, version: str, commit: str, item: dict,
           source_authority: str, have_metadata: bool) -> tuple[bytes, dict]:
    profile = PROFILES[product]
    binary, appdir, desktop = (profile[k] for k in ("binary", "appdir", "desktop"))
    root = f"{product}-{version}-linux-x64"
    deps = " ".join(f"'{dependency}'" for dependency in profile["depends"])
    metadata = appstream_path(product)
    metadata_install = f'  install -Dm644 {metadata} "$pkgdir/{metadata}"\n' if have_metadata else ""
    # All interpolated values are either fixed reviewed product constants or
    # strictly validated canonical manifest fields. No external shell text is
    # accepted. Actual maintainer identification remains an owner decision.
    recipe = f"""# Prepared candidate, not an AUR submission.
# Owner must add verified public maintainer identification before submission.
# Upstream revision: {commit}
pkgname={binary}-bin
pkgver={version}
pkgrel=1
pkgdesc='{profile['description']}'
arch=('x86_64')
url='https://morozhenko.com/en/{binary}/'
license=('Apache-2.0')
depends=({deps})
provides=('{binary}')
conflicts=('{binary}')
options=('!strip' '!debug')
source=('{item['url']}')
sha256sums=('{item['sha256']}')

package() {{
  cd "$srcdir/{root}"
  install -Dm755 usr/bin/{binary} "$pkgdir/usr/bin/{binary}"
  install -Dm644 usr/lib/{appdir}/gstreamer-1.0/libgsttauriasset.so "$pkgdir/usr/lib/{appdir}/gstreamer-1.0/libgsttauriasset.so"
  install -Dm644 usr/share/applications/{desktop} "$pkgdir/usr/share/applications/{desktop}"
  install -Dm644 usr/share/icons/hicolor/256x256/apps/{binary}.png "$pkgdir/usr/share/icons/hicolor/256x256/apps/{binary}.png"
{metadata_install}  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 NOTICE "$pkgdir/usr/share/licenses/$pkgname/NOTICE"
}}
""".encode("utf-8")
    receipt = {
        "schema": 1, "state": "prepared_not_submitted", "channel": "aur",
        "product": product, "version": version, "commit": commit, "source_authority": source_authority,
        "source": item, "pkgname": f"{binary}-bin",
        "recipe_sha256": hashlib.sha256(recipe).hexdigest(),
        "next": "verify maintainer, name availability, public source and native makepkg/SRCINFO/install",
    }
    return recipe, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", choices=PROFILES, required=True)
    authority = parser.add_mutually_exclusive_group(required=True)
    authority.add_argument("--manifest", type=Path)
    authority.add_argument("--candidate-version")
    parser.add_argument("--candidate-commit")
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if not args.output.is_dir() or args.output.is_symlink():
            raise ValueError("Output must be an existing real directory")
        if args.manifest is not None:
            if args.candidate_commit is not None:
                raise ValueError("Manifest and candidate authority are mutually exclusive")
            recipe, receipt = prepare(args.product, read_bounded(args.manifest, MAX_BYTES), args.archive)
        else:
            if args.candidate_commit is None:
                raise ValueError("Candidate source SHA is required")
            recipe, receipt = prepare_candidate(args.product, args.candidate_version,
                                                args.candidate_commit, args.archive)
        pkgbuild = args.output / "PKGBUILD"
        report = args.output / "aur-preparation.json"
        if pkgbuild.exists() or pkgbuild.is_symlink() or report.exists() or report.is_symlink():
            raise ValueError("Refusing to overwrite recipe or receipt")
        with tempfile.TemporaryDirectory(prefix=".aur-recipe-", dir=args.output) as directory:
            staged_pkgbuild = Path(directory) / pkgbuild.name
            staged_report = Path(directory) / report.name
            staged_pkgbuild.write_bytes(recipe)
            staged_report.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            staged_pkgbuild.chmod(0o644)
            staged_report.chmod(0o644)
            pkgbuild.hardlink_to(staged_pkgbuild)
            try:
                report.hardlink_to(staged_report)
            except BaseException:
                pkgbuild.unlink()
                raise
        print(pkgbuild.name)
    except (ValueError, OSError, tarfile.TarError) as error:
        parser.exit(1, f"AUR recipe refused: {error}\n")


if __name__ == "__main__":
    main()
