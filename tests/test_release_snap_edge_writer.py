"""Protected Edge adapter and one-attempt sequencing contracts; no live I/O."""
from copy import deepcopy
from contextlib import redirect_stderr
import io
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import snap_edge_writer as writer
import test_release_snap as fixtures

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)
ID = "A" * 32
HEAD = "b" * 40


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.scope = {"packages": [ID], "channels": ["latest/edge"],
                      "permissions": sorted(writer.ACL), "expires": "2026-12-28T00:00:00Z"}
        self.channel = {"snap": {"name": "cfvigil", "id": ID, "private": False,
                                 "default-track": "latest",
                                 "channels": [{"name": "latest/edge", "track": "latest",
                                               "risk": "edge", "branch": None}]},
                        "channel-map": [], "revisions": []}
        self.endpoint = f"/dev/api/snaps/{ID}/history"
        self.data = {"/api/v2/tokens/whoami": self.scope,
                     "/api/v2/snaps/cfvigil/channel-map": self.channel,
                     self.endpoint: []}

    def read(self):
        return writer.read_inventory(self.data.__getitem__, now=NOW)

    def test_given_complete_empty_inventory_when_read_then_first_scope_is_observed(self):
        self.assertEqual(self.read(), {"snap_name": "cfvigil", "snap_id": ID,
                         "complete": True, "revisions": [], "edge_revision": None})

    def test_given_scope_mismatch_when_read_then_refuse(self):
        for key, bad in (("packages", None), ("packages", [ID, "B"*32]),
                         ("channels", ["latest/*"]), ("channels", ["latest/stable"]),
                         ("permissions", sorted(writer.ACL | {"package_update"})),
                         ("permissions", ["package_access"]), ("permissions", None),
                         ("expires", None), ("expires", "2026-12-26T00:00:00Z"),
                         ("expires", "2027-01-08T00:00:00Z"), ("expires", "invalid")):
            with self.subTest(key=key, bad=bad):
                old = self.scope[key]
                self.scope[key] = bad
                with self.assertRaises((ValueError, TypeError)):
                    self.read()
                self.scope[key] = old

    def test_given_complete_provider_utc_expiry_when_read_then_accepted(self):
        for value in ("2026-12-28T00:00:00", "2026-12-28T00:00:00Z",
                      "2026-12-28T00:00:00+00:00", "2026-12-28T00:00:00.123456",
                      "2027-01-03T00:00:00Z"):
            with self.subTest(value=value):
                self.scope["expires"] = value
                self.assertEqual(self.read()["revisions"], [])

    def test_given_invalid_or_out_of_scope_expiry_when_read_then_refused(self):
        cases = [
            (None, "store-expiry-null"), (123, "store-expiry-malformed"),
            ("2026-12-28", "store-expiry-malformed"),
            ("2026-12-28T00:00", "store-expiry-malformed"),
            ("2026-12-28 00:00:00", "store-expiry-malformed"),
            ("2026-12-28T00:00:00.1234567Z", "store-expiry-malformed"),
            ("2026-02-30T00:00:00Z", "store-expiry-malformed"),
            ("2026-12-28T00:00:00+01:00", "store-expiry-non-utc"),
            ("2026-12-28T00:00:00-00:00", "store-expiry-non-utc"),
            ("2026-12-27T00:00:00", "store-expiry-expired"),
            ("2026-12-26T23:59:59Z", "store-expiry-expired"),
            ("2027-01-03T00:00:00.000001Z", "store-expiry-over-bound"),
        ]
        for value, category in cases:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, f"^{category}$"):
                self.scope["expires"] = value
                self.read()
        del self.scope["expires"]
        with self.assertRaisesRegex(ValueError, "^store-expiry-missing$"):
            self.read()

    def test_given_default_history_when_read_then_no_query_or_second_page(self):
        requested = []
        def get(path):
            requested.append(path)
            return self.data[path]
        writer.read_inventory(get, now=NOW)
        self.assertEqual(requested, ["/api/v2/tokens/whoami",
                                    "/api/v2/snaps/cfvigil/channel-map", self.endpoint])
        for bad in ([{}] * 500, None, {"revisions": []}):
            self.data[self.endpoint] = bad
            with self.subTest(bad_type=type(bad)), self.assertRaisesRegex(ValueError, "^store-history-bound$"):
                writer.read_inventory(get, now=NOW)
        def unavailable(path):
            if path == self.endpoint:
                raise OSError("synthetic transport failure")
            return self.data[path]
        with self.assertRaises(OSError):
            writer.read_inventory(unavailable, now=NOW)

    def add_revision(self):
        row = {"revision": 7, "version": "1.1.1", "sha3-384": "a"*96, "size": 123,
               "grade": "stable", "confinement": "strict", "base": "core24",
               "architectures": ["amd64"], "status": "Published"}
        self.data[self.endpoint] = [{"revision": 7, "version": "1.1.1"}]
        self.data["/api/v2/snaps/cfvigil/revisions/7"] = {"revision": row}
        self.channel["revisions"] = [deepcopy(row)]
        self.channel["channel-map"] = [{"channel": "latest/edge", "architecture": "amd64",
                                         "revision": 7, "expiration-date": None,
                                         "progressive": {"paused": None, "percentage": None}}]
        return row

    def test_given_published_edge_when_read_then_exact_detail_is_bound(self):
        row = self.add_revision()
        self.assertEqual(self.read()["revisions"], [row])
        self.assertEqual(self.read()["edge_revision"], 7)

    def test_given_incomplete_conflicting_inventory_when_read_then_refuse(self):
        mutations = [
            lambda: self.data.update({self.endpoint: None}),
            lambda: self.data.update({self.endpoint: {"revisions": []}}),
            lambda: self.data.update({self.endpoint: [{}]*500}),
            lambda: self.data[self.endpoint].append({"revision": 7, "version": "1.1.1"}),
            lambda: self.data["/api/v2/snaps/cfvigil/revisions/7"]["revision"].update(version="1.1.0"),
            lambda: self.channel["revisions"][0].update(size=999),
            lambda: self.channel["channel-map"][0].update(revision=8),
            lambda: self.channel["channel-map"][0].update(architecture="arm64"),
            lambda: self.channel["channel-map"][0].update(progressive={"percentage": 10}),
            lambda: self.channel["snap"].update(private=True),
            lambda: self.channel["snap"].update(name="other"),
            lambda: self.channel.update(revisions=[]),
            lambda: self.channel["snap"].update(channels=[]),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                self.setUp()
                self.add_revision()
                mutate()
                with self.assertRaises((ValueError, TypeError, KeyError)):
                    self.read()


class AttemptTests(unittest.TestCase):
    def test_given_exact_first_run_when_checked_then_only_main_is_admitted(self):
        record = {"display_title": writer.TITLE+"17", "id": 19, "run_attempt": 1,
                  "event": "workflow_dispatch", "head_branch": "main", "head_sha": HEAD,
                  "path": writer.WORKFLOW+"@refs/heads/main",
                  "head_repository": {"full_name": writer.REPOSITORY}}
        endpoint = f"repos/{writer.REPOSITORY}/actions/workflows/snap-edge.yml/runs?per_page=100"
        ref = f"repos/{writer.REPOSITORY}/git/ref/heads/main"
        listing = {"total_count": 1, "workflow_runs": [record]}
        state = {endpoint: listing, ref: {"ref": "refs/heads/main",
                                          "object": {"type": "commit", "sha": HEAD}}}
        def verify(attempt="1"):
            writer.first_attempt(state.__getitem__, "17", "19", HEAD, attempt=attempt)
        verify()
        with self.assertRaises(ValueError):
            verify("2")
        for key, bad in (("run_attempt", 2), ("head_branch", "dev"), ("head_sha", "c"*40),
                         ("path", "other.yml"), ("display_title", "unrelated")):
            old = record[key]
            record[key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify()
            record[key] = old
        listing["total_count"] = 2
        with self.assertRaises(ValueError):
            verify()
        listing["workflow_runs"].append(deepcopy(record) | {"id": 18})
        with self.assertRaises(ValueError):
            verify()
        listing["workflow_runs"].pop()
        listing["total_count"] = 1
        state[ref]["object"]["sha"] = "c"*40
        with self.assertRaises(ValueError):
            verify()

    def test_given_first_attempt_when_submission_ambiguous_then_no_second_send(self):
        calls = []
        first = {"status": "first-submission-candidate", "version": "1.1.1"}
        uncertain = {"status": "submission-uncertain"}
        def upload(path):
            calls.append(path)
            raise OSError("synthetic transport failure")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(writer, "reconcile_edge", side_effect=[first, first, uncertain]) as gate:
                result = writer.submit_first("17", Path(tmp), Path(tmp)/"manifest.json",
                           api=None, pointer=None, inventory=None, upload=upload, guard=lambda: None)
                self.assertEqual(result, uncertain)
                self.assertEqual(calls, [Path(tmp)/"cfvigil_1.1.1_amd64.snap"])
                self.assertEqual([x.kwargs["prior_attempt"] for x in gate.call_args_list],
                                 ["never-attempted", "never-attempted", "possible-attempt"])

    def test_given_existing_or_changed_input_when_submit_then_no_mutation(self):
        first = {"status": "first-submission-candidate", "version": "1.1.1"}
        for decisions in ([{"status": "review-pending"}], [first, {"status": "submission-uncertain"}]):
            calls = []
            with patch.object(writer, "reconcile_edge", side_effect=decisions):
                with self.assertRaises(ValueError):
                    writer.submit_first("17", Path("."), Path("manifest.json"), api=None,
                        pointer=None, inventory=None, upload=calls.append, guard=lambda: None)
            self.assertEqual(calls, [])


    def test_given_exact_frozen_fixture_when_uploaded_then_real_classifier_reconciles(self):
        fixture = fixtures.ProtectedSnapTransport()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        api, _, public, manifest, _ = fixture.admission_fixture()
        before = fixture.edge_inventory()
        after = fixture.edge_inventory(status="Published", edge=12)
        current = [before]
        calls = []
        def upload(path):
            calls.append(path)
            current[0] = after
        result = writer.submit_first(fixtures.RUN, fixture.folder, manifest,
                            api=api.__getitem__, pointer=lambda _: json.dumps(public).encode(),
                            inventory=lambda: current[0], upload=upload, guard=lambda: None)
        self.assertEqual(result["status"], "edge-pair-required")
        self.assertEqual(result["revision"], "12")
        self.assertFalse(result["signed_install_verified"])
        self.assertEqual(calls, [fixture.package])
        with self.assertRaises(ValueError):
            writer.submit_first(fixtures.RUN, fixture.folder, manifest,
                api=api.__getitem__, pointer=lambda _: json.dumps(public).encode(),
                inventory=lambda: current[0], upload=upload, guard=lambda: None)
        self.assertEqual(calls, [fixture.package])


class UploadAdapterTests(unittest.TestCase):
    def test_given_package_when_upload_called_then_one_edge_command_and_no_other_credentials(self):
        env = {writer.CREDENTIAL: "synthetic-store-credential", "GH_TOKEN": "synthetic-gh",
               "SNAPCRAFT_STORE_AUTH": "synthetic-override", "PATH": "/usr/bin"}
        with patch.dict(os.environ, env, clear=True), patch.object(writer.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0)) as run:
            writer.upload_once(Path("/candidate/cfvigil_1.1.1_amd64.snap"))
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/snap/bin/snapcraft", "upload",
                                  "/candidate/cfvigil_1.1.1_amd64.snap", "--release", "latest/edge"])
        self.assertEqual(kwargs["env"], {"PATH": "/usr/bin", writer.CREDENTIAL: env[writer.CREDENTIAL],
                                         "CRAFT_STORE_RETRIES": "0"})
        self.assertEqual(kwargs["timeout"], 600)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)


