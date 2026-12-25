#!/usr/bin/env python3
"""Export generic reverse-DNS desktop metadata, separately from native bundles."""
from __future__ import annotations

import argparse
import json
import struct
import tomllib
from pathlib import Path
from xml.etree import ElementTree

from linux_package_conformance import APPSTREAM_PROFILES, verify_appstream

ROOT = Path(__file__).resolve().parents[1]
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def desktop_metadata(root: Path) -> dict[str, bytes]:
    """Project reviewed source assets into a coherent, uninstalled metadata tree."""
    native = root / "apps/desktop/src-tauri"
    config = json.loads((native / "tauri.conf.json").read_text(encoding="utf-8"))
    package = tomllib.loads((native / "Cargo.toml").read_text(encoding="utf-8"))["package"]
    product = config["productName"]
    if product not in APPSTREAM_PROFILES:
        raise ValueError("Unsupported desktop metadata product")
    component, legacy_desktop, binary = APPSTREAM_PROFILES[product]
    if (config["identifier"] != component or package["name"] != binary
            or config.get("mainBinaryName", binary) != binary
            or package["version"] != config["version"] or package["license"] != "Apache-2.0"):
        raise ValueError("Source desktop identity or version differs")

    metadata = (native / "metainfo" / f"{component}.metainfo.xml").read_bytes()
    verify_appstream(metadata, product)
    document = ElementTree.fromstring(metadata)
    if document.findtext("name") != product:
        raise ValueError("AppStream product name differs")
    releases = document.findall("releases/release")
    if not releases or releases[0].get("version") != config["version"]:
        raise ValueError("AppStream release does not match source version")
    summary = document.findtext("summary")
    if not summary or any(ord(char) < 32 for char in summary) or "\\" in summary:
        raise ValueError("Invalid desktop summary")

    # Preserve the reviewed description, notices and release entries byte for byte.
    old = f'<launchable type="desktop-id">{legacy_desktop}</launchable>'.encode()
    new = f'<launchable type="desktop-id">{component}.desktop</launchable>'.encode()
    if metadata.count(old) != 1:
        raise ValueError("Unexpected source launchable formatting")
    desktop = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={product}\n"
        f"Comment={summary}\n"
        f"Exec={binary}\n"
        f"Icon={component}\n"
        "Terminal=false\n"
        "Categories=Development;Utility;\n"
    ).encode()
    files = {
        f"usr/share/applications/{component}.desktop": desktop,
        f"usr/share/metainfo/{component}.metainfo.xml": metadata.replace(old, new),
    }
    for size in ICON_SIZES:
        icon = (native / "icons" / f"icon-{size}.png").read_bytes()
        if (len(icon) < 24 or icon[:8] != b"\x89PNG\r\n\x1a\n"
                or icon[8:16] != b"\x00\x00\x00\x0dIHDR"
                or struct.unpack_from(">II", icon, 16) != (size, size)):
            raise ValueError(f"Invalid source icon dimensions: {size}")
        files[f"usr/share/icons/hicolor/{size}x{size}/apps/{component}.png"] = icon
    return files


def export_metadata(destination: Path, root: Path = ROOT) -> None:
    """Write only into a new caller-selected staging directory; never install files."""
    files = desktop_metadata(root)
    destination.mkdir()
    for name, data in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New staging directory")
    args = parser.parse_args()
    try:
        export_metadata(args.output)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Desktop metadata export refused: {error}\n")


if __name__ == "__main__":
    main()
