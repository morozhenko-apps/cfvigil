"""Nonpublishing, single-archive candidate check for COPR, OBS and AUR.

Real rpmbuild source packages are built/read back. The generated AUR
package() stages exact files locally; makepkg/pacman and provider-side build
/ acceptance are separate gates. No network, credentials, or store writer.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile

from aur_channel_recipe import PROFILES, prepare_candidate as prepare_aur
from linux_package_conformance import MAX_APPSTREAM_BYTES, appstream_path, verify_appstream, verify_cpio_members
from rpm_channel_recipe import (MAX_SPEC, candidate_source, digest, prepare_candidate as prepare_rpm,
                                read_bounded)

MAX_SOURCE_PACKAGE = 400 * 1024 * 1024


def execute(command: list[str], env: dict[str, str], **kwargs):
    return subprocess.run(command, env=env, check=True, **kwargs)


def stage(path: Path, data: bytes, mode: int = 0o644):
    with path.open("xb") as stream:
        stream.write(data)
    path.chmod(mode)


def validate_srpm(path: Path, package: str, version: str, channel: str,
                  archive: Path, spec: Path, db: Path, env: dict[str, str]):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_SOURCE_PACKAGE:
        raise ValueError("Invalid source RPM")
    identity = execute(["rpm", "--dbpath", str(db), "-qp", "--qf",
                        "%{NAME}|%{VERSION}|%{RELEASE}|%{ARCH}|%{SOURCEPACKAGE}", str(path)],
                       env, capture_output=True, text=True).stdout
    if identity not in {f"{package}|{version}|1.{channel}|{arch}|1" for arch in ("x86_64", "src")}:
        raise ValueError("Wrong source RPM identity")
    expected = {archive.name: (archive.read_bytes(), 0o644), spec.name: (spec.read_bytes(), 0o644)}
    inventory = execute(["rpm", "--dbpath", str(db), "-qpl", str(path)], env,
                        capture_output=True, text=True).stdout.splitlines()
    if sorted(inventory) != sorted(expected):
        raise ValueError("Wrong source RPM inventory")
    with subprocess.Popen(["rpm2cpio", str(path)], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            assert process.stdout is not None
            verify_cpio_members(process.stdout, expected, set())
        except BaseException:
            process.kill()
            raise
        if process.wait():
            raise ValueError("Source RPM readback failed")


def build_source_package(work: Path, archive: Path, spec_data: bytes, receipt: dict):
    package, version, channel = (receipt[key] for key in ("package", "version", "channel"))
    for name in ("SOURCES", "SPECS", "db", "tmp", "home"):
        (work / name).mkdir()
    copy = work / "SOURCES" / archive.name
    shutil.copyfile(archive, copy)
    copy.chmod(0o644)
    if digest(copy) != receipt["source"]["sha256"]:
        raise ValueError("Source archive changed during staging")
    spec = work / "SPECS" / (package + ".spec")
    stage(spec, spec_data)
    env = {"PATH": os.environ["PATH"], "HOME": str(work / "home"), "LC_ALL": "C.UTF-8"}
    db = work / "db"
    execute(["rpmdb", "--dbpath", str(db), "--initdb"], env)
    command = ["rpmbuild", "-bs", "--define", f"_topdir {work}",
               "--define", f"_dbpath {db}", "--define", f"_tmppath {work / 'tmp'}",
               "--define", "dist %{nil}"]
    if helper := shutil.which("rpmuncompress"):
        command.extend(["--define", f"__rpmuncompress {helper}"])
    execute([*command, str(spec)], env)
    output = work / "SRPMS" / f"{package}-{version}-1.{channel}.src.rpm"
    if {p.name for p in (work / "SRPMS").iterdir()} != {output.name}:
        raise ValueError("Unexpected source RPM output")
    validate_srpm(output, package, version, channel, copy, spec, db, env)
    if digest(copy) != receipt["source"]["sha256"]:
        raise ValueError("Source archive changed during source RPM build")
    print(f"PASS {channel}: real source RPM and exact two-file readback ({package} {version})")


def aur_payload(product: str, have_metadata: bool = False) -> dict[str, tuple[str, int]]:
    profile = PROFILES[product]
    binary, appdir, desktop = (profile[key] for key in ("binary", "appdir", "desktop"))
    payload = {
        f"usr/bin/{binary}": 0o755,
        f"usr/lib/{appdir}/gstreamer-1.0/libgsttauriasset.so": 0o644,
        f"usr/share/applications/{desktop}": 0o644,
        f"usr/share/icons/hicolor/256x256/apps/{binary}.png": 0o644,
    }
    if have_metadata:
        payload[appstream_path(product)] = 0o644
    expected = {name: (name, mode) for name, mode in payload.items()}
    for name in ("LICENSE", "NOTICE"):
        expected[f"usr/share/licenses/{binary}-bin/{name}"] = (name, 0o644)
    return expected


def validate_aur_stage(product: str, source: Path, package_root: Path):
    metadata = source / appstream_path(product)
    have_metadata = metadata.exists() or metadata.is_symlink()
    if have_metadata:
        if metadata.is_symlink() or not metadata.is_file():
            raise ValueError("Invalid AppStream source")
        verify_appstream(read_bounded(metadata, MAX_APPSTREAM_BYTES), product)
    expected = aur_payload(product, have_metadata)
    inventory = set()
    directories = {str(parent) for name in expected for parent in Path(name).parents if str(parent) != "."}
    for path in package_root.rglob("*"):
        rel = str(path.relative_to(package_root))
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode) and rel in directories:
            continue
        if not stat.S_ISREG(mode) or rel not in expected:
            raise ValueError("Unexpected AUR staged member")
        original, required_mode = expected[rel]
        if stat.S_IMODE(mode) != required_mode or digest(path) != digest(source / original):
            raise ValueError("AUR staged bytes or mode differs")
        inventory.add(rel)
    if inventory != expected.keys():
        raise ValueError("Incomplete AUR staged package")


def stage_aur(work: Path, archive: Path, recipe: bytes, receipt: dict):
    source_dir, package_root, home = (work / name for name in ("src", "pkg", "home"))
    for path in (source_dir, package_root, home):
        path.mkdir()
    product, version = receipt["product"], receipt["version"]
    if digest(archive) != receipt["source"]["sha256"]:
        raise ValueError("Archive changed before AUR staging")
    # The common candidate check has already validated exact regular
    # inventory. The safe extraction filter independently rejects links
    # leaving the isolated directory and dangerous member metadata.
    with tarfile.open(archive, "r:gz") as reader:
        reader.extractall(source_dir, filter="data")
    if digest(archive) != receipt["source"]["sha256"]:
        raise ValueError("Archive changed during AUR staging")
    script = work / "PKGBUILD"
    stage(script, recipe)
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LC_ALL": "C.UTF-8"}
    execute(["bash", "-n", str(script)], env)
    execute(["bash", "-eu", "-c", 'source "$1"; srcdir="$2"; pkgdir="$3"; package',
             "candidate", str(script), str(source_dir), str(package_root)], env)
    validate_aur_stage(product, source_dir / f"{product}-{version}-linux-x64", package_root)
    print(f"PASS aur: exact package() staging ({receipt['pkgname']} {version}); not makepkg/pacman")


def verify(product: str, version: str, commit: str, archive: Path, template: bytes, work_root: Path):
    if not work_root.is_dir() or work_root.is_symlink():
        raise ValueError("Expected disposable candidate workspace")
    _, _, identity, _ = candidate_source(product, version, commit, archive)
    with tempfile.TemporaryDirectory(prefix="channel-dryrun-", dir=work_root) as directory:
        root = Path(directory).resolve()
        source = root / archive.name
        shutil.copyfile(archive, source)
        source.chmod(0o644)
        if digest(source) != identity["sha256"]:
            raise ValueError("Archive changed before channel preparation")
        stage(root / (source.name + ".sha256"), f"{identity['sha256']}  {source.name}\n".encode("ascii"))
        for channel in ("copr", "obs"):
            work = root / channel
            work.mkdir()
            spec, receipt = prepare_rpm(product, channel, version, commit, source, template)
            build_source_package(work, source, spec, receipt)
        work = root / "aur"
        work.mkdir()
        recipe, receipt = prepare_aur(product, version, commit, source)
        stage_aur(work, source, recipe, receipt)
    print("All local channel recipe checks passed. No provider submission or publication.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", choices=PROFILES, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--work-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        verify(args.product, args.version, args.commit, args.archive,
               read_bounded(args.template, MAX_SPEC), args.work_root)
    except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Native channel recipe check refused: {error}\n")


if __name__ == "__main__":
    main()
