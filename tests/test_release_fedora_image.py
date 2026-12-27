"""Offline fail-closed tests for the signed Fedora image shell entrypoint."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve()
SCRIPT = next(p / "scripts/fedora_release_image.sh" for p in HERE.parents
              if (p / "scripts/fedora_release_image.sh").is_file())


class FedoraReleaseImageContract(unittest.TestCase):
    def invoke(self, arguments, overrides=None):
        env = os.environ.copy()
        for key in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "GITHUB_RUN_ID",
                    "GITHUB_RUN_ATTEMPT", "RUNNER_TEMP"):
            env.pop(key, None)
        return subprocess.run(["bash", str(SCRIPT), *arguments], env=env | (overrides or {}),
                              capture_output=True, text=True, timeout=30)

    def test_shell_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_no_local_or_self_hosted_import(self):
        for env in ({}, {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}):
            result = self.invoke(["prepare", "rpm"], env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("GitHub-hosted job only", result.stderr)

    def test_reject_invalid_run_and_scope_before_docker(self):
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
        cases = [
            (["prepare", "rpm"], {}, "missing run identity"),
            (["prepare", "rpm"], {"GITHUB_RUN_ID": "123;false", "GITHUB_RUN_ATTEMPT": "1"}, "missing run identity"),
            (["prepare", "unowned"], {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1"}, "unexpected acceptance scope"),
            (["illegal", "rpm"], {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1"}, "unexpected operation"),
        ]
        for args, changes, reason in cases:
            with self.subTest(args=args, changes=changes):
                result = self.invoke(args, env | changes)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)

    def test_signature_and_checksum_failures_never_import(self):
        # External commands are controlled adapters. Run the actual shell
        # admission and cleanup logic; no network or Docker daemon is used.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            stub = root / "stub"
            stub.mkdir()
            marker = root / "mutation"
            scripts = {
                "docker": '#!/bin/sh\n[ "$1" = "info" ] && exit 0\n[ "$1 $2" = "image inspect" ] && exit 1\ntouch "$MARKER"\nexit 99\n',
                "skopeo": '#!/bin/sh\ntouch "$MARKER"\nexit 99\n',
                "curl": """#!/bin/sh
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--output" ]; then out=$2; shift 2; else shift; fi
done
case "$out" in
  *.oci.tar.xz) truncate -s 73217804 "$out" ;;
  *) printf fixture > "$out" ;;
esac
""",
                "gpg": '#!/bin/sh\ncase " $* " in *" --export "*) printf fixture ;; esac\n',
                "gpgv": """#!/bin/sh
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--output" ]; then out=$2; shift 2; else shift; fi
done
case "$SCENARIO" in
  wrong-key) printf '[GNUPG:] VALIDSIG BAD 0 BAD\\n'; exit 0 ;;
  unsigned) exit 1 ;;
esac
printf '[GNUPG:] VALIDSIG 4F50A6114CD5C6976A7F1179655A4B02F577861E 0 4F50A6114CD5C6976A7F1179655A4B02F577861E\\n'
if [ "$SCENARIO" = wrong-sum ]; then printf 'wrong\\n' > "$out"; else
 printf 'SHA256 (Fedora-Container-Base-Generic-45-1.4.x86_64.oci.tar.xz) = cfd51bdc8a26bc6f23c6993145e19e9a2be4c7af2aefa1f309c5e05e5beac197\\n' > "$out"
fi
""",
            }
            for name, body in scripts.items():
                target = stub / name
                target.write_text(body)
                target.chmod(0o700)
            env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                   "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": str(root),
                   "PATH": str(stub) + os.pathsep + os.environ["PATH"], "MARKER": str(marker)}
            for scenario, reason in (("wrong-key", "signature mismatch"), ("unsigned", "signature mismatch"),
                                     ("wrong-sum", "signed archive checksum mismatch"), ("wrong-bytes", "archive bytes differ")):
                with self.subTest(scenario=scenario):
                    result = self.invoke(["prepare", "rpm"], env | {"SCENARIO": scenario})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(reason, result.stderr)
                    self.assertFalse(marker.exists())
                    self.assertEqual(list(root.glob("fedora-release-image.*")), [])

    def test_pins_and_local_transport(self):
        source = SCRIPT.read_text()
        self.assertIn("4F50A6114CD5C6976A7F1179655A4B02F577861E", source)
        self.assertIn("cfd51bdc8a26bc6f23c6993145e19e9a2be4c7af2aefa1f309c5e05e5beac197", source)
        self.assertIn("eb84cdfb60fba9acbe56091d4c7ac457924e34856122d47de46e1a9a9b710f36", source)
        self.assertIn("oci-archive:", source)
        self.assertIn("docker-daemon:", source)
        self.assertIn("image already exists; preserve preexisting state", source)
        self.assertIn("Unexpected Fedora image identity", source)
        self.assertNotIn("quay.io", source)
        self.assertNotIn("docker pull", source)


if __name__ == "__main__":
    unittest.main()
