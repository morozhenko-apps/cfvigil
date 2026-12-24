"""Portable offline conformance suite for the shared Linux package reader."""
import io
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import struct

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import linux_package_conformance as subject

ELF = b"\x7fELF\x02\x01" + b"\0" * 10 + b"\x03\x00\x3e\x00" + b"\0" * 44
NATIVE = {"usr/bin/sample": ELF, "usr/lib/sample/plugin.so": ELF,
          "usr/share/applications/sample.desktop": b"[Desktop Entry]\nName=Sample\nIcon=sample\nExec=sample\n",
          "usr/share/icons/sample.png": b"\x89PNG\r\n\x1a\nfixture"}
MODES = {name: 0o755 if name == "usr/bin/sample" else 0o644 for name in NATIVE}
EXPECTED = {name: (data, MODES[name]) for name, data in NATIVE.items()} | {"README.txt": (b"expected readme", 0o644)}
DIRECTORIES = {"usr/lib/sample"}


def cpio_member(name, data, mode):
    raw_name = name.encode() + b"\0"
    fields = [1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw_name), 0]
    result = b"070701" + b"".join(f"{field:08x}".encode() for field in fields) + raw_name
    return result + b"\0" * (-len(result) % 4) + data + b"\0" * (-len(data) % 4)


def cpio_members():
    return [(name, b"", stat.S_IFDIR | 0o755) for name in sorted(DIRECTORIES)] + [
        (name, data, stat.S_IFREG | mode) for name, (data, mode) in sorted(EXPECTED.items())]


def cpio(members):
    return b"".join(cpio_member(*item) for item in members) + cpio_member("TRAILER!!!", b"", 0)


from linux_package_conformance import appimage_squashfs_offset

class AppImageOffsetTests(unittest.TestCase):
    def test_given_exact_header_when_read_then_squashfs_offset_is_validated(self):
        header = bytearray(64)
        header[:6] = b"\x7fELF\x02\x01"
        header[8:11] = b"AI\x02"
        header[18:20] = b"\x3e\x00"
        struct.pack_into("<Q", header, 40, 64)
        struct.pack_into("<HH", header, 58, 64, 1)
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "fixture.AppImage"
            image.write_bytes(header + bytes(64) + b"hsqs")
            self.assertEqual(appimage_squashfs_offset(image), 128)
            for index in (0, 4, 8, 18, 40, 58, 60):
                with self.subTest(index=index):
                    invalid = bytearray(header); invalid[index] ^= 0xff
                    image.write_bytes(invalid + bytes(64) + b"hsqs")
                    with self.assertRaises(ValueError):
                        appimage_squashfs_offset(image)
            image.write_bytes(header + bytes(64) + b"bad!")
            with self.assertRaises(ValueError):
                appimage_squashfs_offset(image)


