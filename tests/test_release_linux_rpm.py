"""Offline conformance for RPM input and cpio readback; native build is separate."""
from pathlib import Path
import hashlib
import io
import stat
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import linux_rpm as subject
from linux_archive import LAUNCHER, PAYLOAD

VERSION = "1.0.0"
PREFIX = f"CFVigil-{VERSION}-linux-x64"
FILES = {name: name.encode() for name in PAYLOAD}
LICENSE = b"License fixture"
README = b"readme"
NOTICE = b"Notice fixture"
EXPECTED = {name: (data, PAYLOAD[name]) for name, data in FILES.items()} | {subject.LICENSE_PATH: (LICENSE, 0o644), subject.NOTICE_PATH: (NOTICE, 0o644)}


def member(name, data, mode):
    raw_name = name.encode() + b"\0"
    fields = [1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw_name), 0]
    result = b"070701" + b"".join(f"{field:08x}".encode() for field in fields) + raw_name
    return result + b"\0" * (-len(result) % 4) + data + b"\0" * (-len(data) % 4)


def valid_members():
    return [(name, b"", stat.S_IFDIR | 0o755) for name in sorted(subject.DIRECTORIES)] + [
        (name, data, stat.S_IFREG | mode) for name, (data, mode) in sorted(EXPECTED.items())]


def cpio(members):
    return io.BytesIO(b"".join(member(*entry) for entry in members) + member("TRAILER!!!", b"", 0))


class RpmReadbackContract(unittest.TestCase):
    def test_exact_cpio_matches(self):
        subject.verify_cpio(cpio(valid_members()), EXPECTED)

    def test_invalid_cpio_members_rejected(self):
        entries = valid_members()
        altered = [(len(entries) - 1, (entries[-1][0], b"bad bytes", entries[-1][2])),
                   (len(entries) - 1, (entries[-1][0], entries[-1][1], stat.S_IFLNK | 0o777)),
                   (len(entries) - 1, (entries[-1][0], entries[-1][1], stat.S_IFREG | 0o777)),
                   (0, (entries[0][0], b"", stat.S_IFDIR | 0o777))]
        for index, replacement in altered:
            with self.subTest(replacement=replacement):
                candidate = entries.copy()
                candidate[index] = replacement
                with self.assertRaises(ValueError):
                    subject.verify_cpio(cpio(candidate), EXPECTED)
        for candidate in (entries[:-1], entries + [entries[-1]], entries + [("../../escape", b"x", stat.S_IFREG | 0o644)]):
            with self.subTest(length=len(candidate)), self.assertRaises(ValueError):
                subject.verify_cpio(cpio(candidate), EXPECTED)

    def test_standard_zero_record_padding_accepted_only_at_exact_boundary(self):
        good = cpio(valid_members()).getvalue()
        for block in (512, 10240):
            padding = b"\0" * (-len(good) % block)
            subject.verify_cpio(io.BytesIO(good + padding), EXPECTED)
        for bad in (b"\0", b"\0" * 10240, b"\0" * 10239 + b"X"):
            with self.assertRaises(ValueError):
                subject.verify_cpio(io.BytesIO(good + bad), EXPECTED)

    def test_corruption_and_trailing_content_rejected(self):
        good = cpio(valid_members()).getvalue()
        for data in (b"bad" + good, good[:-20], good + b"injected"):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                subject.verify_cpio(io.BytesIO(data), EXPECTED)


class RpmArchiveInputContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / f"{PREFIX}.tar.gz"
        self.entries = {name: (data, PAYLOAD[name]) for name, data in FILES.items()} | {
            "LICENSE": (LICENSE, 0o644), "NOTICE": (NOTICE, 0o644), "run-cfvigil": (LAUNCHER, 0o755), "README.txt": (README, 0o644)}

    def archive(self, entries, *, root=PREFIX, link=False):
        with tarfile.open(self.path, "w:gz") as tar:
            for name, (data, mode) in entries.items():
                info = tarfile.TarInfo(f"{root}/{name}")
                info.size, info.mode = len(data), mode
                if link and name == "LICENSE":
                    info.type, info.linkname, info.size = tarfile.SYMTYPE, "/etc/passwd", 0
                    tar.addfile(info)
                else:
                    tar.addfile(info, io.BytesIO(data))
        self.path.with_name(self.path.name + ".sha256").write_text(
            f"{hashlib.sha256(self.path.read_bytes()).hexdigest()}  {self.path.name}\n")

    def test_verified_exact_archive(self):
        self.archive(self.entries)
        self.assertEqual(subject.verify_archive(self.path, VERSION, FILES, LICENSE, NOTICE, README), hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_wrong_archive_checksum(self):
        self.archive(self.entries)
        self.path.with_name(self.path.name + ".sha256").write_text("invalid")
        with self.assertRaises(ValueError):
            subject.verify_archive(self.path, VERSION, FILES, LICENSE, NOTICE, README)

    def test_wrong_payload_or_extra_file(self):
        for entries in (self.entries | {"README.txt": (b"modified", 0o644)}, self.entries | {"usr/bin/cfvigil": (b"modified", 0o755)},
                        self.entries | {"usr/bin/cfvigil": (FILES["usr/bin/cfvigil"], 0o644)},
                        self.entries | {"../outside": (b"bad", 0o644)},
                        {k: v for k, v in self.entries.items() if k != "LICENSE"}):
            with self.subTest(entries=entries.keys()):
                self.archive(entries)
                with self.assertRaises(ValueError):
                    subject.verify_archive(self.path, VERSION, FILES, LICENSE, NOTICE, README)

    def test_wrong_root_or_link_rejected(self):
        for options in ({"root": "wrong"}, {"link": True}):
            with self.subTest(options=options):
                self.archive(self.entries, **options)
                with self.assertRaises(ValueError):
                    subject.verify_archive(self.path, VERSION, FILES, LICENSE, NOTICE, README)


class RpmWorkflowContract(unittest.TestCase):
    def test_reuses_exact_archive_without_a_second_build_or_publication(self):
        workflow = (ROOT / ".github/workflows/package-candidate.yml").read_text()
        release = (ROOT / ".github/workflows/protected-release.yml").read_text()
        self.assertEqual(workflow.count("cargo tauri build --bundles deb,appimage"), 1)
        tar = workflow.index("python3 scripts/linux_archive.py")
        rpm = workflow.index("python3 scripts/linux_rpm.py")
        verify = workflow.index("sha256sum --check ./*.sha256")
        self.assertLess(tar, rpm)
        self.assertLess(rpm, verify)
        self.assertIn('cfvigil-candidate/cf-vigil-*-1.x86_64.rpm.sha256', workflow)
        self.assertIn("python3-pil rpm", workflow)
        self.assertIn("scripts/linux_rpm.py", release)
        self.assertIn("scripts/finalize_linux_candidate.py", release)
        self.assertLess(release.index("scripts/linux_rpm.py"),release.index("scripts/finalize_linux_candidate.py"))
        self.assertLess(release.index("scripts/finalize_linux_candidate.py"),release.index("scripts/rpm_native_acceptance.sh"))
        self.assertLess(release.index("scripts/rpm_native_acceptance.sh"),release.index("actions/upload-artifact"))
        self.assertIn("-1.x86_64.rpm.sha256",release)

    def test_recipe_retains_auto_dependencies_without_scriptlets(self):
        spec = (ROOT / "packaging/rpm/cf-vigil.spec").read_text()
        self.assertIn("ExclusiveArch: x86_64", spec)
        self.assertIn("Name: cf-vigil", spec)
        self.assertIn("License: Apache-2.0", spec)
        self.assertIn("Requires: libayatana-appindicator3.so.1()(64bit)", spec)
        self.assertIn("%global __strip /bin/true", spec)
        for forbidden in ("AutoReqProv: no", "AutoReq: no", "%post", "%preun", "%postun", "%trigger"):
            self.assertNotIn(forbidden, spec)


if __name__ == "__main__":
    unittest.main()