class PreflightDiagnosticTests(unittest.TestCase):
    def test_given_provider_errors_when_preflight_then_only_allowlisted_category(self):
        env = {"GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_REPOSITORY": writer.REPOSITORY}
        for error, expected in ((ValueError("store-expiry-non-utc"), "store-expiry-non-utc"),
                                (ValueError("store-read-history-status"), "store-read-history-status"),
                                (ValueError("synthetic private provider payload"), "store-preflight-refused"),
                                (OSError("synthetic private transport payload"), "store-preflight-refused")):
            with self.subTest(expected=expected), patch.dict(os.environ, env, clear=True), \
                    patch.object(sys, "argv", ["writer", "--preflight"]), \
                    patch.object(writer, "client_reader", side_effect=error):
                stderr = io.StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as result:
                    writer.main()
                self.assertEqual(result.exception.code, 2)
                self.assertEqual(stderr.getvalue(), f"Protected Edge read-only preflight refused: {expected}.\n")


class WorkflowTests(unittest.TestCase):
    def test_given_workflow_when_reviewed_then_no_automatic_mutation_or_broad_permission(self):
        root = Path(__file__).resolve().parents[1]
        workflow = yaml.load((root/".github/workflows/snap-edge.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        self.assertEqual(workflow["permissions"], {"contents": "read", "actions": "read"})
        self.assertEqual(workflow["concurrency"]["cancel-in-progress"], "false")
        job = workflow["jobs"]["edge"]
        self.assertEqual(job["if"], "github.ref == 'refs/heads/main' && github.run_attempt == 1")
        self.assertEqual(job["environment"], "cfvigil-snap-edge")
        steps = job["steps"]
        credential_steps = [s for s in steps if "SNAPCRAFT_STORE_CREDENTIALS" in s.get("env", {})]
        self.assertEqual([s["if"] for s in credential_steps],
                         ["inputs.mode == 'preflight'", "inputs.mode == 'submit'"])
        self.assertEqual(len([s for s in credential_steps if "--run-id" in s["run"]]), 1)