class SharedLinuxPackageConformance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def deb(self, entries, *, link=False, unsafe_dir=False):
        pkg = self.root / "package"
        pkg.mkdir()
        (pkg / "DEBIAN").mkdir()
        (pkg / "DEBIAN/control").write_text("Package: sample\nVersion: 1.0.0\nArchitecture: amd64\nMaintainer: Test <test@example.invalid>\nDescription: Fixture\n")
        for name, (data, mode) in entries.items():
            target = pkg / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if link and name == "usr/bin/sample":
                target.symlink_to("/etc/passwd")
            else:
                target.write_bytes(data)
                target.chmod(mode)
        for directory in [pkg, *(p for p in pkg.rglob("*") if p.is_dir())]:
            directory.chmod(0o755)
        if unsafe_dir:
            (pkg / "usr/lib/sample").chmod(0o777)
        path = self.root / "sample.deb"
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(pkg), str(path)], check=True, capture_output=True)
        return path

    def test_exact_deb_payload(self):
        path = self.deb({name: (data, MODES[name]) for name, data in NATIVE.items()})
        self.assertEqual(subject.read_deb_payload(path, MODES, 4096), NATIVE)
        with self.assertRaises(ValueError):
            subject.read_deb_payload(path, MODES, 10)

    def test_wrong_deb_mode(self):
        entries = {name: (data, MODES[name]) for name, data in NATIVE.items()} | {"usr/bin/sample": (ELF, 0o777)}
        with self.assertRaises(ValueError):
            subject.read_deb_payload(self.deb(entries), MODES, 4096)

    def test_unexpected_deb_path(self):
        entries = {name: (data, MODES[name]) for name, data in NATIVE.items()} | {"usr/share/unapproved": (b"x", 0o644)}
        with self.assertRaises(ValueError):
            subject.read_deb_payload(self.deb(entries), MODES, 4096)

    def test_deb_link(self):
        with self.assertRaises(ValueError):
            subject.read_deb_payload(self.deb({name: (data, MODES[name]) for name, data in NATIVE.items()}, link=True), MODES, 4096)

    def test_deb_writable_directory(self):
        with self.assertRaises(ValueError):
            subject.read_deb_payload(self.deb({name: (data, MODES[name]) for name, data in NATIVE.items()}, unsafe_dir=True), MODES, 4096)

    def test_tauri_elf_launcher_and_icon_contract(self):
        options = dict(executable="usr/bin/sample", plugin="usr/lib/sample/plugin.so", desktop="usr/share/applications/sample.desktop",
                       icon="usr/share/icons/sample.png", product="Sample", binary="sample")
        subject.verify_tauri_payload(NATIVE, **options)
        for name, value in [(options["plugin"], ELF[:16] + b"\x02\x00" + ELF[18:]),
                            (options["executable"], b"bad"), (options["desktop"], NATIVE[options["desktop"]] + b"Icon=other\n"),
                            (options["desktop"], b"Name=Sample\nExec=sample\n"), (options["icon"], b"bad")]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                subject.verify_tauri_payload(NATIVE | {name: value}, **options)

    def archive(self, entries, *, link=False, root="sample"):
        path = self.root / "sample.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            for name, (data, mode) in entries.items():
                item = tarfile.TarInfo(f"{root}/{name}")
                item.size, item.mode = len(data), mode
                if link and name == "README.txt":
                    item.type, item.linkname, item.size = tarfile.SYMTYPE, "/etc/passwd", 0
                    tar.addfile(item)
                else:
                    tar.addfile(item, io.BytesIO(data))
        return path

    def test_exact_archive_including_readme(self):
        subject.verify_archive_members(self.archive(EXPECTED), "sample", EXPECTED)
        for entries in [EXPECTED | {"README.txt": (b"modified readme", 0o644)},
                        EXPECTED | {"README.txt": (b"expected readme", 0o755)},
                        EXPECTED | {"../outside": (b"x", 0o644)},
                        {k: v for k, v in EXPECTED.items() if k != "README.txt"}]:
            with self.subTest(entries=entries.keys()), self.assertRaises(ValueError):
                subject.verify_archive_members(self.archive(entries), "sample", EXPECTED)
        for opts in ({"link": True}, {"root": "wrong"}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                subject.verify_archive_members(self.archive(EXPECTED, **opts), "sample", EXPECTED)

    def test_cpio_padding_and_exact_members(self):
        good = cpio(cpio_members())
        for alignment in (1, 512, 10240):
            subject.verify_cpio_members(io.BytesIO(good + b"\0" * (-len(good) % alignment)), EXPECTED, DIRECTORIES)
        for bad in (good + b"\0", good + b"\0" * 10240, good + b"injected", b"bad" + good, good[:-20]):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                subject.verify_cpio_members(io.BytesIO(bad), EXPECTED, DIRECTORIES)
        entries = cpio_members()
        for invalid in [entries[:-1], entries + [entries[-1]], entries + [("../../outside", b"x", stat.S_IFREG | 0o644)],
                        entries[:-1] + [(entries[-1][0], b"bad", entries[-1][2])]]:
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                subject.verify_cpio_members(io.BytesIO(cpio(invalid)), EXPECTED, DIRECTORIES)

    def test_cpio_nonzero_header_and_data_padding(self):
        entries = cpio_members()
        raw = bytearray(cpio(entries))
        first_name_len = len(entries[0][0].encode()) + 1
        self.assertGreater(-(110 + first_name_len) % 4, 0)
        raw[110 + first_name_len] = 1
        with self.assertRaises(ValueError):
            subject.verify_cpio_members(io.BytesIO(raw), EXPECTED, DIRECTORIES)
        exact = {"x": (b"a", 0o644)}
        raw = bytearray(cpio([("x", b"a", stat.S_IFREG | 0o644)]))
        raw[112 + 1] = 1
        with self.assertRaises(ValueError):
            subject.verify_cpio_members(io.BytesIO(raw), exact, set())


if __name__ == "__main__":
    unittest.main()
