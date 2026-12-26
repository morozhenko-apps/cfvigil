"""Offline Snap protected release selection, exact transport and signed-pair gate."""
from copy import deepcopy
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import snap_release as release
from snap_release_admission import select, verify_inputs, verify_pair
from snap_edge_admission import reconcile_edge, normalize_inventory, classify, candidate_sha3
from public_release_manifest import BASE, registry, SNAP_PAIR
from io import BytesIO
import test_release_r2 as r2_fixtures
import r2_release as r2
from snap_r2_release import publish_pair

VERSION, COMMIT, RUN = "1.2.3", "a" * 40, "17"
REPO = "morozhenko-apps/cfvigil"
SNAP_NAME = release.package_name(VERSION)


class ProtectedSnapTransport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "snap"
        self.folder.mkdir()
        self.package = self.folder / SNAP_NAME
        self.package.write_bytes(b"synthetic-package-for-contract-only")
        self.state = release.candidate_state(self.folder, VERSION, COMMIT)
        self.item = self.state["files"][0]
        (self.folder / "candidate.json").write_text(json.dumps(self.state))
        (self.folder / (SNAP_NAME + ".sha256")).write_text(f"{self.item['sha256']}  {SNAP_NAME}\n")

    def test_given_selection_when_read_then_exact_boolean_only(self):
        path = self.root / "config.json"
        for value in (True, False):
            path.write_text(json.dumps({"schema": 1, "enabled": value}))
            self.assertIs(release.selected(path), value)
        for invalid in ({"schema": True, "enabled": True}, {"schema": 1, "enabled": 1},
                        {"schema": 2, "enabled": False}, {"schema": 1},
                        {"schema": 1, "enabled": False, "extra": 1}, None, []):
            with self.subTest(invalid=invalid):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError): release.selected(path)
        path.write_text('{"schema":1,"enabled":true,"enabled":false}')
        with self.assertRaises(ValueError): release.selected(path)
        link = self.root / "link.json"
        link.symlink_to(path)
        with self.assertRaises(ValueError): release.selected(link)
        self.assertFalse(release.selected())

    def test_given_sealed_artifact_when_snapshot_then_exact_bytes_and_id(self):
        files = release.snapshot(self.folder, VERSION, COMMIT)
        self.assertEqual(set(files), {"snap/" + SNAP_NAME, "snap/" + SNAP_NAME + ".sha256", "snap/candidate.json"})
        self.assertEqual(files["snap/" + SNAP_NAME], {"size": self.item["size"], "sha256": self.item["sha256"]})
        for field, value in (("grade", "devel"), ("confinement", "classic"), ("signed", True),
                             ("signed", 0), ("schema", True), ("version", "9.0.0"), ("commit", "b"*40)):
            with self.subTest(field=field, value=value):
                (self.folder / "candidate.json").write_text(json.dumps(self.state | {field: value}))
                with self.assertRaises(ValueError): release.snapshot(self.folder, VERSION, COMMIT)
        (self.folder / "candidate.json").write_text(json.dumps(self.state))
        extra = self.folder / "unexpected.assert"
        extra.write_text("fixture")
        with self.assertRaises(ValueError): release.snapshot(self.folder, VERSION, COMMIT)
        extra.unlink()
        self.package.write_bytes(b"different package")
        with self.assertRaises(ValueError): release.snapshot(self.folder, VERSION, COMMIT)

    def admission_fixture(self):
        required, optional, _ = registry("CFVigil", VERSION, None)
        items = required | {key:value for key,value in optional.items() if key not in SNAP_PAIR}
        public = {"schema": 2, "product": "CFVigil", "version": VERSION, "tag": "v"+VERSION,
                  "commit": COMMIT, "revision": None, "published_at": None, "release_notes": None,
                  "files": [dict(platform=k[0], arch=k[1], flavor=k[2], format=k[3], url=BASE+"CFVigil/"+v,
                                 size=12, sha256="b"*64) for k,v in items.items()]}
        run = dict(id=int(RUN),status="completed",conclusion="success",event="push",
                   path=".github/workflows/protected-release.yml@refs/tags/v"+VERSION,
                   head_repository={"full_name":REPO},head_sha=COMMIT,head_branch="v"+VERSION)
        ref = dict(ref="refs/tags/v"+VERSION,object={"type":"commit","sha":COMMIT})
        rows = [dict(id=101,name="cfvigil-release-snap",expired=False,workflow_run=dict(id=int(RUN),head_sha=COMMIT)),
                dict(id=102,name="cfvigil-release-manifest",expired=False,workflow_run=dict(id=int(RUN),head_sha=COMMIT))]
        endpoint = f"repos/{REPO}/actions/runs/{RUN}/artifacts?per_page=100"
        api = {f"repos/{REPO}/actions/runs/{RUN}":run, f"repos/{REPO}/git/ref/tags/v{VERSION}":ref,
               endpoint:dict(total_count=2,artifacts=rows)}
        manifest = self.root / "manifest.json"
        frozen = dict(schema=1,product="CFVigil",version=VERSION,tag="v"+VERSION,source_revision=COMMIT,
                      run_id=RUN,selected_targets=["linux","windows","snap"],disabled_targets=[],
                      platforms={"linux":{"artifact_id":"201","verified":True,"files":{}},
                                 "windows":{"artifact_id":"202","verified":True,"files":{}},
                                 "snap":{"artifact_id":"101","verified":True,
                                 "files":release.snapshot(self.folder, VERSION, COMMIT)}},
                      destinations={"r2":{},"github-release":{},"snap-store":{}})
        for item in public["files"]:
            relative = item["url"].removeprefix(BASE+"CFVigil/")
            frozen["platforms"][item["platform"]]["files"][relative] = {"size":item["size"],"sha256":item["sha256"]}
        manifest.write_text(json.dumps(frozen))
        return api, endpoint, public, manifest, frozen

    def test_given_exact_successful_tag_when_admitted_then_only_frozen_snap(self):
        api, _, public, manifest, _ = self.admission_fixture()
        _, chosen, package = verify_inputs(RUN, self.folder, manifest, api=api.__getitem__,
                                            pointer=lambda _:json.dumps(public).encode())
        self.assertEqual(chosen, {"cfvigil-release-snap":101,"cfvigil-release-manifest":102})
        self.assertEqual(package, {"size":self.item["size"],"sha256":self.item["sha256"]})

    def test_given_wrong_or_expired_artifact_when_selected_then_refuse(self):
        for label in ("expired", "wrong-source", "wrong-run", "duplicate-name", "duplicate-id",
                      "missing-transport", "wrong-count"):
            with self.subTest(label=label):
                api, endpoint, public, _, _ = self.admission_fixture()
                listing = api[endpoint]; rows=listing["artifacts"]
                if label=="expired": rows[0]["expired"] = True
                if label=="wrong-source": rows[0]["workflow_run"]["head_sha"] = "b"*40
                if label=="wrong-run": rows[0]["workflow_run"]["id"] = 18
                if label=="duplicate-name": rows[1]["name"] = rows[0]["name"]
                if label=="duplicate-id": rows[1]["id"] = rows[0]["id"]
                if label=="missing-transport": rows.pop(); listing["total_count"] = 1
                if label=="wrong-count": listing["total_count"] = 3
                with self.assertRaises(ValueError): select(RUN,api=api.__getitem__,pointer=lambda _:json.dumps(public).encode())

    def test_given_frozen_diff_or_pointer_race_when_admitted_then_refuse(self):
        api, _, public, manifest, frozen = self.admission_fixture()
        for label in ("source", "snap-id", "disabled", "bytes", "verified-int", "native-bytes"):
            with self.subTest(label=label):
                invalid = deepcopy(frozen)
                if label=="source": invalid["source_revision"] = "b"*40
                if label=="snap-id": invalid["platforms"]["snap"]["artifact_id"] = "999"
                if label=="disabled": invalid["disabled_targets"] = ["snap"]
                if label=="bytes": invalid["platforms"]["snap"]["files"]["snap/"+SNAP_NAME]["sha256"] = "b"*64
                if label=="verified-int": invalid["platforms"]["snap"]["verified"] = 1
                if label=="native-bytes": invalid["platforms"]["linux"]["files"][f"linux/cfvigil_{VERSION}_amd64.deb"]["sha256"] = "c"*64
                manifest.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError): verify_inputs(RUN,self.folder,manifest,api=api.__getitem__,pointer=lambda _:json.dumps(public).encode())
        manifest.write_text(json.dumps(frozen))
        values=iter((json.dumps(public).encode(),b"different"))
        with self.assertRaises(ValueError): verify_inputs(RUN,self.folder,manifest,api=api.__getitem__,pointer=lambda _:next(values))

    def pair_fixture(self):
        folder = self.root / "pair"
        folder.mkdir(exist_ok=True)
        package = folder / "cfvigil_12.snap"
        package.write_bytes(self.package.read_bytes())
        sha3=base64.urlsafe_b64encode(hashlib.sha3_384(package.read_bytes()).digest()).decode()
        snapid="A"*32
        revision=f"type: snap-revision\nsnap-sha3-384: {sha3}\nsnap-size: {self.item['size']}\nsnap-revision: 12\nsnap-id: {snapid}\n\nsynthetic-signature-not-cryptographic"
        declaration=f"type: snap-declaration\nseries: 16\nsnap-id: {snapid}\nsnap-name: cfvigil\n\nsynthetic-signature-not-cryptographic"
        assertion = folder / "cfvigil_12.assert"
        assertion.write_text(revision+"\n\n"+declaration+"\n")
        calls=[]
        def run(args):
            calls.append(args)
            if args[:3]==["sudo","snap","ack"]: return ""
            if args[:3]==["snap","known","snap-revision"]: return revision
            if args[:3]==["snap","known","snap-declaration"]:return declaration
            raise AssertionError(args)
        return folder, package, assertion, revision, declaration, calls, run

    def test_given_matching_bytes_and_trusted_records_when_checked_then_pair_bound(self):
        folder, _, assertion, _, _, calls, run = self.pair_fixture()
        result=verify_pair(folder,{"size":self.item["size"],"sha256":self.item["sha256"]},"12",run=run)
        self.assertEqual(result["revision"],"12")
        self.assertEqual(result["assertion"]["sha256"],hashlib.sha256(assertion.read_bytes()).hexdigest())
        self.assertEqual(calls[0][:3],["sudo","snap","ack"])
        self.assertEqual([x[:3] for x in calls[1:]],[['snap','known','snap-revision'],['snap','known','snap-declaration']])

    def test_given_stale_assertion_or_different_bytes_when_checked_then_no_admission(self):
        frozen={"size":self.item["size"],"sha256":self.item["sha256"]}
        for label in ("different-package","missing-assertion","untrusted","wrong-revision","wrong-name","wrong-size","duplicate-header","unrelated-bundle"):
            with self.subTest(label=label):
                folder, package, assertion, revision, declaration, calls, run=self.pair_fixture()
                if label=="different-package": package.write_bytes(b"changed")
                if label=="missing-assertion": assertion.unlink()
                if label=="unrelated-bundle": assertion.write_text("unrelated-signed-assertion")
                def bad_runner(args):
                    if label=="untrusted" and args[:3]==["sudo","snap","ack"]: raise ValueError("bad signature")
                    if label=="wrong-revision" and args[:3]==["snap","known","snap-revision"]:return revision.replace("snap-revision: 12","snap-revision: 13")
                    if label=="wrong-size" and args[:3]==["snap","known","snap-revision"]:return revision.replace(f"snap-size: {self.item['size']}","snap-size: 4")
                    if label=="duplicate-header" and args[:3]==["snap","known","snap-revision"]:return revision.replace("type: snap-revision","type: snap-revision\ntype: snap-revision")
                    if label=="wrong-name" and args[:3]==["snap","known","snap-declaration"]:return declaration.replace("snap-name: cfvigil","snap-name: other")
                    return run(args)
                with self.assertRaises(ValueError): verify_pair(folder,frozen,"12",run=bad_runner)
                if label in ("different-package","missing-assertion"): self.assertEqual(calls,[])

    def edge_inventory(self, *, status=None, edge=None, **changes):
        rows = []
        if status is not None:
            rows.append({"revision": 12, "version": VERSION,
                         "sha3-384": hashlib.sha3_384(self.package.read_bytes()).hexdigest(),
                         "size": self.item["size"], "grade": "stable", "confinement": "strict",
                         "base": "core24", "architectures": ["amd64"], "status": status} | changes)
        return {"snap_name": "cfvigil", "snap_id": "A"*32, "complete": True,
                "revisions": rows, "edge_revision": edge}

    def edge_gate(self, inventory, *, prior="unknown", signed_folder=None, run=None,
                  read_inventory=None, pointer=None, fixture=None):
        api, _, public, manifest, _ = fixture or self.admission_fixture()
        return reconcile_edge(RUN, self.folder, manifest, api=api.__getitem__,
                              pointer=pointer or (lambda _:json.dumps(public).encode()),
                              read_inventory=read_inventory or (lambda:inventory), prior_attempt=prior,
                              signed_folder=signed_folder, run=run)

    def test_given_complete_absence_when_first_attempt_proven_then_advisory_only(self):
        inventory = self.edge_inventory()
        for prior, expected in (("never-attempted", "first-submission-candidate"),
                                ("possible-attempt", "submission-uncertain"),
                                ("unknown", "submission-uncertain")):
            with self.subTest(prior=prior):
                calls=[]
                result = self.edge_gate(inventory, prior=prior, read_inventory=lambda:(calls.append(1) or inventory))
                self.assertEqual(result, {"version":VERSION,
                    "package":{"size":self.item["size"],"sha256":self.item["sha256"]},
                    "snap_sha3_384":hashlib.sha3_384(self.package.read_bytes()).hexdigest(),
                    "status":expected,"revision":None,"signed_install_verified":False})
                self.assertEqual(calls,[1,1])
        previous=self.edge_inventory(status="Published",edge=12,version="1.2.2",**{"sha3-384":"1"*96})
        self.assertEqual(self.edge_gate(previous,prior="possible-attempt")["status"],"submission-uncertain")
        self.assertEqual(self.edge_gate(previous,prior="never-attempted")["status"],"first-submission-candidate")
        for invalid in (None,True,"", "retry"):
            with self.subTest(prior=invalid),self.assertRaises(ValueError):
                self.edge_gate(inventory,prior=invalid)

    def test_given_matching_store_revision_when_seen_then_read_only_disposition(self):
        for observed, edge, expected in (("ManualReviewPending",None,"review-pending"),
                                         ("NeedsInformation",None,"review-pending"),
                                         ("AutomaticallyRejected",None,"revision-rejected"),
                                         ("Rejected",None,"revision-rejected"),
                                         ("Unpublished",None,"revision-not-edge"),
                                         ("Published",None,"revision-not-edge"),
                                         ("Published",12,"edge-pair-required")):
            for prior in ("never-attempted","possible-attempt","unknown"):
                with self.subTest(observed=observed,prior=prior):
                    result=self.edge_gate(self.edge_inventory(status=observed,edge=edge),prior=prior)
                    self.assertEqual((result["status"],result["revision"]),(expected,"12"))
                    self.assertFalse(result["signed_install_verified"])
                    self.assertNotIn("pair",result)

    def test_given_matching_edge_pair_when_checked_then_exact_signed_pair_not_install_claim(self):
        folder, _, assertion, _, _, calls, run = self.pair_fixture()
        result=self.edge_gate(self.edge_inventory(status="Published",edge=12),signed_folder=folder,run=run)
        self.assertEqual(result["status"],"edge-pair-verified")
        self.assertEqual(result["revision"],"12")
        self.assertEqual(result["pair"],{"revision":"12",
            "snap":{"size":self.item["size"],"sha256":self.item["sha256"]},
            "assertion":{"size":assertion.stat().st_size,"sha256":hashlib.sha256(assertion.read_bytes()).hexdigest()}})
        self.assertFalse(result["signed_install_verified"])
        self.assertEqual([x[:3] for x in calls],[["sudo","snap","ack"],["snap","known","snap-revision"],["snap","known","snap-declaration"]])
        wrong=self.edge_inventory(status="Published",edge=12);wrong["snap_id"]="B"*32
        with self.assertRaisesRegex(ValueError,"signed-revision-identity"):
            self.edge_gate(wrong,signed_folder=folder,run=run)
        calls.clear()
        for inventory in (self.edge_inventory(),self.edge_inventory(status="Unpublished"),
                          self.edge_inventory(status="ManualReviewPending"),self.edge_inventory(status="Published")):
            with self.assertRaisesRegex(ValueError,"edge-pair-not-admitted"):
                self.edge_gate(inventory,signed_folder=folder,run=run)
        self.assertEqual(calls,[])
        with self.assertRaisesRegex(ValueError,"edge-pair-not-admitted"):
            self.edge_gate(self.edge_inventory(status="Published",edge=12),signed_folder=folder)

    def test_given_conflicting_or_newer_revisions_when_reconciled_then_refuse(self):
        for field,value in (("sha3-384","b"*96),("size",self.item["size"]+1),
                            ("grade","devel"),("confinement","classic"),("base","core22"),
                            ("version","1.2.4"),("version","1.2.2")):
            with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                self.edge_gate(self.edge_inventory(status="Published",edge=12,**{field:value}))
        duplicate=self.edge_inventory(status="Published",edge=12)
        duplicate["revisions"].append(duplicate["revisions"][0]|{"revision":13})
        with self.assertRaisesRegex(ValueError,"store-ambiguous-version"):
            self.edge_gate(duplicate)
        newer=self.edge_inventory(status="Published",edge=12)
        newer["revisions"].append(newer["revisions"][0]|{"revision":13,"version":"2.0.0","sha3-384":"a"*96})
        with self.assertRaisesRegex(ValueError,"store-newer-version"):
            self.edge_gate(newer)

    def test_given_partial_malformed_or_wrong_store_inventory_when_read_then_refuse(self):
        base=self.edge_inventory(status="Published",edge=12)
        for field,value in (("complete",False),("complete",1),("snap_name","another"),
                            ("snap_id","invalid"),("revisions",None),("revisions",[{}]),
                            ("revisions",[base["revisions"][0]]*501),("edge_revision",True),
                            ("edge_revision",13),("edge_revision","12")):
            with self.subTest(field=field,value=str(value)[:30]),self.assertRaises(ValueError):
                normalize_inventory(base|{field:value})
        for field in base:
            with self.subTest(missing=field),self.assertRaises(ValueError):
                normalize_inventory({k:v for k,v in base.items() if k!=field})
        with self.assertRaises(ValueError):normalize_inventory(base|{"extra":1})
        for field,value in (("revision",True),("revision",0),("revision",-1),("revision",10**16),
                            ("version","1.2"),("version","1.02.3"),("version","1.2.3-beta"),
                            ("sha3-384","z"*96),("sha3-384","a"*95),("size",True),("size",0),
                            ("size",350*1024*1024+1),("grade",None),("confinement",[]),
                            ("base","other"),("architectures",["arm64"]),("architectures",["amd64","arm64"]),
                            ("status","Unknown"),("status","Unpublished")):
            with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                normalize_inventory(base|{"revisions":[base["revisions"][0]|{field:value}]})
        for field in base["revisions"][0]:
            item={k:v for k,v in base["revisions"][0].items() if k!=field}
            with self.subTest(missing=field),self.assertRaises(ValueError):
                normalize_inventory(base|{"revisions":[item]})
        with self.assertRaises(ValueError):normalize_inventory(base|{"revisions":base["revisions"]*2})

    def test_given_readback_race_when_reconciled_then_refuse_but_order_is_not_identity(self):
        baseline=self.edge_inventory(status="Published",edge=12)
        second=deepcopy(baseline);second["edge_revision"]=None
        values=iter((baseline,second))
        with self.assertRaisesRegex(ValueError,"edge-inventory-changed"):
            self.edge_gate(baseline,read_inventory=lambda:next(values))
        baseline["revisions"].append(baseline["revisions"][0]|{"revision":11,"version":"1.0.0","sha3-384":"b"*96})
        second=deepcopy(baseline);second["revisions"].reverse()
        values=iter((baseline,second))
        self.assertEqual(self.edge_gate(baseline,read_inventory=lambda:next(values))["status"],"edge-pair-required")
        # Mutation of a caller-owned dict cannot mutate an admitted observation.
        observed=normalize_inventory(baseline);baseline["revisions"][0]["status"]="Rejected"
        self.assertEqual(observed.revisions[-1].status,"Published")

    def test_given_frozen_input_or_pointer_changes_when_reconciled_then_refuse(self):
        inventory=self.edge_inventory()
        fixture=self.admission_fixture();api,endpoint,public,manifest,_=fixture
        api[endpoint]["artifacts"][0]["expired"]=True
        calls=[]
        with self.assertRaises(ValueError):self.edge_gate(inventory,fixture=fixture,read_inventory=lambda:(calls.append(1) or inventory))
        self.assertEqual(calls,[])
        fixture=self.admission_fixture();raw=json.dumps(fixture[2]).encode();values=iter((raw,raw,b"changed"))
        with self.assertRaisesRegex(ValueError,"edge-pointer-changed"):
            self.edge_gate(inventory,fixture=fixture,pointer=lambda _:next(values))
        original=self.package.read_bytes();calls=[]
        def changed_inventory():
            calls.append(1)
            if len(calls)==2:self.package.write_bytes(b"x"*len(original))
            return inventory
        with self.assertRaisesRegex(ValueError,"edge-frozen-package-bytes"):
            self.edge_gate(inventory,read_inventory=changed_inventory)
        self.package.write_bytes(original)
        for frozen in ({"size":True,"sha256":self.item["sha256"]},{"size":len(original),"sha256":"a"*64}):
            with self.assertRaises(ValueError):candidate_sha3(self.package,frozen)
        link=self.root/"candidate-link.snap";link.symlink_to(self.package)
        with self.assertRaises(ValueError):candidate_sha3(link,self.item)

    def test_given_signed_pair_changes_after_verified_when_reconciled_then_refuse(self):
        folder, _, assertion, _, _, calls, run=self.pair_fixture()
        inventory=self.edge_inventory(status="Published",edge=12);reads=[]
        def changed_pair():
            reads.append(1)
            if len(reads)==2:assertion.write_text("changed after verification")
            return inventory
        with self.assertRaisesRegex(ValueError,"edge-pair-changed"):
            self.edge_gate(inventory,read_inventory=changed_pair,signed_folder=folder,run=run)

    def writer_fixture(self, client=None):
        api, _, public, manifest, frozen = self.admission_fixture()
        client = client or r2_fixtures.UploadSafetyTests.FakeS3()
        for item in public["files"]:
            content = ("native-fixture-" + item["format"]).encode()
            item["size"] = len(content); item["sha256"] = hashlib.sha256(content).hexdigest()
            relative = item["url"].removeprefix(r2.BASE)
            client.objects[r2.PREFIX+relative] = (content,{"sha256":item["sha256"]})
            frozen["platforms"][item["platform"]]["files"][relative] = {"size":item["size"],"sha256":item["sha256"]}
        manifest.write_text(json.dumps(frozen))
        raw=(json.dumps(public,indent=2,sort_keys=True)+"\n").encode()
        client.objects[r2.PREFIX+"latest.json"]=(raw,{"sha256":hashlib.sha256(raw).hexdigest()})
        pair, _, _, _, _, _, signed_run = self.pair_fixture()
        def stream(url):
            return BytesIO(client.objects[r2.PREFIX+url.removeprefix(r2.BASE)][0])
        installed = False
        def run(args):
            nonlocal installed
            if args==["snap","debug","confinement"]: return "strict"
            if args==["snap","list"]:
                return "Name Version Rev Tracking Publisher Notes\n" + (f"cfvigil {VERSION} 12 - fixture -\n" if installed else "")
            if args[:3]==["sudo","snap","install"]:
                installed=True; return ""
            if args[:3]==["sudo","snap","remove"]:
                self.assertTrue(installed); installed=False; return ""
            return signed_run(args)
        return client, public, raw, api, manifest, pair, stream, run

    def writer(self, fixture, *, stream=None, run=None):
        client, _, _, api, manifest, pair, public_stream, command = fixture
        return publish_pair(client,RUN,self.folder,manifest,pair,"12",self.root,
                            api=api.__getitem__,public_stream=stream or public_stream,run=run or command)

    def test_given_verified_pair_when_published_then_only_atomic_append_and_retry_read_only(self):
        fixture=self.writer_fixture(); client, prior, _, _, _, _, _, _=fixture
        result=self.writer(fixture)
        self.assertEqual(result["status"],"verified")
        keys=[key for _,key,_ in client.writes]
        expected=[r2.PREFIX+f"linux/cfvigil_{VERSION}_amd64.snap",r2.PREFIX+f"linux/cfvigil_{VERSION}_amd64.assert",r2.PREFIX+"latest.json"]
        self.assertEqual(keys,expected)
        actual=json.loads(client.objects[expected[-1]][0])
        self.assertEqual(actual | {"files":actual["files"][:-2]},prior)
        self.assertEqual([x["format"] for x in actual["files"][-2:]],["snap","snap-assert"])
        self.assertEqual(self.writer(fixture)["status"],"already-verified")
        self.assertEqual([key for _,key,_ in client.writes],expected)

    def test_given_retained_bytes_conflict_or_unsigned_native_install_when_published_then_no_writes(self):
        fixture=self.writer_fixture(); client, prior, _, _, _, _, stream, run=fixture
        native_url=prior["files"][0]["url"]
        def wrong_public(url):
            return BytesIO(b"wrong") if url==native_url else stream(url)
        with self.assertRaises(ValueError):self.writer(fixture,stream=wrong_public)
        self.assertEqual(client.writes,[])
        def bad_install(args):
            if args[:3]==["sudo","snap","install"]:raise ValueError("signature rejected")
            return run(args)
        with self.assertRaises(ValueError):self.writer(fixture,run=bad_install)
        self.assertEqual(client.writes,[])
        key=r2.PREFIX+f"linux/cfvigil_{VERSION}_amd64.assert"
        client.objects[key]=(b"other",{"sha256":"c"*64})
        with self.assertRaises(ValueError):self.writer(fixture)
        self.assertEqual(client.writes,[])

    def test_given_partial_pair_write_when_retried_then_prior_pointer_preserved_until_both_verified(self):
        class Interrupted(r2_fixtures.UploadSafetyTests.FakeS3):
            interrupt=True
            def put_object(self, **kwargs):
                if kwargs["Key"].endswith(".assert") and self.interrupt:
                    raise ValueError("synthetic interrupted upload")
                return super().put_object(**kwargs)
        client=Interrupted();fixture=self.writer_fixture(client); prior_raw=fixture[2]
        with self.assertRaises(ValueError):self.writer(fixture)
        self.assertEqual(client.objects[r2.PREFIX+"latest.json"][0],prior_raw)
        self.assertEqual(len(client.writes),1)
        client.interrupt=False
        self.assertEqual(self.writer(fixture)["status"],"verified")
        self.assertEqual(len(client.writes),3)

    def test_given_pointer_changes_after_pair_started_when_amending_then_no_overwrite(self):
        class Racing(r2_fixtures.UploadSafetyTests.FakeS3):
            def put_object(self, **kwargs):
                result=super().put_object(**kwargs)
                if kwargs["Key"].endswith(".assert"):
                    self.objects[r2.PREFIX+"latest.json"]=(b"other pointer",{"sha256":"c"*64})
                return result
        client=Racing();fixture=self.writer_fixture(client)
        with self.assertRaises(ValueError):self.writer(fixture)
        self.assertEqual(client.objects[r2.PREFIX+"latest.json"][0],b"other pointer")
        self.assertNotIn(r2.PREFIX+"latest.json",[key for _,key,_ in client.writes])
