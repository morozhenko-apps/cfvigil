"""Read-only Linux package conformance; no publishing or package installation.

Product adapters own the exact allowlists and expected bytes. This helper is
vendored byte-for-byte, together with its offline conformance tests.
"""
from __future__ import annotations

import os
import signal
import stat
import struct
import subprocess
import tarfile
from xml.etree import ElementTree
from pathlib import Path


MAX_MEMBERS = 64


# The project owns these stable native component identities; these are not
# provider submission or application-ID migration decisions.
APPSTREAM_PROFILES = {
    "RepoTicker": ("com.morozhenko.repoticker", "repoticker.desktop", "repoticker"),
    "CFVigil": ("com.morozhenko.cfvigil", "CFVigil.desktop", "cfvigil"),
}
MAX_APPSTREAM_BYTES = 64 * 1024


def appstream_path(product: str) -> str:
    if product not in APPSTREAM_PROFILES:
        raise ValueError("Unsupported AppStream product")
    return f"usr/share/metainfo/{APPSTREAM_PROFILES[product][0]}.metainfo.xml"


def verify_appstream(data: bytes, product: str) -> None:
    """Check bounded upstream native metadata against its exact package IDs."""
    if product not in APPSTREAM_PROFILES or not 0 < len(data) <= MAX_APPSTREAM_BYTES:
        raise ValueError("Invalid AppStream input")
    try:
        text = data.decode("utf-8")
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
            raise ValueError("DTD/entity definitions are not admitted")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as error:
        raise ValueError("Invalid AppStream XML") from error
    component, desktop, binary = APPSTREAM_PROFILES[product]
    if (root.tag != "component" or root.attrib != {"type": "desktop-application"}
            or [e.text for e in root.findall("id")] != [component]
            or [e.text for e in root.findall("project_license")] != ["Apache-2.0"]
            or [(e.attrib, e.text) for e in root.findall("launchable")]
               != [({"type": "desktop-id"}, desktop)]
            or [e.text for e in root.findall("provides/binary")] != [binary]):
        raise ValueError("AppStream identity differs from native package")


