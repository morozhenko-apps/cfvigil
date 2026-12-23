"""Offline safety and admission tests for the disposable native DEB gate."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/deb_native_acceptance.sh"
HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
          "GITHUB_REF": "refs/heads/dev", "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1"}


class NativeDebAcceptanceContract(unittest.TestCase):
    def run_script(self, args, **env):
        base = os.environ.copy()
        for name in (*HOSTED, "DEB_ACCEPTANCE_CONTAINER", "RUNNER_TEMP"):
            base.pop(name, None)
        return subprocess.run(["bash", str(SCRIPT), *args], env=base | env, text=True, capture_output=True)

    def test_shell_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_refuses_local_self_hosted_and_production(self):
        for env in ({}, HOSTED | {"RUNNER_ENVIRONMENT": "self-hosted"},
                    HOSTED | {"GITHUB_REF": "refs/heads/main"}):
            result = self.run_script(["repoticker", "1.1.1", "/tmp"], **env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("GitHub-hosted dev candidate job only", result.stderr)

    def test_invalid_product_version_and_container_refused(self):
        for args, reason in ((["unspecified", "1.1.1", "/tmp"], "unsupported package identity"),
                             (["repoticker", "../1.0", "/tmp"], "invalid package version")):
            result = self.run_script(args, **HOSTED)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(reason, result.stderr)
        result = self.run_script(["--inside", "repoticker", "1.1.1", "a" * 64])
        self.assertIn("container only", result.stderr)

    def fixture(self, root, name, version):
        tree = root / ("fixture-" + version)
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "DEBIAN/control").write_text(
            f"Package: {name}\nVersion: {version}\nArchitecture: amd64\n"
            "Maintainer: Test Fixture <test@example.invalid>\nDescription: Synthetic acceptance fixture\n",
            encoding="ascii")
        out = root / f"repoticker_{version}_amd64.deb"
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(tree), str(out)],
                       check=True, stdout=subprocess.DEVNULL)
        sha = hashlib.sha256(out.read_bytes()).hexdigest()
        out.with_name(out.name + ".sha256").write_text(f"{sha}  {out.name}\n", encoding="ascii")
        return out, sha

    def test_symlink_or_tampered_candidate_rejected_before_docker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / "candidate"; out.mkdir()
            candidate, _ = self.fixture(out, "repoticker", "1.1.1")
            candidate.write_bytes(candidate.read_bytes() + b"bad")
            result = self.run_script(["repoticker", "1.1.1", str(out)], **HOSTED, RUNNER_TEMP=temp)
            self.assertIn("candidate hash mismatch", result.stderr)
            actual = out / "elsewhere.deb"
            candidate.rename(actual); candidate.symlink_to(actual)
            result = self.run_script(["repoticker", "1.1.1", str(out)], **HOSTED, RUNNER_TEMP=temp)
            self.assertIn("missing DEB or checksum", result.stderr)

    def test_prior_identity_must_advance_and_be_exact(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / "candidate"; out.mkdir()
            self.fixture(out, "repoticker", "1.1.1")
            prior, sha = self.fixture(out, "repoticker", "1.1.0")
            for version, digest, reason in (
                ("1.1.1", sha, "prior version must be older"),
                ("1.1.0", "b" * 64, "prior hash mismatch"),
            ):
                result = self.run_script(["repoticker", "1.1.1", str(out), str(prior), version, digest],
                                         **HOSTED, RUNNER_TEMP=temp)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)

    def test_pinned_container_and_native_transaction_contract(self):
        source = SCRIPT.read_text()
        self.assertRegex(source, r"docker\.io/library/ubuntu@sha256:[0-9a-f]{64}")
        for required in ("--security-opt=no-new-privileges", "target=/candidate.deb,readonly",
                         "target=/prior.deb,readonly", "target=/acceptance.sh,readonly",
                         "apt-get update", "dpkg --verify", "ldd -r", "cmp --",
                         "apt-get -y purge", "install --reinstall", "dpkg --audit",
                         "No previous-version upgrade claim"):
            self.assertIn(required, source)
        for forbidden in ("--privileged", "--network=host", "/var/run/docker.sock",
                          "--allow-unauthenticated", "--force-depends", "trusted=yes"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
