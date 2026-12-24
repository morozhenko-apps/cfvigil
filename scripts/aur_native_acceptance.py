"""Hosted-only Arch makepkg/pacman gate for an unpublished Linux candidate."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

from aur_channel_recipe import PROFILES, prepare_candidate
from rpm_channel_recipe import digest

IMAGE = "docker.io/library/archlinux@sha256:4d20337386fe97f8da4f9815250ea19adbb813db31a8e2cf47d9c8dceefd6c7b"


def admission(archive: Path) -> tuple[Path, str]:
    if (os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_REF") != "refs/heads/dev"):
        raise ValueError("GitHub-hosted dev candidate job only")
    run = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    if not re.fullmatch(r"[0-9]+", run) or not re.fullmatch(r"[0-9]+", attempt):
        raise ValueError("Missing run identity")
    temp = os.environ.get("RUNNER_TEMP")
    if not temp or not Path(temp).is_dir() or Path(temp).is_symlink():
        raise ValueError("Missing runner workspace")
    root = Path(temp).resolve()
    if (archive.is_symlink() or not archive.is_file()
            or not archive.resolve().is_relative_to(root)):
        raise ValueError("Candidate must be a regular file in runner workspace")
    return root, f"{run}-{attempt}"


def verify(product: str, version: str, commit: str, archive: Path):
    root, owner = admission(archive)
    recipe, receipt = prepare_candidate(product, version, commit, archive)
    archive = archive.resolve()
    package = receipt["pkgname"]
    container = f"aur-acceptance-{package}-{owner}"
    sha = receipt["source"]["sha256"]
    script = Path(__file__).with_suffix(".sh").resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="aur-recipe-", dir=root) as tmp:
        build = Path(tmp) / "PKGBUILD"
        build.write_bytes(recipe)
        build.chmod(0o644)
        command = ["docker", "run", "--rm", "--platform", "linux/amd64", "--name", container,
                   "--security-opt=no-new-privileges", "--label", f"org.aur-acceptance.owner={owner}",
                   "--mount", f"type=bind,source={archive},target=/candidate.tar.gz,readonly",
                   "--mount", f"type=bind,source={build},target=/PKGBUILD,readonly",
                   "--mount", f"type=bind,source={script},target=/acceptance.sh,readonly",
                   "--env", "AUR_ACCEPTANCE_CONTAINER=1", "--entrypoint", "/bin/bash", IMAGE,
                   "/acceptance.sh", product, version, archive.name, sha,
                   receipt["recipe_sha256"]]
        if digest(archive) != sha:
            raise ValueError("Candidate changed before native gate")
        try:
            subprocess.run(command, check=True, timeout=1200)
        finally:
            # Docker removes successful containers automatically; only remove
            # an interrupted container bearing this exact unique run label.
            result = subprocess.run(["docker", "container", "inspect", "--format",
                                     '{{ index .Config.Labels "org.aur-acceptance.owner" }}', container],
                                    capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                if result.stdout.strip() != owner:
                    raise ValueError("Unexpected container ownership")
                subprocess.run(["docker", "container", "rm", "-f", container], check=True, timeout=30)
        if digest(archive) != sha:
            raise ValueError("Candidate changed during native gate")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--product", choices=PROFILES, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    try:
        verify(args.product, args.version, args.commit, args.archive)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"AUR native acceptance refused: {error}\n")


if __name__ == "__main__":
    main()
