"""Read exact native metadata from real synthetic DEB and SquashFS inputs."""
import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_native_metadata as subject
from linux_archive import METADATA, METADATA_SOURCE
import test_release_linux_archive as archive_fixture

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "apps/desktop/src-tauri/tauri.conf.json").read_text())["version"]


class NativeMetadataBundleTests(unittest.TestCase):
    def fixture(self, root, deb_meta, image_meta):
        output = root / "out"; output.mkdir()
        package = root / "package"; (package / "DEBIAN").mkdir(parents=True)
        (package / "DEBIAN/control").write_text(
            f"Package: cf-vigil\nVersion: {VERSION}\nArchitecture: amd64\nMaintainer: Test <test@example.invalid>\nDescription: Synthetic fixture\nDepends: " + archive_fixture.DEPS + "\n")
        files = archive_fixture.PAYLOAD.copy()
        if deb_meta is None:
            files.pop(METADATA)
        else:
            files[METADATA] = (deb_meta, 0o644)
        for name, (data, mode) in files.items():
            target = package / name; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data); target.chmod(mode)
        for directory in [package, *(p for p in package.rglob("*") if p.is_dir())]:
            directory.chmod(0o755)
        deb = output / f"cfvigil_{VERSION}_amd64.deb"
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(package), str(deb)], check=True, capture_output=True)
        deb.with_name(deb.name + ".sha256").write_text(f"{hashlib.sha256(deb.read_bytes()).hexdigest()}  {deb.name}\n")
        fs = root / "fs"; fs.mkdir()
        if image_meta is not None:
            target = fs / METADATA; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(image_meta)
        else:
            (fs / "unrelated").write_bytes(b"not metainfo")
        squash = root / "fs.squash"
        subprocess.run(["mksquashfs", str(fs), str(squash), "-noappend", "-processors", "1", "-quiet", "-no-progress"], check=True, capture_output=True)
        header = bytearray(64); header[:6] = b"\x7fELF\x02\x01"; header[8:11] = b"AI\x02"; header[18:20] = b"\x3e\x00"
        struct.pack_into("<Q", header, 40, 64); struct.pack_into("<HH", header, 58, 64, 1)
        (output / f"CFVigil-{VERSION}-linux-x64.AppImage").write_bytes(header + bytes(64) + squash.read_bytes())
        return output

    def test_latest_appstream_and_release_notes_match_workspace_version(self):
        releases = ET.fromstring(METADATA_SOURCE.read_bytes()).findall("releases/release")
        self.assertTrue(releases)
        self.assertEqual(releases[0].get("version"), VERSION)
        self.assertEqual(len([r for r in releases if r.get("version") == VERSION]), 1)
        notes = json.loads((ROOT / "release/notes.json").read_text())
        self.assertEqual(notes["version"], VERSION)

    def test_given_upstream_screenshots_when_inspected_then_exact_reviewed_captures_are_present(self):
        root = ET.fromstring(METADATA_SOURCE.read_bytes())
        screenshots = root.findall("screenshots/screenshot")
        self.assertEqual(len(root.findall("screenshots")), 1)
        self.assertEqual([shot.attrib for shot in screenshots], [{"type": "default"}, {}])
        expected = [
            ("01-deployment-history.png", "650", "575", "Deployment and event history"),
            ("03-incident-filter.png", "650", "575", "Filter the event history to incidents"),
        ]
        self.assertEqual(len(screenshots), len(expected))
        for shot, (name, width, height, caption) in zip(screenshots, expected):
            self.assertEqual([child.tag for child in shot], ["image", "caption"])
            image = shot.find("image")
            self.assertEqual(image.attrib, {"type": "source", "width": width, "height": height})
            self.assertEqual(image.text, "https://media.morozhenko.com/screenshots/cfvigil/1.0.0/" + name)
            self.assertEqual(shot.findtext("caption"), caption)

    def test_given_exact_native_metadata_when_verifying_then_both_bundle_bytes_admitted(self):
        data = METADATA_SOURCE.read_bytes()
        with tempfile.TemporaryDirectory() as temp:
            output = self.fixture(Path(temp), data, data)
            subject.verify(output, VERSION)

    def test_given_missing_or_changed_metadata_when_verifying_then_refuse(self):
        data = METADATA_SOURCE.read_bytes()
        changed = data.replace(b"CFVigil presents", b"CFVigil displays")
        for deb_meta, image_meta in ((None,data),(changed,data),(data,None),(data,changed)):
            with self.subTest(deb=bool(deb_meta), image=bool(image_meta)), tempfile.TemporaryDirectory() as temp:
                output = self.fixture(Path(temp), deb_meta, image_meta)
                with self.assertRaises(ValueError):
                    subject.verify(output, VERSION)

    def test_given_release_version_drift_when_verifying_then_refuse_before_bundle(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "AppStream release version"):
                subject.verify(Path(temp), "0.0.0")
