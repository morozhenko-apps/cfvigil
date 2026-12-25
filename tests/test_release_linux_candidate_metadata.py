"""The extended inventory is dev-only, exact-source and fail-closed."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import finalize_linux_candidate as subject

VERSION = "1.0.0"
COMMIT = "a" * 40
NAMES = ["cfvigil_1.0.0_amd64.deb", "CFVigil-1.0.0-linux-x64.AppImage",
         "CFVigil-1.0.0-linux-x64.tar.gz", "cf-vigil-1.0.0-1.x86_64.rpm"]


class CandidateManifest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name)
        self.manifest = self.output / "candidate.json"
        self.descriptors = []
        for name in NAMES:
            data = name.encode()
            sha = hashlib.sha256(data).hexdigest()
            (self.output / name).write_bytes(data)
            (self.output / (name + ".sha256")).write_text(f"{sha}  {name}\n")
            self.descriptors.append({"name": name, "sha256": sha, "size": len(data)})
        self.original = {"schema": 1, "product": "CFVigil", "version": VERSION,
                         "platform": "linux-amd64", "release": False, "commit": COMMIT,
                         "files": self.descriptors[:2]}
        self.manifest.write_text(json.dumps(self.original))

    def finalize(self):
        subject.finalize(self.output, VERSION, COMMIT)

    def test_all_four_exact_descriptors(self):
        self.finalize()
        self.assertEqual(json.loads(self.manifest.read_text()), self.original | {"files": self.descriptors})

    def test_wrong_commit_or_release_refused(self):
        for changed in ({"commit": "b" * 40}, {"release": True}, {"product": "Other"},
                        {"files": self.descriptors[:1]}):
            self.manifest.write_text(json.dumps(self.original | changed))
            before = self.manifest.read_bytes()
            with self.assertRaises(ValueError):
                self.finalize()
            self.assertEqual(before, self.manifest.read_bytes())

    def test_corrupt_extra_or_legacy_file_refused(self):
        for name in NAMES:
            file = self.output / name
            old = file.read_bytes()
            file.write_bytes(b"corrupt")
            with self.assertRaises(ValueError):
                self.finalize()
            file.write_bytes(old)
        self.assertEqual(json.loads(self.manifest.read_text()), self.original)

    def test_unexpected_and_missing_paths_refused(self):
        extra = self.output / "private.log"
        extra.write_text("fixture")
        with self.assertRaises(ValueError):
            self.finalize()
        extra.unlink()
        (self.output / NAMES[-1]).unlink()
        with self.assertRaises(ValueError):
            self.finalize()

    def test_symlink_refused(self):
        target = self.output / NAMES[-1]
        target.unlink()
        target.symlink_to(self.output / NAMES[0])
        with self.assertRaises(ValueError):
            self.finalize()


if __name__ == "__main__":
    unittest.main()
