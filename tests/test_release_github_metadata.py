"""Offline text-only release metadata reconciliation."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from github_release_metadata import body, deliver


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.note = "Improved download verification."
        self.row = {"tag_name": "v1.2.3", "name": "CFVigil v1.2.3",
                    "body": body("1.2.3", self.note), "draft": False,
                    "prerelease": False, "assets": [], "published_at": "fixture"}
        self.rows = []
        self.created = 0

    def call(self, *args):
        if args[0] == "api":
            return 0, json.dumps(self.rows).encode()
        if args[:2] != ("release", "create"):
            raise AssertionError("Unexpected provider operation")
        self.created += 1
        self.assertIn("--verify-tag", args)
        self.assertEqual(Path(args[args.index("--notes-file") + 1]).read_text(), self.row["body"])
        self.rows = [self.row.copy()]
        return 1, b""  # provider accepted despite ambiguous CLI result

    def test_create_and_read_back_then_idempotent_retry(self):
        deliver(self.call, "owner/repo", "1.2.3", self.note)
        deliver(self.call, "owner/repo", "1.2.3", self.note)
        self.assertEqual(self.created, 1)
        self.assertIn("Windows NSIS is unsigned.", self.row["body"])
        self.assertIn(self.note, self.row["body"])
        self.assertIn("Linux TAR.GZ: https://download.morozhenko.com/dist/CFVigil/linux/CFVigil-1.2.3-linux-x64.tar.gz", self.row["body"])
        self.assertIn("Linux RPM: https://download.morozhenko.com/dist/CFVigil/linux/cf-vigil-1.2.3-1.x86_64.rpm", self.row["body"])

    def test_conflicting_release_blocks_all_mutation(self):
        for change in ({"body": "different"}, {"draft": True},
                       {"assets": [{"name": "binary"}]}, {"published_at": None}):
            self.rows = [self.row | change]
            with self.subTest(change=change), self.assertRaises(ValueError):
                deliver(self.call, "owner/repo", "1.2.3", self.note)
        self.rows = [self.row, self.row.copy()]
        with self.assertRaises(ValueError):
            deliver(self.call, "owner/repo", "1.2.3", self.note)
        self.assertEqual(self.created, 0)

    def test_delayed_readback(self):
        replies = iter([(0, b"[]"), (0, b"[]"), (1, b""), (0, json.dumps([self.row]).encode())])
        def delayed(*args):
            return next(replies) if args[0] == "api" else self.call(*args)
        with patch("github_release_metadata.time.sleep") as sleep:
            deliver(delayed, "owner/repo", "1.2.3", self.note)
        self.assertEqual(self.created, 1)
        self.assertEqual(sleep.call_count, 2)

    def test_readback_exhaustion(self):
        def missing(*args):
            return (0, b"[]") if args[0] == "api" else self.call(*args)
        with patch("github_release_metadata.time.sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "readback not confirmed"):
                deliver(missing, "owner/repo", "1.2.3", self.note)
        self.assertEqual(self.created, 1)
        self.assertEqual(sleep.call_count, 4)

    def test_inventory_denied_does_not_create(self):
        calls = []
        def denied(*args):
            calls.append(args)
            return 1, b""
        with self.assertRaises(ValueError):
            deliver(denied, "owner/repo", "1.2.3", self.note)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "api")


if __name__ == "__main__":
    unittest.main()
