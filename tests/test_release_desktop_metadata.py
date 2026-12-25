"""Exercise the actual optional generic metadata export without package mutation."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import export_desktop_metadata as subject
from linux_package_conformance import APPSTREAM_PROFILES


class DesktopMetadataContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.native = ROOT / "apps/desktop/src-tauri"
        self.config = json.loads((self.native / "tauri.conf.json").read_text())
        self.product = self.config["productName"]
        self.component, self.legacy_desktop, self.binary = APPSTREAM_PROFILES[self.product]

    def test_cli_exports_exact_identity_icons_and_version_from_source(self):
        out = self.workspace / "metadata"
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/export_desktop_metadata.py"), "--output", str(out)],
            check=True,
        )
        expected = subject.desktop_metadata(ROOT)
        actual = {str(path.relative_to(out)): path.read_bytes()
                  for path in out.rglob("*") if path.is_file()}
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 2 + len(subject.ICON_SIZES))
        desktop = actual[f"usr/share/applications/{self.component}.desktop"].decode()
        self.assertIn(f"Exec={self.binary}\n", desktop)
        self.assertIn(f"Icon={self.component}\n", desktop)
        self.assertIn(f"Name={self.product}\n", desktop)
        path = f"usr/share/metainfo/{self.component}.metainfo.xml"
        source = (self.native / "metainfo" / f"{self.component}.metainfo.xml").read_bytes()
        legacy = f'<launchable type="desktop-id">{self.legacy_desktop}</launchable>'.encode()
        projected = f'<launchable type="desktop-id">{self.component}.desktop</launchable>'.encode()
        self.assertEqual(actual[path], source.replace(legacy, projected))
        document = ElementTree.fromstring(actual[path])
        self.assertEqual(document.findtext("id"), self.component)
        self.assertEqual(document.findtext("launchable"), self.component + ".desktop")
        self.assertEqual(document.find("releases/release").get("version"), self.config["version"])
        for size in subject.ICON_SIZES:
            self.assertEqual(actual[f"usr/share/icons/hicolor/{size}x{size}/apps/{self.component}.png"],
                             (self.native / "icons" / f"icon-{size}.png").read_bytes())
        subprocess.run(["appstreamcli", "validate", "--no-net", "--strict", "--pedantic",
                        str(out / path)], check=True)

    def test_existing_destination_is_unchanged(self):
        out = self.workspace / "existing"
        out.mkdir()
        (out / "keep").write_text("unchanged")
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/export_desktop_metadata.py"), "--output", str(out)],
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual({p.name for p in out.iterdir()}, {"keep"})
        self.assertEqual((out / "keep").read_text(), "unchanged")

    def test_invalid_source_fails_before_writing(self):
        for kind in ("identifier", "version", "launchable", "icon"):
            with self.subTest(kind=kind):
                root = self.workspace / kind
                native = root / "apps/desktop/src-tauri"
                native.mkdir(parents=True)
                for name in ("Cargo.toml", "tauri.conf.json"):
                    shutil.copyfile(self.native / name, native / name)
                for name in ("metainfo", "icons"):
                    shutil.copytree(self.native / name, native / name)
                if kind in ("identifier", "version"):
                    config = dict(self.config)
                    config[kind] = "invalid"
                    (native / "tauri.conf.json").write_text(json.dumps(config))
                elif kind == "launchable":
                    meta = native / "metainfo" / f"{self.component}.metainfo.xml"
                    meta.write_bytes(meta.read_bytes().replace(
                        self.legacy_desktop.encode(), b"other.desktop"))
                else:
                    shutil.copyfile(native / "icons/icon-128.png", native / "icons/icon-256.png")
                out = root / "output"
                with self.assertRaises(ValueError):
                    subject.export_metadata(out, root)
                self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
