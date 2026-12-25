#!/usr/bin/env python3
"""Read back the exact text-only GitHub release; never replace existing metadata."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from release_transport import notes_for
from r2_release import VERSION, BASE

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def body(version, note):
    return (
        note + "\n\n"
        f"Linux DEB: {BASE}linux/cfvigil_{version}_amd64.deb\n"
        f"Linux AppImage: {BASE}linux/CFVigil-{version}-linux-x64.AppImage\n"
        f"Linux TAR.GZ: {BASE}linux/CFVigil-{version}-linux-x64.tar.gz\n"
        f"Linux RPM: {BASE}linux/cf-vigil-{version}-1.x86_64.rpm\n"
        f"Windows installer: {BASE}windows/CFVigil-Setup-{version}-win-x64.exe\n"
        f"Flat signed APT: {BASE}linux/ (distribution ./).\n"
        f"Latest verified release manifest: {BASE}latest.json\n"
        "Windows NSIS is unsigned. Verify SHA256 before installation. No GitHub binary attachments."
    )


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, timeout=120)
    if len(result.stdout) > 16 * 1024 * 1024:
        raise ValueError("Oversized GitHub response")
    return result.returncode, result.stdout


class InventoryUnavailable(ValueError):
    pass


def read(call, repo, tag, title, expected_body):
    matches = []
    for page in range(1, 101):
        code, raw = call("api", "--method", "GET",
                         f"repos/{repo}/releases?per_page=100&page={page}")
        if code:
            raise InventoryUnavailable("Release inventory unavailable")
        rows = json.loads(raw)
        if not isinstance(rows, list) or len(rows) > 100 or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Malformed release inventory")
        matches.extend(row for row in rows if row.get("tag_name") == tag)
        if len(rows) < 100:
            break
    else:
        raise ValueError("Incomplete release inventory")
    if not matches:
        return False
    if len(matches) != 1:
        raise ValueError("Ambiguous release metadata")
    row = matches[0]
    if (row.get("name") != title or row.get("body") != expected_body
            or row.get("draft") is not False or row.get("prerelease") is not False
            or row.get("assets") != [] or not isinstance(row.get("published_at"), str)
            or not row["published_at"]):
        raise ValueError("Conflicting existing release metadata")
    return True


def deliver(call, repo, version, note):
    if not REPO.fullmatch(repo) or not VERSION.fullmatch(version):
        raise ValueError("Invalid release identity")
    tag = "v" + version
    title = "CFVigil " + tag
    expected = body(version, note)
    if read(call, repo, tag, title, expected):
        return
    with tempfile.TemporaryDirectory(prefix="cfvigil-notes-") as temp:
        path = Path(temp) / "notes.txt"
        path.write_text(expected, encoding="utf-8")
        try:
            call("release", "create", tag, "--repo", repo, "--verify-tag",
                           "--title", title, "--notes-file", str(path))
        except subprocess.TimeoutExpired:
            pass
    for attempt in range(5):
        try:
            if read(call, repo, tag, title, expected):
                return
        except (InventoryUnavailable, subprocess.TimeoutExpired):
            pass
        if attempt < 4:
            time.sleep(3)
    raise ValueError("Release creation readback not confirmed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--notes", type=Path, default=Path("release/notes.json"))
    args = parser.parse_args()
    try:
        deliver(gh, args.repository, args.version, notes_for(args.notes, args.version)["en"])
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        safe = {"Release inventory unavailable", "Malformed release inventory",
                "Incomplete release inventory", "Ambiguous release metadata",
                "Conflicting existing release metadata", "Release creation readback not confirmed",
                "Oversized GitHub response", "Invalid release identity"}
        detail = str(error) if str(error) in safe else "Invalid input or command execution failure"
        parser.exit(2, f"CFVigil GitHub Release metadata not verified: {detail}.\n")
    print("CFVigil text-only release metadata verified.")


if __name__ == "__main__":
    main()