def appimage_squashfs_offset(path: Path) -> int:
    """Find the squashfs image in the supported x86-64 type-two AppImage."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid AppImage file")
    with path.open("rb") as stream:
        header = stream.read(64)
        if (len(header) != 64 or header[:6] != b"\x7fELF\x02\x01"
                or header[8:11] != b"AI\x02" or header[18:20] != b"\x3e\x00"):
            raise ValueError("Unsupported AppImage header")
        sections = struct.unpack_from("<Q", header, 40)[0]
        entry_size, count = struct.unpack_from("<HH", header, 58)
        if sections < 64 or entry_size != 64 or count == 0:
            raise ValueError("Invalid AppImage section table")
        offset = sections + entry_size * count
        if offset > path.stat().st_size - 4:
            raise ValueError("AppImage filesystem outside file")
        stream.seek(offset)
        if stream.read(4) != b"hsqs":
            raise ValueError("AppImage squashfs header missing")
    return offset


def verify_appimage_metadata(image: Path, product: str, expected: bytes) -> None:
    """Read exact metadata from a native AppImage without executing its runtime."""
    verify_appstream(expected, product)
    offset = appimage_squashfs_offset(image)
    command = ["timeout", "--kill-after=5s", "30s", "unsquashfs", "-offset", str(offset), "-cat", str(image), appstream_path(product)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          start_new_session=True) as process:
        try:
            assert process.stdout is not None
            data = process.stdout.read(MAX_APPSTREAM_BYTES + 1)
            if data != expected:
                raise ValueError("AppImage metadata differs from reviewed source")
            if process.wait(timeout=5):
                raise ValueError("AppImage metadata readback failed")
        except BaseException:
            if process.poll() is None:
                # This subprocess owns its new process group; reap the bounded
                # decompressor as well as its timeout wrapper on refusal.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            raise


def add_appstream_spec(template: str, product: str) -> str:
    """Add only the fixed regular metadata asset to a reviewed native spec."""
    name = appstream_path(product)
    desktop = APPSTREAM_PROFILES[product][1]
    install = f"install -Dm644 usr/share/applications/{desktop} %{{buildroot}}/usr/share/applications/{desktop}\n"
    entry = f"/usr/share/applications/{desktop}\n"
    if template.count(install) != 1 or template.splitlines().count(entry.rstrip()) != 1 or name in template:
        raise ValueError("Unexpected AppStream spec anchors")
    template = template.replace(install, install + f"install -Dm644 {name} %{{buildroot}}/{name}\n")
    return template.replace("\n" + entry, "\n" + entry + f"/{name}\n")


def read_deb_payload(deb: Path, modes: dict[str, int], max_bytes: int) -> dict[str, bytes]:
    """Read only explicitly admitted files without extracting paths to disk."""
    directories = {str(parent) for name in modes for parent in Path(name).parents if str(parent) != "."}
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(deb)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            assert process.stdout is not None
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                for member in archive:
                    name = member.name.removeprefix("./").rstrip("/")
                    if name in seen or len(seen) >= MAX_MEMBERS:
                        raise ValueError("Duplicate or excessive DEB members")
                    seen.add(name)
                    if member.isdir() and name in directories | {".", ""} and member.size == 0:
                        if member.mode & 0o7022:
                            raise ValueError("Unsafe DEB directory mode")
                        continue
                    if (name not in modes or not member.isfile() or member.size <= 0
                            or member.size > max_bytes - total):
                        raise ValueError("Unsafe or unexpected DEB payload")
                    if member.mode != modes[name]:
                        raise ValueError("Unexpected DEB file mode")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ValueError("Missing payload bytes")
                    with stream:
                        data = stream.read(member.size + 1)
                    if len(data) != member.size:
                        raise ValueError("Truncated DEB payload")
                    total += len(data)
                    files[name] = data
            if process.stdout.read(10241).strip(b"\0") or process.stdout.read(1):
                raise ValueError("Unexpected trailing DEB data")
        except BaseException:
            process.kill()
            raise
        if process.wait() != 0:
            raise ValueError("DEB extraction failed")
    if files.keys() != modes.keys():
        raise ValueError("Incomplete DEB payload")
    return files


def verify_tauri_payload(files: dict[str, bytes], *, executable: str, plugin: str,
                         desktop: str, icon: str, product: str, binary: str) -> None:
    for name in (executable, plugin):
        data = files[name]
        if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\x3e\x00":
            raise ValueError("Non-amd64 ELF payload")
    if files[plugin][16:18] != b"\x03\x00":
        raise ValueError("Tauri asset plugin is not an ELF shared object")
    lines = files[desktop].decode("utf-8").splitlines()
    if ([line for line in lines if line.startswith("Name=")] != [f"Name={product}"]
            or [line for line in lines if line.startswith("Icon=")] != [f"Icon={binary}"]
            or [line for line in lines if line.startswith("Exec=")] not in
            ([f"Exec={binary}"], [f"Exec=/usr/bin/{binary}"])):
        raise ValueError("Unexpected desktop launcher")
    if not files[icon].startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid icon payload")


def verify_archive_members(archive: Path, root: str, expected: dict[str, tuple[bytes, int]]) -> None:
    """Verify the archive inventory, modes and bytes without extracting files."""
    seen: set[str] = set()
    with tarfile.open(archive, "r|gz") as tar:
        for member in tar:
            prefix = root + "/"
            if not member.name.startswith(prefix):
                raise ValueError("Wrong archive root")
            name = member.name[len(prefix):]
            if name in seen or name not in expected or not member.isfile():
                raise ValueError("Unexpected archive member")
            seen.add(name)
            data, mode = expected[name]
            if member.size != len(data) or member.mode != mode:
                raise ValueError("Archive metadata differs from verified input")
            stream = tar.extractfile(member)
            if stream is None or stream.read(member.size + 1) != data:
                raise ValueError("Archive payload differs from verified input")
    if seen != expected.keys():
        raise ValueError("Incomplete archive")


def _exact(stream, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated RPM payload")
    return data


def verify_cpio_members(stream, expected: dict[str, tuple[bytes, int]], directories: set[str]) -> None:
    """Read newc records without extracting paths or executing scriptlets."""
    seen: set[str] = set()
    consumed = 0
    for _ in range(MAX_MEMBERS):
        header = _exact(stream, 110)
        if header[:6] != b"070701" or any(byte not in b"0123456789abcdefABCDEF" for byte in header[6:]):
            raise ValueError("Unexpected RPM payload encoding")
        fields = [int(header[i:i + 8], 16) for i in range(6, 110, 8)]
        mode, size, namesize = fields[1], fields[6], fields[11]
        if not 1 <= namesize <= 512:
            raise ValueError("Invalid RPM payload path length")
        raw = _exact(stream, namesize)
        if raw[-1:] != b"\0" or b"\0" in raw[:-1]:
            raise ValueError("Invalid RPM payload path")
        name = raw[:-1].decode("utf-8").removeprefix("./")
        header_pad = -(110 + namesize) % 4
        if _exact(stream, header_pad).strip(b"\0"):
            raise ValueError("Invalid RPM header padding")
        consumed += 110 + namesize + header_pad
        if name == "TRAILER!!!":
            if size or seen != expected.keys() | directories:
                raise ValueError("Incomplete RPM payload")
            # rpm2cpio emits either no record padding or an exact zero-filled
            # 512-byte / 10 KiB record boundary, depending on its implementation.
            tail = stream.read(10240)
            if len(tail) not in {0, -consumed % 512, -consumed % 10240} or tail.strip(b"\0") or stream.read(1):
                raise ValueError("Unexpected trailing RPM payload")
            return
        if name in seen:
            raise ValueError("Duplicate RPM member")
        seen.add(name)
        if name in directories:
            if not stat.S_ISDIR(mode) or size or stat.S_IMODE(mode) != 0o755:
                raise ValueError("Invalid RPM directory")
        else:
            item = expected.get(name)
            if item is None or not stat.S_ISREG(mode) or stat.S_IMODE(mode) != item[1] or size != len(item[0]):
                raise ValueError("Invalid RPM file metadata")
            if _exact(stream, size) != item[0]:
                raise ValueError("RPM payload differs from verified input")
        data_pad = -size % 4
        if _exact(stream, data_pad).strip(b"\0"):
            raise ValueError("Invalid RPM data padding")
        consumed += size + data_pad
    raise ValueError("Too many RPM members")
