"""Read-only Linux package conformance; no publishing or package installation.

Product adapters own the exact allowlists and expected bytes. This helper is
vendored byte-for-byte, together with its offline conformance tests.
"""
from __future__ import annotations

import stat
import subprocess
import tarfile
from pathlib import Path


MAX_MEMBERS = 64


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
