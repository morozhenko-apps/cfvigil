"""Offline regression gates for populated COPR release admission and delivery."""
from copy import deepcopy
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import copr_update_provider as u
from copr_first_provider import CHROOT, OWNER, PROJECTS
import test_release_copr_admission as fixtures


class UpdateTests(unittest.TestCase):
    def row(self, version="1.2.0", state="succeeded", build_id=7):
        name = PROJECTS[u.PRODUCT]
        return dict(id=build_id, ownername=OWNER, projectname=name, project_dirname=name,
                    chroots=[CHROOT], state=state, source_package={"name": u.PROFILES[u.PRODUCT][0], "version": version + "-1.copr"})

    def test_numeric_version_order_and_complete_populated_baseline(self):
        for version, old in [("1.2.1", "1.2.0"), ("1.10.0", "1.9.9"), ("2.0.0", "1.99.99")]:
            u.admit_inventory(version, [self.row(old)], {old: "a"*64})
        older_failed = self.row("1.1.9", "failed", 6)
        u.admit_inventory("1.2.1", [self.row(), older_failed], {"1.2.0": "a"*64})

    def test_nonempty_inventory_same_newer_pending_duplicate_ambiguous_refused(self):
        scenarios = [
            ([], {"1.2.0": "a"*64}),
            ([self.row()], {}),
            ([self.row("1.2.1")], {"1.2.1": "a"*64}),
            ([self.row("1.2.2")], {"1.2.2": "a"*64}),
            ([self.row("01.2.0")], {"1.2.0": "a"*64}),
            ([self.row("1.2.0", "pending")], {"1.2.0": "a"*64}),
            ([self.row("1.2.0", "running")], {"1.2.0": "a"*64}),
            ([self.row("1.2.0", "unrecognized")], {"1.2.0": "a"*64}),
            ([self.row("1.2.0", "failed")], {"1.2.0": "a"*64}),
            ([self.row(), self.row(build_id=6)], {"1.2.0": "a"*64}),
            ([self.row(), self.row("1.1.0", "running", 6)], {"1.2.0": "a"*64}),
            ([self.row(), self.row("1.2.2", "failed", 6)], {"1.2.0": "a"*64}),
            ([self.row() | {"source_package":None}], {"1.2.0": "a"*64}),
            ([self.row() | {"source_package":{"name":"cf-vigil","version":"1.2.0-2.copr"}}], {"1.2.0": "a"*64}),
            ([self.row() | {"chroots":[CHROOT,"rawhide-x86_64"]}], {"1.2.0": "a"*64}),
            ([self.row()], {"1.1.9": "a"*64}),
            ([self.row(), self.row("1.1.0", "failed", 6)], {"1.1.0":"b"*64, "1.2.0":"a"*64}),
        ]
        for rows, current in scenarios:
            with self.subTest(rows=rows, current=current), self.assertRaises(ValueError):
                u.admit_inventory("1.2.1", rows, current)

    def metadata_fixture(self, *, rows=None, declared=None, compressed_override=None):
        def row(arch, version="1.2.0", rel="1.copr.fc45", name="cf-vigil", digest="a"*64):
            return f'<package type="rpm"><name>{name}</name><arch>{arch}</arch><version epoch="0" ver="{version}" rel="{rel}"/><checksum type="sha256">{digest}</checksum><location href="Packages/c/{name}-{version}-{rel}.{arch}.rpm"/></package>'
        package_rows = [row("src"), row("x86_64")] if rows is None else rows
        raw = (f'<metadata xmlns="http://linux.duke.edu/metadata/common" packages="{len(package_rows) if declared is None else declared}">'+"".join(package_rows)+"</metadata>").encode()
        compressed = gzip.compress(raw) if compressed_override is None else compressed_override
        digest = hashlib.sha256(compressed).hexdigest()
        open_digest = hashlib.sha256(raw).hexdigest()
        path = f"repodata/{digest}-primary.xml.gz"
        repomd = (f'<repomd xmlns="http://linux.duke.edu/metadata/repo"><data type="primary"><checksum type="sha256">{digest}</checksum><open-checksum type="sha256">{open_digest}</open-checksum><location href="{path}"/></data></repomd>').encode()
        return row, {u.REPOMD: repomd, path: compressed}

    def test_metadata_exact_pair_sha_and_numeric_versions(self):
        _, data = self.metadata_fixture()
        digest, result = u.metadata_inventory(read=lambda path, _:data[path])
        self.assertEqual(digest, hashlib.sha256(data[u.REPOMD]).hexdigest())
        self.assertEqual(result, {"1.2.0":"a"*64})
        row,_ = self.metadata_fixture()
        _, data = self.metadata_fixture(rows=[row("src","1.2.0"),row("x86_64","1.2.0"),row("src","1.10.0"),row("x86_64","1.10.0",digest="b"*64)])
        self.assertEqual(u.metadata_inventory(read=lambda path,_:data[path])[1], {"1.2.0":"a"*64,"1.10.0":"b"*64})

    def test_metadata_wrong_pair_malformed_digest_or_other_package_refused(self):
        row,_ = self.metadata_fixture()
        for rows in ([row("src")], [row("x86_64")], [row("src"),row("x86_64"),row("x86_64")],
                     [row("aarch64"),row("src")], [row("src"),row("x86_64",name="other")],
                     [row("src"),row("x86_64",version="1.2.1")],
                     [row("src"),row("x86_64",rel="2.copr.fc45")], [row("src"),row("x86_64",digest="nonhash")]):
            _, data = self.metadata_fixture(rows=rows)
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                u.metadata_inventory(read=lambda path,_:data[path])
        _, data = self.metadata_fixture(declared=3)
        with self.assertRaises(ValueError): u.metadata_inventory(read=lambda path,_:data[path])
        _, data = self.metadata_fixture(compressed_override=b"not-gzip")
        with self.assertRaises(ValueError): u.metadata_inventory(read=lambda path,_:data[path])
        _, data = self.metadata_fixture()
        primary_path=next(k for k in data if k!=u.REPOMD)
        data[primary_path]+=b"corrupt"
        with self.assertRaises(ValueError): u.metadata_inventory(read=lambda path,_:data[path])
        _, data = self.metadata_fixture()
        data[u.REPOMD]=data[u.REPOMD].replace(b"</repomd>", b"<!DOCTYPE x></repomd>")
        with self.assertRaises(ValueError): u.metadata_inventory(read=lambda path,_:data[path])

    def test_exact_provider_object_store_shape_no_external_redirect(self):
        query="AWSAccessKeyId=synthetic&Expires=1&Signature=synthetic&response-cache-control=cache&response-content-disposition=fixture&response-content-type=xml"
        url="https://copr-pulp-prod.s3.amazonaws.com/artifact/"+"a"*8+"-"+"a"*4+"-"+"a"*4+"-"+"a"*4+"-"+"a"*12+"/aa/"+"b"*62+"?"+query
        self.assertTrue(u.mirror_artifact(url))
        for changed in [url.replace("https://","http://"), url.replace("copr-pulp-prod.s3.amazonaws.com","evil.invalid"),
                        url.replace("/aa/","/bad/"), url+"&extra=x", url+"#fragment", url.replace("Signature=synthetic","Signature=")]:
            self.assertFalse(u.mirror_artifact(changed))

    def test_metadata_storage_chain_is_bounded_and_hash_bound(self):
        from email.message import Message
        raw=b"fixture primary content"
        digest=hashlib.sha256(raw).hexdigest()
        path=f"repodata/{digest}-primary.xml.gz"
        canonical,mirror=u.CANONICAL+path,u.MIRROR+path
        query="AWSAccessKeyId=synthetic&Expires=1&Signature=synthetic&response-cache-control=cache&response-content-disposition=fixture&response-content-type=xml"
        storage="https://copr-pulp-prod.s3.amazonaws.com/artifact/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/"+digest[:2]+"/"+digest[2:]+"?"+query
        self.assertTrue(u.mirror_artifact(storage,digest))
        self.assertFalse(u.mirror_artifact(storage,"a"*64))
        class Response(io.BytesIO):
            def __init__(self,url,status,body=b"",locations=()):
                super().__init__(body)
                self.url,self.status=url,status
                self.headers=Message()
                for target in locations:self.headers.add_header("Location",target)
            def geturl(self):return self.url
            def getcode(self):return self.status
        def reaction(*,payload=raw, first=(mirror,), second=(storage,), final=None):
            calls=[]
            def opener(url):
                calls.append(url)
                if url==canonical:return Response(url,301,locations=first)
                if url==mirror:return Response(url,302,locations=second)
                if url==storage:return final or Response(url,200,payload)
                self.fail("unexpected redirect")
            return opener,calls
        opener,calls=reaction()
        self.assertEqual(u.repo_read(path,1024,opener=opener),raw)
        self.assertEqual(calls,[canonical,mirror,storage])
        for options in ({"payload":b"tamper"},{"first":("https://evil.invalid",)},{"first":(mirror,mirror)},
                        {"second":(storage.replace(digest[2:],"b"*62),)},
                        {"second":(storage+"&extra=x",)},{"final":Response(storage,302,locations=(mirror,))}):
            opener,calls=reaction(**options)
            with self.subTest(options=tuple(options)),self.assertRaises(ValueError):
                u.repo_read(path,1024,opener=opener)
            self.assertLessEqual(len(calls),3)

    def release_fixture(self, *, catch_up=False):
        repo, manifest, api = fixtures.CoprReleaseAdmissionTests().fixture(u.PRODUCT)
        from public_release_manifest import BASE
        manifest["files"].append(dict(platform="linux",arch="x64",flavor="desktop",format="rpm",
                                      url=BASE+"CFVigil/linux/cf-vigil-1.2.3-1.x86_64.rpm",
                                      size=10,sha256="d"*64))
        rid = "17"
        mainsha = manifest["commit"]
        if catch_up:
            rid=u.CATCH_UP_RUN
            run=api.pop(f"repos/{repo}/actions/runs/17")
            manifest.update(version=u.CATCH_UP_VERSION, tag="v"+u.CATCH_UP_VERSION, commit=u.CATCH_UP_COMMIT)
            for item in manifest["files"]:item["url"]=item["url"].replace("1.2.3",u.CATCH_UP_VERSION)
            run.update(id=int(rid),head_branch=manifest["tag"],head_sha=manifest["commit"])
            api[f"repos/{repo}/actions/runs/{rid}"]=run
            mainsha="e"*40
            api[f"repos/{repo}/compare/{u.CATCH_UP_COMMIT}...{mainsha}"]={
                "status":"ahead","behind_by":0,"ahead_by":3,"merge_base_commit":{"sha":u.CATCH_UP_COMMIT},
                "files":[{"filename":name,"status":"modified"} for name in sorted(u.CATCH_UP_PATHS)]}
        api[f"repos/{repo}/git/ref/heads/main"]={"ref":"refs/heads/main","object":{"type":"commit","sha":mainsha}}
        api[f"repos/{repo}/releases/tags/{manifest['tag']}"]={"draft":False,"prerelease":False,"assets":[],"tag_name":manifest["tag"]}
        release=lambda *_: (json.dumps(manifest).encode(),manifest,manifest["files"][-2])
        return rid,mainsha,manifest,api,release

    def test_exact_successful_tag_and_catch_up_main_only(self):
        for catch in (False,True):
            rid,mainsha,manifest,api,release=self.release_fixture(catch_up=catch)
            self.assertEqual(u.exact_release(rid,mainsha,catch,api=api.__getitem__,release=release)[1],manifest)
            endpoint=f"repos/{u.REPOSITORY}/actions/runs/{rid}"
            for field,value in (("conclusion","failure"),("event","pull_request"),("head_sha","b"*40),("head_repository",{"full_name":"other/repo"})):
                changed=deepcopy(api);changed[endpoint][field]=value
                with self.assertRaises(ValueError):u.exact_release(rid,mainsha,catch,api=changed.__getitem__,release=release)
            changed=deepcopy(api);changed[f"repos/{u.REPOSITORY}/git/ref/heads/main"]["object"]["sha"]="f"*40
            with self.assertRaises(ValueError):u.exact_release(rid,mainsha,catch,api=changed.__getitem__,release=release)
            changed=deepcopy(api);changed[f"repos/{u.REPOSITORY}/releases/tags/{manifest['tag']}"]["draft"]=True
            with self.assertRaises(ValueError):u.exact_release(rid,mainsha,catch,api=changed.__getitem__,release=release)
            if catch:
                compare=f"repos/{u.REPOSITORY}/compare/{u.CATCH_UP_COMMIT}...{mainsha}"
                for field,value in (("behind_by",1),("status","diverged"),("files",[{"filename":"src/main.rs","status":"modified"}])):
                    changed=deepcopy(api);changed[compare][field]=value
                    with self.assertRaises(ValueError):u.exact_release(rid,mainsha,catch,api=changed.__getitem__,release=release)

    def test_one_run_history_receipt_fail_closed(self):
        for catch in (False,True):
            rid=u.CATCH_UP_RUN if catch else "17"
            event="workflow_dispatch" if catch else "workflow_run"
            sha="a"*40
            own=dict(id=19,run_attempt=1,event=event,head_sha=sha,head_branch="main",status="in_progress",
                     path=u.UPDATE_WORKFLOW,display_title=f"COPR update {rid}",head_repository={"full_name":u.REPOSITORY})
            endpoint=f"repos/{u.REPOSITORY}/actions/runs/19"
            listing=f"repos/{u.REPOSITORY}/actions/workflows/copr-release.yml/runs?per_page=100&page=1"
            api={endpoint:own,listing:{"total_count":2,"workflow_runs":[own,{"id":18,"display_title":"COPR independent release delivery"}]}}
            u.no_prior_attempt(rid,"19","1",sha,catch,api=api.__getitem__)
            with self.assertRaises(ValueError):u.no_prior_attempt(rid,"19","2",sha,catch,api=api.__getitem__)
            altered=deepcopy(api);altered[listing]["workflow_runs"][-1]["display_title"]=own["display_title"]
            with self.assertRaisesRegex(ValueError,"update-previous-attempt"):u.no_prior_attempt(rid,"19","1",sha,catch,api=altered.__getitem__)
            altered=deepcopy(api);altered[listing]["total_count"]=3
            with self.assertRaises(ValueError):u.no_prior_attempt(rid,"19","1",sha,catch,api=altered.__getitem__)

    def test_previous_unresolved_writer_blocks_all_new_tags(self):
        own=dict(id=19,run_attempt=1,event="workflow_run",head_sha="a"*40,head_branch="main",status="in_progress",
                 path=u.UPDATE_WORKFLOW,display_title="COPR update 17",head_repository={"full_name":u.REPOSITORY})
        endpoint=f"repos/{u.REPOSITORY}/actions/runs/19"
        listing=f"repos/{u.REPOSITORY}/actions/workflows/copr-release.yml/runs?per_page=100&page=1"
        jobs=f"repos/{u.REPOSITORY}/actions/runs/18/jobs?filter=all&per_page=100"
        previous=dict(id=18,display_title="COPR update 16",status="completed",conclusion="failure",run_attempt=1)
        writer=dict(name="Submit strictly newer COPR release once (not publication)",status="completed",conclusion="skipped")
        api={endpoint:own,listing:{"total_count":2,"workflow_runs":[own,previous]},jobs:{"total_count":1,"jobs":[writer]}}
        u.no_prior_attempt("17","19","1","a"*40,False,api=api.__getitem__)
        for conclusion in ("success","failure","cancelled"):
            writer["conclusion"]=conclusion
            with self.assertRaisesRegex(ValueError,"update-previous-delivery-unresolved"):
                u.no_prior_attempt("17","19","1","a"*40,False,api=api.__getitem__)
        previous["status"]="in_progress"
        with self.assertRaisesRegex(ValueError,"update-concurrent-delivery"):
            u.no_prior_attempt("17","19","1","a"*40,False,api=api.__getitem__)
        previous.update(status="completed",conclusion="success")
        u.no_prior_attempt("17","19","1","a"*40,False,api=api.__getitem__)

    def provider(self, *, ambiguous=False, changed=False, invalid=False):
        calls=[]; records=[]
        old=self.row()
        pending=self.row("1.2.1","pending",8)
        project=dict(ownername=OWNER,name="cfvigil",full_name=OWNER+"/cfvigil",
                     follow_fedora_branching=False,enable_net=False,chroot_repos={CHROOT:"fixture"})
        def request(path, **kwargs):
            calls.append(path)
            if path.startswith("/project?"):return project
            if path.startswith("/build/list?"):
                return dict(meta=dict(limit=100,offset=0,order="id",order_type="DESC"),items=[old,pending] if changed and sum(p.startswith("/build/list?") for p in calls)>1 else [old])
            if path=="/build/create/upload":
                if ambiguous:raise OSError("fixture ambiguous")
                if invalid:return pending|{"projectname":"other"}
                self.assertTrue(kwargs["headers"]["Authorization"].startswith("Basic "))
                return pending
            if path=="/build/8":return pending
            raise AssertionError(path)
        def submit(**kwargs):
            return u.submit_update("1.2.1","cf-vigil-1.2.1-1.copr.src.rpm",b"\xed\xab\xee\xdbfixture",
                                   "synthetic-login","synthetic-token","A"*40,request=request,
                                   inventory=lambda:("fixture",{"1.2.0":"a"*64}),verify_key=lambda _:None,
                                   final_admission=lambda:None, receipt=records.append,**kwargs)
        return submit,calls,records

    def test_single_post_durable_intent_and_readback(self):
        submit,calls,records=self.provider()
        result=submit()
        self.assertEqual(result,{"state":"submitted_not_verified","version":"1.2.1","build_id":8,"provider_state":"pending"})
        self.assertEqual(calls.count("/build/create/upload"),1)
        self.assertEqual(calls[-1],"/build/8")
        self.assertEqual([x["state"] for x in records],["submission_intent","submitted_not_verified"])

    def test_concurrent_or_ambiguous_never_repost(self):
        for opts,count in [({"changed":True},0),({"ambiguous":True},1),({"invalid":True},1)]:
            submit,calls,records=self.provider(**opts)
            with self.assertRaises(ValueError):submit()
            self.assertEqual(calls.count("/build/create/upload"),count)
            if count:self.assertEqual(records[-1]["state"],"submission_uncertain")
            else:self.assertEqual(records,[])

    def test_provider_read_only_wait_and_verified_metadata(self):
        times=[0];calls=[];records=[]
        def clock():return times[0]
        def delay(seconds):times[0]+=seconds
        def request(path):
            calls.append(path)
            return self.row("1.2.1","pending" if len(calls)==1 else "succeeded",8)
        def verify(*args,**kwargs):records.append(args)
        result=u.await_publication("1.2.1",8,"a"*64,"A"*40,request=request,
            inventory=lambda:("fixture",{"1.2.1":"b"*64}),verify_key=lambda _:None,verify_source=verify,
            clock=clock,delay=delay,max_wait=120)
        self.assertEqual(result["rpm_sha256"],"b"*64)
        self.assertEqual(calls,["/build/8","/build/8"])
        self.assertEqual(times,[60])
        self.assertEqual(len(records),1)

    def test_pending_timeout_or_failed_readback_blocks_native(self):
        for state in ("pending","failed","future"):
            now=[0];calls=[]
            def request(path):calls.append(path);return self.row("1.2.1",state,8)
            def delay(seconds):now[0]+=seconds
            with self.assertRaises(ValueError):
                u.await_publication("1.2.1",8,"a"*64,"A"*40,request=request,
                   inventory=lambda:("fixture",{"1.2.0":"b"*64}),verify_key=lambda _:None,
                   verify_source=lambda *_args,**_kwargs:self.fail("must not verify pending"),
                   clock=lambda:now[0],delay=delay,max_wait=120)
            self.assertEqual(calls.count("/build/8"),3 if state=="pending" else 1)

    def test_workflow_automatic_exact_release_only_secrets_isolated_and_manual_catchup(self):
        import yaml
        w=yaml.load((Path(__file__).resolve().parents[1]/".github/workflows/copr-release.yml").read_text(),Loader=yaml.BaseLoader)
        self.assertEqual(w["on"]["workflow_run"],{"workflows":["Protected CFVigil R2 release"],"types":["completed"]})
        self.assertEqual(w["on"]["workflow_dispatch"]["inputs"]["catch_up_update"]["default"],"false")
        self.assertEqual(w["permissions"],{"contents":"read","actions":"read"})
        self.assertEqual(w["concurrency"]["cancel-in-progress"],"false")
        jobs=w["jobs"];prepare=jobs["prepare-update"];submit=jobs["submit-update"];verify=jobs["verify-update"]
        for condition in ("vars.COPR_UPDATE_ENABLED","github.event.workflow_run.conclusion == 'success'",
                          "github.event.workflow_run.event == 'push'", "head_repository.full_name == github.repository",
                          "github.ref == 'refs/heads/main'","inputs.catch_up_update","!inputs.submit_first"):
            self.assertIn(condition,prepare["if"])
        self.assertNotIn("secrets.",str(prepare));self.assertNotIn("secrets.",str(verify))
        self.assertEqual(submit["environment"],"copr-release")
        self.assertIn("COPR_UPDATE_KEY_FINGERPRINT",str(prepare))
        self.assertIn("COPR_LOGIN",str(submit));self.assertIn("COPR_TOKEN",str(submit))
        self.assertIn("copr_native_acceptance.sh",str(verify))
        self.assertIn("GITHUB_RUN_ATTEMPT",str(submit))
        self.assertIn("COPR update {0}",w["run-name"])
