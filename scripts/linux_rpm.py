#!/usr/bin/env python3
"""Build and verify an unpublished RPM from an exact, previously built Linux archive."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from linux_package_conformance import add_appstream_spec, verify_archive_members, verify_cpio_members

from linux_archive import LAUNCHER, PAYLOAD, archive_readme, digest, read_payload, verify_input

LICENSE_PATH = "usr/share/licenses/cf-vigil/LICENSE"
NOTICE_PATH = "usr/share/licenses/cf-vigil/NOTICE"
DIRECTORIES = {"usr/lib/CFVigil", "usr/lib/CFVigil/gstreamer-1.0"}
REQUIRED_RPM_DEPS = {"libgtk-layer-shell.so.0()(64bit)", "libayatana-appindicator3.so.1()(64bit)",
                     "libwebkit2gtk-4.1.so.0()(64bit)", "libgtk-3.so.0()(64bit)"}


def verify_archive(archive: Path, version: str, expected_files: dict[str, bytes], license_bytes: bytes, notice_bytes: bytes, readme_bytes: bytes) -> str:
    side = archive.with_name(archive.name + ".sha256")
    root = f"CFVigil-{version}-linux-x64"
    if (archive.name != root + ".tar.gz" or archive.is_symlink() or not archive.is_file()
            or not 0 < archive.stat().st_size <= 350 * 1024 * 1024
            or side.is_symlink() or not side.is_file() or side.stat().st_size > 256):
        raise ValueError("Invalid archive input")
    sha = digest(archive)
    if side.read_text(encoding="ascii") != f"{sha}  {archive.name}\n":
        raise ValueError("Archive checksum mismatch")
    entries = {name: (data, PAYLOAD[name]) for name, data in expected_files.items()}
    entries.update({"LICENSE": (license_bytes, 0o644), "NOTICE": (notice_bytes, 0o644),
                    "README.txt": (readme_bytes, 0o644), "run-cfvigil": (LAUNCHER, 0o755)})
    verify_archive_members(archive, root, entries)
    return sha


def verify_cpio(stream, expected: dict[str, tuple[bytes, int]]) -> None:
    verify_cpio_members(stream, expected, DIRECTORIES)


def verify_rpm(rpm: Path, version: str, files: dict[str, bytes], license_bytes: bytes, notice_bytes: bytes, db: Path, env: dict[str, str]) -> None:
    def query(*args: str) -> str:
        return subprocess.check_output(["rpm", "--dbpath", str(db), "-qp", *args, str(rpm)], env=env, text=True).strip()
    if query("--qf", "%{NAME}|%{VERSION}|%{RELEASE}|%{ARCH}|%{LICENSE}") != f"cf-vigil|{version}|1|x86_64|Apache-2.0":
        raise ValueError("Wrong RPM identity")
    requires = set(query("--requires").splitlines())
    if not REQUIRED_RPM_DEPS <= requires or not any(req.startswith("libc.so.6(GLIBC_") for req in requires):
        raise ValueError("Missing runtime or generated ELF symbol dependencies")
    if query("--scripts"):
        raise ValueError("Unexpected RPM scriptlets")
    expected = {name: (data, PAYLOAD[name]) for name, data in files.items()}
    expected[LICENSE_PATH] = (license_bytes, 0o644)
    expected[NOTICE_PATH] = (notice_bytes, 0o644)
    if set(query("--list").splitlines()) != {"/" + name for name in expected.keys() | DIRECTORIES}:
        raise ValueError("Unexpected RPM file list")
    with subprocess.Popen(["rpm2cpio", str(rpm)], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            assert proc.stdout is not None
            verify_cpio(proc.stdout, expected)
        except BaseException:
            proc.kill()
            raise
        if proc.wait() != 0:
            raise ValueError("RPM payload readback failed")


def build(deb: Path, archive: Path, version: str, output: Path, project: Path) -> Path:
    deps, deb_sha = verify_input(deb, version)
    files = read_payload(deb)
    if digest(deb) != deb_sha:
        raise ValueError("DEB changed while reading payload")
    license_bytes = (project / "LICENSE").read_bytes()
    notice_bytes = (project / "NOTICE").read_bytes()
    archive_sha = verify_archive(archive, version, files, license_bytes, notice_bytes, archive_readme(version, deps))
    if not output.is_dir() or output.is_symlink():
        raise ValueError("Output must be an existing real directory")
    dest = output / f"cf-vigil-{version}-1.x86_64.rpm"
    side = dest.with_name(dest.name + ".sha256")
    if dest.exists() or dest.is_symlink() or side.exists() or side.is_symlink():
        raise ValueError("Refusing to overwrite RPM or checksum")
    with tempfile.TemporaryDirectory(prefix=".rpm-", dir=output) as temp:
        work = Path(temp).resolve()
        for folder in ("SOURCES", "db", "tmp", "home"):
            (work / folder).mkdir()
        staged_source = work / "SOURCES" / archive.name
        shutil.copyfile(archive, staged_source)
        if digest(staged_source) != archive_sha:
            raise ValueError("Archive changed during staging")
        env = os.environ.copy()
        env["HOME"] = str(work / "home")
        subprocess.run(["rpmdb", "--dbpath", str(work / "db"), "--initdb"], env=env, check=True)
        command = ["rpmbuild", "-bb", "--define", f"_topdir {work}", "--define", f"_dbpath {work / 'db'}",
                   "--define", f"_tmppath {work / 'tmp'}", "--define", f"cfvigil_version {version}"]
        # RPM 6 may use an absolute rpmuncompress path; support a relocated toolset.
        if helper := shutil.which("rpmuncompress"):
            command.extend(["--define", f"__rpmuncompress {helper}"])
        spec = work / "cf-vigil.spec"
        spec.write_text(add_appstream_spec((project / "packaging/rpm/cf-vigil.spec").read_text(encoding="utf-8"), "CFVigil"), encoding="utf-8")
        command.append(str(spec))
        subprocess.run(command, env=env, check=True)
        rpm = work / "RPMS/x86_64" / dest.name
        if not rpm.is_file() or rpm.is_symlink() or not 0 < rpm.stat().st_size <= 350 * 1024 * 1024:
            raise ValueError("Invalid RPM output")
        verify_rpm(rpm, version, files, license_bytes, notice_bytes, work / "db", env)
        staged_side = work / side.name
        staged_side.write_text(f"{digest(rpm)}  {dest.name}\n", encoding="ascii")
        dest.hardlink_to(rpm)
        try:
            side.hardlink_to(staged_side)
        except BaseException:
            dest.unlink()
            raise
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deb", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(build(args.deb, args.archive, args.version, args.output, Path(__file__).resolve().parents[1]).name)
    except (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"Linux RPM refused: {error}\n")


if __name__ == "__main__":
    main()
