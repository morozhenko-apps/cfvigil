"""Offline release transport checks; no native builds or provider requests."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from release_transport import frozen, notes_for, verify_manifest, write_manifest

VERSION = "1.2.3"
REVISION = "a" * 40


class ReleaseTransportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.release = self.root / "release"
        self.notes = self.root / "notes.json"
        self.notes.write_text(json.dumps({"version": VERSION, "notes": "Improved download integrity."}))
        names = {
            "linux": [f"cfvigil_{VERSION}_amd64.deb", f"CFVigil-{VERSION}-linux-x64.AppImage",
                      f"CFVigil-{VERSION}-linux-x64.tar.gz", f"cf-vigil-{VERSION}-1.x86_64.rpm"],
            "windows": [f"CFVigil-Setup-{VERSION}-win-x64.exe"],
        }
        for platform, packages in names.items():
            folder = self.release / platform
            folder.mkdir(parents=True)
            data = {
                "schema": 1, "product": "CFVigil", "version": VERSION, "commit": REVISION,
                "platform": {"linux": "linux-amd64", "windows": "windows-x64"}[platform],
                "release": False, "files": [],
            }
            if platform == "windows":
                data["signed"] = False
            for name in packages:
                package = folder / name
                package.write_bytes(("fixture-" + name).encode())
                sha = hashlib.sha256(package.read_bytes()).hexdigest()
                (folder / (name + ".sha256")).write_text(f"{sha}  {name}\n")
                data["files"].append({"name": name, "size": package.stat().st_size, "sha256": sha})
            (folder / "candidate.json").write_text(json.dumps(data))
        self.manifest = self.root / "manifest.json"

    def state(self, **kwargs):
        args = dict(release=self.release, notes=self.notes, version=VERSION,
                    revision=REVISION, run_id="100", linux_id="1", windows_id="2")
        return frozen(**(args | kwargs))

    def test_exact_matrix_and_roundtrip(self):
        state = self.state()
        self.assertEqual(state["selected_targets"], ["linux", "windows"])
        self.assertEqual(state["disabled_targets"], [])
        self.assertEqual(state["notes"], {"en": "Improved download integrity."})
        self.assertEqual(len(state["platforms"]["linux"]["files"]), 9)
        self.assertEqual(len(state["platforms"]["windows"]["files"]), 3)
        self.assertEqual(set(state["destinations"]), {"r2", "github-release"})
        write_manifest(self.manifest, state)
        sha = hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        verify_manifest(self.manifest, sha, self.state())
        with self.assertRaises(FileExistsError):
            write_manifest(self.manifest, state)

    def test_snap_selection_is_explicit_and_exact(self):
        import snap_release
        self.assertEqual(self.state(snap_enabled=False)["disabled_targets"], ["snap"])
        folder = self.release / "snap"
        folder.mkdir()
        name = snap_release.package_name(VERSION)
        package = folder / name
        package.write_bytes(b"fixture Snap bytes")
        state = snap_release.candidate_state(folder, VERSION, REVISION)
        (folder / "candidate.json").write_text(json.dumps(state))
        (folder / (name + ".sha256")).write_text(f"{state['files'][0]['sha256']}  {name}\n")
        selected = self.state(snap_enabled=True, snap_id="3")
        self.assertEqual(selected["selected_targets"], ["linux", "windows", "snap"])
        self.assertEqual(selected["platforms"]["snap"]["artifact_id"], "3")
        self.assertIn("snap-store", selected["destinations"])
        for values in ({"snap_enabled":False}, {"snap_enabled":True}, {"snap_enabled":True,"snap_id":"2"},
                       {"snap_enabled":False,"snap_id":"3"}, {"snap_enabled":1,"snap_id":"3"}):
            with self.subTest(values=values), self.assertRaises(ValueError):self.state(**values)
        package.write_bytes(b"wrong")
        with self.assertRaises(ValueError):self.state(snap_enabled=True,snap_id="3")

    def test_missing_and_duplicate_identities(self):
        for args in ({"linux_id": "2"}, {"run_id": "0"}, {"windows_id": ""},
                     {"revision": "bad"}, {"version": "1.2.4"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.state(**args)

    def test_manifest_binds_candidate_bytes_and_notes(self):
        state = self.state()
        write_manifest(self.manifest, state)
        sha = hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        self.notes.write_text(json.dumps({"version": VERSION, "notes": "Different."}))
        with self.assertRaises(ValueError):
            verify_manifest(self.manifest, sha, self.state())
        self.notes.write_text(json.dumps({"version": VERSION, "notes": "Improved download integrity."}))
        manifest = self.release / "linux/candidate.json"
        manifest.write_text(manifest.read_text() + "\n")
        with self.assertRaises(ValueError):
            verify_manifest(self.manifest, sha, self.state())
        with self.assertRaises(ValueError):
            verify_manifest(self.manifest, "b" * 64, state)

    def test_reject_extra_file_and_tampered_package(self):
        path = self.release / "linux/unexpected.log"
        path.write_text("fixture")
        with self.assertRaises(ValueError):
            self.state()
        path.unlink()
        (self.release / f"windows/CFVigil-Setup-{VERSION}-win-x64.exe").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.state()

    def test_notes_validation(self):
        for data in ({"version": "1.2.4", "notes": "Changed."},
                     {"version": VERSION, "notes": "x" * 501},
                     {"version": VERSION, "notes": " "},
                     {"version": VERSION, "notes": "bad\u0000text"},
                     {"version": VERSION, "notes": {"en": "changed"}},
                     {"version": VERSION, "notes": "Changed.", "extra": 1}):
            self.notes.write_text(json.dumps(data))
            with self.subTest(data=data), self.assertRaises(ValueError):
                notes_for(self.notes, VERSION)
        self.notes.write_text('{"version":"1.2.3","notes":"First","notes":"Second"}')
        with self.assertRaises(ValueError):
            notes_for(self.notes, VERSION)

if __name__ == "__main__":
    unittest.main()
