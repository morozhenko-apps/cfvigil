"""Conformance of the unpublished archive and its exact verified DEB input."""
from pathlib import Path
import hashlib
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import linux_archive as subject

VERSION = "1.0.0"
PREFIX = f"CFVigil-{VERSION}-linux-x64"
ELF64_AMD64 = b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\x00" + b"\0" * 44
METADATA = "usr/share/metainfo/com.morozhenko.cfvigil.metainfo.xml"
METADATA_BYTES = (ROOT / "apps/desktop/src-tauri/metainfo/com.morozhenko.cfvigil.metainfo.xml").read_bytes()
PAYLOAD = {
    METADATA: (METADATA_BYTES, 0o644),
    "usr/bin/cfvigil": (ELF64_AMD64 + b"application", 0o755),
    subject.PLUGIN_PATH: (ELF64_AMD64[:16] + b"\x03\x00" + ELF64_AMD64[18:] + b"plugin", 0o644),
    "usr/share/applications/CFVigil.desktop": (b"[Desktop Entry]\nName=CFVigil\nExec=cfvigil\nIcon=cfvigil\n", 0o644),
    "usr/share/icons/hicolor/256x256/apps/cfvigil.png": (b"\x89PNG\r\n\x1a\nfixture", 0o644),
}
DEPS = "libgtk-layer-shell0, libayatana-appindicator3-1, libwebkit2gtk-4.1-0, libgtk-3-0"


class LinuxArchiveContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "out"
        self.output.mkdir()
        self.deb = self.root / f"cfvigil_{VERSION}_amd64.deb"
        self.side = self.deb.with_name(self.deb.name + ".sha256")

    def package(self, *, files=None, package="cf-vigil", version=VERSION, arch="amd64", deps=DEPS, symlink=False):
        package_dir = self.root / "package"
        package_dir.mkdir()
        control = package_dir / "DEBIAN"
        control.mkdir()
        (control / "control").write_text(f"Package: {package}\nVersion: {version}\nArchitecture: {arch}\n"
                                         f"Maintainer: Fixture <fixture@example.invalid>\nDescription: Synthetic fixture\nDepends: {deps}\n")
        for name, (payload, mode) in (PAYLOAD if files is None else files).items():
            target = package_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if symlink and name == "usr/bin/cfvigil":
                target.symlink_to("/etc/passwd")
                continue
            target.write_bytes(payload)
            target.chmod(mode)
        for directory in [package_dir, *(p for p in package_dir.rglob("*") if p.is_dir())]:
            directory.chmod(0o755)
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(package_dir), str(self.deb)],
                       check=True, capture_output=True)
        self.side.write_text(f"{hashlib.sha256(self.deb.read_bytes()).hexdigest()}  {self.deb.name}\n")

    def build(self, output=None):
        return subject.build(self.deb, VERSION, output or self.output, ROOT / "LICENSE")

    def refuse(self):
        with self.assertRaises((ValueError, OSError)):
            self.build()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_exact_payload_and_deterministic_archive(self):
        self.package()
        result = self.build()
        self.assertEqual(result.name, PREFIX + ".tar.gz")
        with tarfile.open(result, "r:gz") as archive:
            expected = set(PAYLOAD) | {"LICENSE", "NOTICE", "README.txt", "run-cfvigil"}
            self.assertEqual(set(archive.getnames()), {f"{PREFIX}/{name}" for name in expected})
            for name, (payload, mode) in PAYLOAD.items():
                info = archive.getmember(f"{PREFIX}/{name}")
                self.assertEqual(info.mode, mode)
                self.assertEqual((info.uid, info.gid, info.mtime), (0, 0, 0))
                self.assertEqual(archive.extractfile(info).read(), payload)
            self.assertEqual(archive.getmember(f"{PREFIX}/run-cfvigil").mode, 0o755)
            self.assertEqual(archive.extractfile(f"{PREFIX}/run-cfvigil").read(), subject.LAUNCHER)
            self.assertEqual(archive.extractfile(f"{PREFIX}/NOTICE").read(), (ROOT / "NOTICE").read_bytes())
            self.assertEqual(archive.extractfile(f"{PREFIX}/LICENSE").read(), (ROOT / "LICENSE").read_bytes())
            self.assertIn(DEPS.encode(), archive.extractfile(f"{PREFIX}/README.txt").read())
        checksum = (self.output / (result.name + ".sha256")).read_text()
        self.assertEqual(checksum, f"{hashlib.sha256(result.read_bytes()).hexdigest()}  {result.name}\n")
        other = self.root / "other"
        other.mkdir()
        self.assertEqual(result.read_bytes(), self.build(other).read_bytes())

    def test_rootless_launcher_preserves_arguments(self):
        root = self.root / "archive with spaces"
        bin_dir = root / "usr/bin"
        bin_dir.mkdir(parents=True)
        executable = bin_dir / "cfvigil"
        executable.write_text('#!/bin/sh\nprintf "%s\\n" "$GST_PLUGIN_PATH_1_0" "$@"\n')
        executable.chmod(0o755)
        launcher = root / "run-cfvigil"
        launcher.write_bytes(subject.LAUNCHER)
        launcher.chmod(0o755)
        result = subprocess.run([str(launcher), "arg with spaces", "--literal"], cwd=self.root,
                                env={"PATH": "/usr/bin:/bin", "GST_PLUGIN_PATH_1_0": "/external/plugins"},
                                check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.splitlines(), [
            str(root / "usr/lib/CFVigil/gstreamer-1.0") + ":/external/plugins",
            "arg with spaces", "--literal"])

    def test_bad_checksum_rejected(self):
        self.package()
        self.side.write_text(f"{'0' * 64}  {self.deb.name}\n")
        self.refuse()

    def test_wrong_package_rejected(self):
        self.package(package="cfvigil")
        self.refuse()

    def test_wrong_version_rejected(self):
        self.package(version="1.0.1")
        self.refuse()

    def test_wrong_architecture_rejected(self):
        self.package(arch="arm64")
        self.refuse()

    def test_missing_dependency_rejected(self):
        self.package(deps="libgtk-3-0")
        self.refuse()

    def test_missing_binary_rejected(self):
        files = {k: v for k, v in PAYLOAD.items() if k != "usr/bin/cfvigil"}
        self.package(files=files)
        self.refuse()

    def test_missing_tauri_plugin_rejected(self):
        self.package(files={k: v for k, v in PAYLOAD.items() if k != subject.PLUGIN_PATH})
        self.refuse()

    def test_non_shared_object_plugin_rejected(self):
        self.package(files=PAYLOAD | {subject.PLUGIN_PATH: (ELF64_AMD64, 0o644)})
        self.refuse()

    def test_unknown_payload_rejected(self):
        self.package(files=PAYLOAD | {"usr/share/unapproved.txt": (b"unknown", 0o644)})
        self.refuse()

    def test_link_rejected_without_extracting_target(self):
        self.package(symlink=True)
        self.refuse()

    def test_bad_executable_mode_rejected(self):
        self.package(files=PAYLOAD | {"usr/bin/cfvigil": (ELF64_AMD64, 0o644)})
        self.refuse()

    def test_setuid_rejected(self):
        self.package(files=PAYLOAD | {"usr/bin/cfvigil": (ELF64_AMD64, 0o4755)})
        self.refuse()

    def test_non_elf_rejected(self):
        self.package(files=PAYLOAD | {"usr/bin/cfvigil": (b"not an ELF", 0o755)})
        self.refuse()

    def test_wrong_launcher_rejected(self):
        self.package(files=PAYLOAD | {"usr/share/applications/CFVigil.desktop": (b"Name=CFVigil\nExec=other\n", 0o644)})
        self.refuse()

    def test_invalid_icon_rejected(self):
        self.package(files=PAYLOAD | {"usr/share/icons/hicolor/256x256/apps/cfvigil.png": (b"bad", 0o644)})
        self.refuse()

    def test_never_overwrite_existing_output(self):
        self.package()
        dest = self.output / (PREFIX + ".tar.gz")
        dest.write_bytes(b"existing")
        with self.assertRaises(ValueError):
            self.build()
        self.assertEqual(dest.read_bytes(), b"existing")
        self.assertEqual(list(self.output.iterdir()), [dest])

    def test_candidate_workflow_reuses_deb_and_never_activates_publisher(self):
        candidate = (ROOT / ".github/workflows/package-candidate.yml").read_text()
        release = (ROOT / ".github/workflows/protected-release.yml").read_text()
        self.assertEqual(candidate.count("cargo tauri build --bundles deb,appimage"), 1)
        collect = candidate.index("node scripts/candidate-assets.mjs collect")
        archive = candidate.index('python3 scripts/linux_archive.py --deb "$CANDIDATE_OUT/cfvigil_${VERSION}_amd64.deb"')
        verify = candidate.index("sha256sum --check ./*.sha256")
        self.assertLess(collect, archive)
        self.assertLess(archive, verify)
        self.assertIn("cfvigil-candidate/CFVigil-*-linux-x64.tar.gz.sha256", candidate)
        self.assertNotIn("r2_release.py", candidate)
        self.assertIn("scripts/linux_archive.py", release)
        self.assertIn("-linux-x64.tar.gz.sha256", release)
        self.assertLess(release.index("scripts/linux_archive.py"),release.index("scripts/linux_rpm.py"))


if __name__ == "__main__":
    unittest.main()
