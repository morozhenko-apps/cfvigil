"""Offline signed APT transfer boundary and retry tests."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from signed_apt_transport import FILES, freeze, restore, snapshot_digest


class SignedAptTransportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.release = self.root / "release"
        (self.release / "linux").mkdir(parents=True)
        self.deb = self.release / "linux/cfvigil_1.2.3_amd64.deb"
        self.deb.write_bytes(b"fixture package")
        self.apt = self.root / "apt"
        self.apt.mkdir()
        (self.apt / self.deb.name).write_bytes(self.deb.read_bytes())
        for name in FILES:
            (self.apt / name).write_bytes(name.encode())
        self.snapshot = self.root / "snapshot"
        self.restored = self.root / "restored"

    def test_roundtrip_uses_original_metadata_and_single_package(self):
        with patch("signed_apt_transport.apt_files") as verify:
            sha = freeze(self.apt, self.release, "1.2.3", self.snapshot)
            self.assertEqual(set(p.name for p in self.snapshot.iterdir()), set(FILES))
            self.assertEqual(sha, snapshot_digest(self.snapshot))
            restore(self.snapshot, self.release, "1.2.3", sha, self.restored)
            self.assertEqual(verify.call_count, 2)
        for name in FILES:
            self.assertEqual((self.restored / name).read_bytes(), (self.apt / name).read_bytes())
        self.assertEqual((self.restored / self.deb.name).read_bytes(), self.deb.read_bytes())

    def test_tamper_missing_extra_and_link_fail_before_restoration(self):
        with patch("signed_apt_transport.apt_files"):
            sha = freeze(self.apt, self.release, "1.2.3", self.snapshot)
        item = self.snapshot / "InRelease"
        original = item.read_bytes()
        for change in ("changed", "missing", "extra", "symlink"):
            with self.subTest(change=change):
                if change == "changed":
                    item.write_bytes(b"changed")
                elif change == "missing":
                    item.unlink()
                elif change == "extra":
                    (self.snapshot / "private.gpg").write_bytes(b"fixture")
                else:
                    item.unlink()
                    item.symlink_to(self.apt / "InRelease")
                with self.assertRaises(ValueError):
                    restore(self.snapshot, self.release, "1.2.3", sha, self.restored)
                self.assertFalse(self.restored.exists())
                if change == "extra":
                    (self.snapshot / "private.gpg").unlink()
                else:
                    item.unlink(missing_ok=True)
                    item.write_bytes(original)

    def test_invalid_signature_validation_cannot_freeze(self):
        with patch("signed_apt_transport.apt_files", side_effect=ValueError("Invalid fixture")):
            with self.assertRaises(ValueError):
                freeze(self.apt, self.release, "1.2.3", self.snapshot)
        self.assertFalse(self.snapshot.exists())

if __name__ == "__main__":
    unittest.main()
