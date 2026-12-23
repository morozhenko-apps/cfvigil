"""Offline safety checks for the native RPM acceptance entry point."""
import os
from pathlib import Path
import subprocess
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/rpm_native_acceptance.sh"


class NativeRpmAcceptanceContract(unittest.TestCase):
    def run_script(self, args, **env):
        base = os.environ.copy()
        for name in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "GITHUB_REF", "RPM_ACCEPTANCE_CONTAINER"):
            base.pop(name, None)
        return subprocess.run(["bash", str(SCRIPT), *args], env=base | env, text=True, capture_output=True)

    def test_shell_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_no_local_or_self_hosted_install(self):
        for env in ({}, {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted", "GITHUB_REF": "refs/heads/dev"},
                    {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REF": "refs/heads/main"}):
            with self.subTest(env=env):
                result = self.run_script(["repoticker", "1.1.1", "/tmp"], **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("GitHub-hosted dev candidate job only", result.stderr)

    def test_invalid_product_and_version_refused_before_docker(self):
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REF": "refs/heads/dev"}
        for args, reason in ((["another", "1.1.1", "/tmp"], "unsupported package identity"),
                             (["repoticker", "../1.0", "/tmp"], "invalid package version")):
            with self.subTest(args=args):
                result = self.run_script(args, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)

    def test_inside_entry_requires_container_marker(self):
        result = self.run_script(["--inside", "fedora", "repoticker", "1.1.1", "a" * 64])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("container only", result.stderr)

    def test_pinned_images_and_scope(self):
        source = SCRIPT.read_text()
        self.assertRegex(source, r"quay\.io/fedora/fedora@sha256:[0-9a-f]{64}")
        self.assertRegex(source, r"registry\.opensuse\.org/opensuse/tumbleweed@sha256:[0-9a-f]{64}")
        self.assertIn("--security-opt=no-new-privileges", source)
        self.assertEqual(source.count("target=/candidate.rpm,readonly"), 1)
        self.assertEqual(source.count("target=/acceptance.sh,readonly"), 1)
        for forbidden in ("--privileged", "--network=host", "/var/run/docker.sock", "--nogpgcheck", "--no-gpg-checks"):
            self.assertNotIn(forbidden, source)
        self.assertIn("rpm -V", source)
        self.assertIn("ldd -r", source)


if __name__ == "__main__":
    unittest.main()
