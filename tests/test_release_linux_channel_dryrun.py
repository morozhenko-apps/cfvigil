"""Product integration of the common local-only Linux channel recipe gate."""
import hashlib
import os
import subprocess
from unittest.mock import patch
from io import BytesIO
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aur_channel_recipe import prepare_candidate as prepare_aur
from linux_package_conformance import appstream_path
import aur_native_acceptance as native_aur
from rpm_channel_recipe import prepare_candidate as prepare_rpm
from verify_linux_channel_recipes import stage_aur, validate_aur_stage

PRODUCT = "CFVigil"
BINARY = "cfvigil"
APPDIR = "CFVigil"
DESKTOP = "CFVigil.desktop"
PACKAGE = "cf-vigil"
WORKFLOW = "package-candidate.yml"


class LinuxChannelDryrunContract(unittest.TestCase):
    def archive(self, root, metadata=None):
        version = "1.2.3"
        prefix = f"{PRODUCT}-{version}-linux-x64"
        binary = bytearray(64)
        binary[:6] = b"\x7fELF\x02\x01"
        binary[18:20] = b"\x3e\x00"
        files = {
            f"usr/bin/{BINARY}": (bytes(binary), 0o755),
            f"usr/lib/{APPDIR}/gstreamer-1.0/libgsttauriasset.so": (bytes(binary), 0o644),
            f"usr/share/applications/{DESKTOP}": (b"desktop", 0o644),
            f"usr/share/icons/hicolor/256x256/apps/{BINARY}.png": (b"\x89PNG\r\n\x1a\n", 0o644),
            f"run-{BINARY}": (b"launcher", 0o755),
            "README.txt": (b"readme", 0o644), "LICENSE": (b"license", 0o644), "NOTICE": (b"notice", 0o644),
        }
        if metadata is not None:
            files[appstream_path(PRODUCT)] = (metadata, 0o644)
        archive = root / (prefix + ".tar.gz")
        with tarfile.open(archive, "w:gz") as out:
            for name, (data, mode) in files.items():
                member = tarfile.TarInfo(f"{prefix}/{name}")
                member.size, member.mode = len(data), mode
                out.addfile(member, BytesIO(data))
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_name(archive.name + ".sha256").write_text(f"{sha}  {archive.name}\n")
        return archive, sha

    def test_exact_own_template_two_recipes_and_aur_staging(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive, sha = self.archive(root)
            spec_template = (ROOT / "packaging/rpm" / f"{PACKAGE}.spec").read_bytes()
            for channel in ("copr", "obs"):
                spec, result = prepare_rpm(PRODUCT, channel, "1.2.3", "a"*40, archive, spec_template)
                self.assertIn(f"Release: 1.{channel}%{{?dist}}".encode(), spec)
                self.assertEqual(result["source"]["sha256"], sha)
                self.assertEqual(result["source_authority"], "unpublished_candidate")
                self.assertEqual(result["state"], "prepared_not_submitted")
            recipe, result = prepare_aur(PRODUCT, "1.2.3", "a"*40, archive)
            self.assertEqual(result["pkgname"], BINARY + "-bin")
            self.assertEqual(result["source"]["sha256"], sha)
            work = root / "work"; work.mkdir()
            stage_aur(work, archive, recipe, result)
            source = work / "src" / f"{PRODUCT}-1.2.3-linux-x64"
            package = work / "pkg"
            validate_aur_stage(PRODUCT, source, package)
            (package / f"usr/bin/{BINARY}").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                validate_aur_stage(PRODUCT, source, package)
            with self.assertRaises(ValueError):
                prepare_rpm(PRODUCT, "copr", "1.2.3", "a"*40, archive, spec_template+b"changed")

    def test_current_metadata_propagates_through_copr_obs_and_aur(self):
        data = (ROOT / "apps/desktop/src-tauri/metainfo/com.morozhenko.cfvigil.metainfo.xml").read_bytes()
        metadata = appstream_path(PRODUCT)
        template = (ROOT / "packaging/rpm/cf-vigil.spec").read_bytes()
        for variant in (None, data, data.replace(b"com.morozhenko.cfvigil", b"com.example.invalid")):
            with self.subTest(legacy=variant is None, valid=variant == data), tempfile.TemporaryDirectory() as temp:
                root = Path(temp); archive, sha = self.archive(root, variant)
                if variant is not None and variant != data:
                    for channel in ("copr", "obs"):
                        with self.assertRaises(ValueError):
                            prepare_rpm(PRODUCT, channel, "1.2.3", "a"*40, archive, template)
                    with self.assertRaises(ValueError):
                        prepare_aur(PRODUCT, "1.2.3", "a"*40, archive)
                    continue
                for channel in ("copr", "obs"):
                    spec, result = prepare_rpm(PRODUCT, channel, "1.2.3", "a"*40, archive, template)
                    self.assertEqual(metadata.encode() in spec, variant is not None)
                    self.assertEqual(sha, result["source"]["sha256"])
                recipe, result = prepare_aur(PRODUCT, "1.2.3", "a"*40, archive)
                self.assertEqual(metadata.encode() in recipe, variant is not None)
                work = root / "stage"; work.mkdir(); stage_aur(work, archive, recipe, result)
                installed = work / "pkg" / metadata
                if variant is None:
                    self.assertFalse(installed.exists())
                else:
                    self.assertEqual(installed.read_bytes(), data)
                    self.assertEqual(installed.stat().st_mode & 0o777, 0o644)
                    installed.write_bytes(b"corrupt")
                    with self.assertRaises(ValueError):
                        validate_aur_stage(PRODUCT, work / "src" / f"{PRODUCT}-1.2.3-linux-x64", work / "pkg")

    def test_workflow_uses_exact_existing_candidate_without_new_build_or_transport(self):
        text = (ROOT / ".github/workflows" / WORKFLOW).read_text()
        integrity = text.index("id: package_integrity")
        rpm = text.index("name: Native RPM transaction acceptance", integrity)
        start = text.index("name: Verify local COPR, OBS and AUR channel recipes", rpm)
        native = text.index("name: Native Arch AUR package transaction acceptance", start)
        end = text.index("uses: actions/upload-artifact", native)
        self.assertLess(start, native)
        self.assertLess(native, end)
        self.assertIn("scripts/aur_native_acceptance.py", text[native:end])
        self.assertIn(f"--product {PRODUCT}", text[native:end])
        self.assertIn(f"/{PRODUCT}-${{VERSION}}-linux-x64.tar.gz", text[native:end])
        self.assertLess(integrity, rpm)
        self.assertLess(rpm, start)
        self.assertLess(start, end)
        block = text[start:end]
        for field in ("scripts/verify_linux_channel_recipes.py", "--commit", "$GITHUB_SHA",
                      f"--product {PRODUCT}", f"packaging/rpm/{PACKAGE}.spec",
                      "--work-root", "$RUNNER_TEMP"):
            self.assertIn(field, block)
        for forbidden in ("continue-on-error", "if:", "|| true", "cargo tauri build",
                          "copr-cli", "osc commit", "latest.json", "snapcraft upload"):
            self.assertNotIn(forbidden, block)

    def test_native_arch_admission_and_tamper_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            archive, sha = self.archive(Path(temp))
            env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                   "GITHUB_REF": "refs/heads/dev", "GITHUB_RUN_ID": "1",
                   "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": temp}
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, "GitHub-hosted dev"):
                    native_aur.admission(archive)
            archive.write_bytes(archive.read_bytes() + b"tampered")
            with patch.dict(os.environ, env, clear=True), patch.object(native_aur.subprocess, "run") as runner:
                with self.assertRaises(ValueError):
                    native_aur.verify(PRODUCT, "1.2.3", "a" * 40, archive)
                runner.assert_not_called()
        subprocess.run(["bash", "-n", str(ROOT / "scripts/aur_native_acceptance.sh")], check=True)


if __name__ == "__main__":
    unittest.main()
