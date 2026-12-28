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

    def run_row(self, run_id, title, *, conclusion="failure", event="workflow_run", sha="a"*40, status="completed"):
        return dict(id=run_id,run_attempt=1,event=event,head_sha=sha,head_branch="main",status=status,
                    conclusion=conclusion,path=u.UPDATE_WORKFLOW,display_title=title,
                    head_repository={"full_name":u.REPOSITORY})

    def job(self, run, name, outcome, ident=1, steps=()):
        return dict(id=ident,run_id=run["id"],run_attempt=1,head_sha=run["head_sha"],name=name,
                    status="completed",conclusion=outcome,
                    steps=[{"name":step,"conclusion":"success"} for step in steps])

    def history_fixture(self, previous, jobs, additional=()):
        own=self.run_row(99,"COPR update 17",status="in_progress",conclusion=None)
        runs=[own,previous]+[row for row,_ in additional]
        listing=f"repos/{u.REPOSITORY}/actions/workflows/copr-release.yml/runs?per_page=100&page=1"
        api={listing:{"total_count":len(runs),"workflow_runs":runs}}
        for row,js in [(own,[]),(previous,jobs)]+list(additional):
            api[f"repos/{u.REPOSITORY}/actions/runs/{row['id']}"]=row
            api[f"repos/{u.REPOSITORY}/actions/runs/{row['id']}/jobs?filter=all&per_page=100"]={"total_count":len(js),"jobs":js}
        return api

    def verify_history(self, api):
        return u.no_prior_attempt("17","99","1","a"*40,False,api=api.__getitem__)

    def test_previous_unresolved_writer_blocks_all_new_tags(self):
        previous=self.run_row(18,"COPR update 16")
        writer=self.job(previous,"COPR upload 16 "+"a"*64,"skipped",2)
        first=self.job(previous,u.FIRST_WRITER,"skipped",1)
        api=self.history_fixture(previous,[first,writer])
        self.verify_history(api)
        for conclusion in ("success","failure","cancelled"):
            writer["conclusion"]=conclusion
            with self.assertRaisesRegex(ValueError,"update-previous-delivery-unresolved"):
                self.verify_history(api)
        previous["status"]="in_progress"
        with self.assertRaisesRegex(ValueError,"update-concurrent-delivery"):
            self.verify_history(api)
        previous.update(status="completed",conclusion="success")
        writer["conclusion"]="success"
        with self.assertRaisesRegex(ValueError,"update-native-evidence"):
            self.verify_history(api)
        native=self.job(previous,u.UPDATE_NATIVE,"success",3,("Verify native signed package installation through COPR","Record verified COPR delivery"))
        self.verify_history(self.history_fixture(previous,[first,writer,native]))

    def test_skipped_writers_are_no_write_even_when_workflow_succeeds(self):
        for conclusion in ("success", "failure", "cancelled", "skipped"):
            for name in (u.LEGACY_WRITER, "submit-update", "COPR upload", "COPR upload  ",
                         "COPR upload 16 " + "a" * 64):
                with self.subTest(conclusion=conclusion, name=name):
                    previous = self.run_row(18, "COPR update 16", conclusion=conclusion)
                    first = self.job(previous, u.FIRST_WRITER, "skipped", 1)
                    writer = self.job(previous, name, "skipped", 2)
                    read_only = self.job(previous, u.UPDATE_PREPARE, "skipped", 3)
                    native = self.job(previous, u.UPDATE_NATIVE, "skipped", 4)
                    jobs = [first, writer, read_only, native]
                    self.verify_history(self.history_fixture(previous, jobs))
                    read_only["conclusion"] = "success"
                    self.verify_history(self.history_fixture(previous, jobs))
                    native["conclusion"] = "success"
                    with self.assertRaisesRegex(ValueError, "update-previous-delivery-unresolved"):
                        self.verify_history(self.history_fixture(previous, jobs))

    def test_skipped_history_requires_exact_completed_no_write_inventory(self):
        previous = self.run_row(18, "COPR update 16", conclusion="success")
        first = self.job(previous, u.FIRST_WRITER, "skipped", 1)
        writer = self.job(previous, "submit-update", "skipped", 2)
        for jobs in ([writer], [first], [first, writer, self.job(previous, u.LEGACY_WRITER, "skipped", 3)],
                     [first | {"conclusion": "success"}, writer],
                     [first, writer | {"status": "in_progress"}],
                     [first, writer | {"steps": [{"conclusion": "success"}]}],
                     [first | {"steps": [{"conclusion": "success"}]}, writer],
                     [first, writer, self.job(previous, "unknown writer", "success", 3)]):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                self.verify_history(self.history_fixture(previous, jobs))
        previous["display_title"] = "COPR update 17"
        with self.assertRaisesRegex(ValueError, "update-previous-attempt"):
            self.verify_history(self.history_fixture(previous, [first, writer]))

    def test_future_reconciliation_requires_unique_exact_digest_bound_native_receipt(self):
        failed=self.run_row(18,"COPR update 16")
        first=self.job(failed,u.FIRST_WRITER,"skipped",1)
        writer=self.job(failed,"COPR upload 16 "+"a"*64,"failure",2)
        proof=self.run_row(19,"COPR reconcile 18 123 16",event="workflow_dispatch",conclusion="success")
        source=self.job(proof,u.RECOVER_SOURCE,"success",1,("Verify exact failed writer and provider source",))
        name="COPR reconciled native 18 123 16 "+"a"*64+" "+"b"*64
        native=self.job(proof,name,"success",2,("Verify native signed package installation through COPR",))
        skipped=[self.job(proof,name,"skipped",ident) for ident,name in enumerate([u.FIRST_WRITER,"COPR upload  ",u.UPDATE_NATIVE],3)]
        api=self.history_fixture(failed,[first,writer],[(proof,[source,native]+skipped)])
        self.verify_history(api)
        self.assertEqual(u.recover_writer("18","16","123","a"*40,api=api.__getitem__),"a"*64)
        with self.assertRaises(ValueError):u.recover_writer("18","17","123","a"*40,api=api.__getitem__)
        runs_path=f"repos/{u.REPOSITORY}/actions/workflows/copr-release.yml/runs?per_page=100&page=1"
        native_path=f"repos/{u.REPOSITORY}/actions/runs/19/jobs?filter=all&per_page=100"
        proof_path=f"repos/{u.REPOSITORY}/actions/runs/19"
        for field,value in (("name",name.replace("a"*64,"c"*64)),("conclusion","failure"),
                            ("name",name.replace("123","124")),("run_id",20),("run_attempt",2)):
            altered=deepcopy(api);altered[native_path]["jobs"][1][field]=value
            with self.assertRaises(ValueError):self.verify_history(altered)
        for field,value in (("event","pull_request"),("head_branch","dev"),("display_title","COPR reconcile 18 123 17"),
                            ("conclusion","failure"),("head_repository",{"full_name":"other/repo"})):
            altered=deepcopy(api);altered[proof_path][field]=value
            with self.assertRaises(ValueError):self.verify_history(altered)
        altered=deepcopy(api);altered[native_path]["jobs"][2]["conclusion"]="success"
        with self.assertRaises(ValueError):self.verify_history(altered)
        altered=deepcopy(api);altered[runs_path]["workflow_runs"].append(proof|{"id":20});altered[runs_path]["total_count"]+=1
        with self.assertRaisesRegex(ValueError,"update-previous-delivery-unresolved"):self.verify_history(altered)

    def test_legacy_static_failed_writer_has_no_historical_exception(self):
        previous = self.run_row(18, "COPR update 16")
        first = self.job(previous, u.FIRST_WRITER, "skipped", 1)
        writer = self.job(previous, u.LEGACY_WRITER, "failure", 2)
        api = self.history_fixture(previous, [first, writer])
        with self.assertRaisesRegex(ValueError, "update-writer-provenance"):
            self.verify_history(api)
        with self.assertRaisesRegex(ValueError, "update-writer-provenance"):
            u.recover_writer("18", "16", "123", "a" * 40, api=api.__getitem__)

    def provider(self, *, mode="normal"):
        calls=[]; records=[]; now=[0]; seen_get=[0]
        old=self.row()
        pending=self.row("1.2.1","pending",8)
        project=dict(ownername=OWNER,name=PROJECTS[u.PRODUCT],full_name=OWNER+"/"+PROJECTS[u.PRODUCT],
                     follow_fedora_branching=False,enable_net=False,chroot_repos={CHROOT:"fixture"})
        def request(path, **kwargs):
            calls.append(path)
            if path.startswith("/project?"):return project
            if path.startswith("/build/list?"):
                posted="/build/create/upload" in calls
                if mode=="changed" and sum(p.startswith("/build/list?") for p in calls)>1:rows=[pending,old]
                elif not posted or mode=="missing":rows=[old]
                elif mode=="duplicate":rows=[self.row("1.2.1","pending",9),pending,old]
                elif mode=="drift":rows=[pending,old|{"state":"failed"}]
                elif mode=="foreign-version":rows=[self.row("1.2.2","pending",8),old]
                else:rows=[pending,old]
                return dict(meta=dict(limit=100,offset=0,order="id",order_type="DESC"),items=rows)
            if path=="/build/create/upload":
                self.assertTrue(kwargs["headers"]["Authorization"].startswith("Basic "))
                if mode=="ambiguous":raise OSError("fixture ambiguous")
                if mode=="contradictory":return pending|{"projectname":"other"}
                if mode=="prior-id":return {"id":7}
                if mode=="wrong-id":return {"id":9}
                if mode=="partial":return {"id":8}
                if mode=="missing-id":return {}
                return pending
            if path=="/build/8":
                seen_get[0]+=1
                if mode=="transient" and seen_get[0]==1:raise OSError("fixture GET")
                if mode=="partial-get" and seen_get[0]==1:return {"id":8}
                return pending
            raise AssertionError(path)
        def submit():
            return u.submit_update("1.2.1","cf-vigil-1.2.1-1.copr.src.rpm",b"\xed\xab\xee\xdbfixture",
                                   "synthetic-login","synthetic-token","A"*40,request=request,
                                   inventory=lambda:("fixture",{"1.2.0":"a"*64}),verify_key=lambda _:None,
                                   final_admission=lambda:None, receipt=records.append,
                                   clock=lambda:now[0],delay=lambda seconds:now.__setitem__(0,now[0]+seconds),max_wait=60)
        return submit,calls,records

    def test_single_post_durable_intent_and_readback_normal_partial_ambiguous(self):
        for mode in ("normal","ambiguous","partial","missing-id","transient","partial-get"):
            submit,calls,records=self.provider(mode=mode)
            result=submit()
            self.assertEqual(result,{"state":"submitted_not_verified","version":"1.2.1","build_id":8,"provider_state":"pending"})
            self.assertEqual(calls.count("/build/create/upload"),1)
            self.assertEqual(calls[-1],"/build/8")
            self.assertEqual([x["state"] for x in records],["submission_intent","submitted_not_verified"])

    def test_missing_duplicate_contradictory_or_concurrent_never_repost(self):
        for mode,count in [("changed",0),("missing",1),("duplicate",1),("drift",1),
                           ("foreign-version",1),("contradictory",1),("prior-id",1),("wrong-id",1)]:
            submit,calls,records=self.provider(mode=mode)
            with self.subTest(mode=mode),self.assertRaises(ValueError):submit()
            self.assertEqual(calls.count("/build/create/upload"),count)
            if count:self.assertEqual(records[-1]["state"],"submission_uncertain")
            else:self.assertEqual(records,[])

    def test_provider_read_only_wait_and_verified_metadata(self):
        times=[0];calls=[];records=[]
        def clock():return times[0]
        def delay(seconds):times[0]+=seconds
        def request(path):
            calls.append(path)
            row=self.row("1.2.1","pending" if len(calls)==1 else "succeeded",8)
            row["source_package"]["url"]=u.RESULTS+"/srpm-builds/8/cf-vigil-1.2.1-1.copr.src.rpm"
            return row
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

    def test_succeeded_missing_source_metadata_waits_digest_mismatch_refused(self):
        now=[0];calls=[];checks=[]
        def request(path):
            calls.append(path)
            row=self.row("1.2.1","succeeded",8)
            if len(calls)>1:row["source_package"]["url"]=u.RESULTS+"/srpm-builds/8/cf-vigil-1.2.1-1.copr.src.rpm"
            return row
        def verify(*args,**kwargs):
            checks.append(args)
            raise ValueError("provider-source-sha")
        with self.assertRaisesRegex(ValueError,"provider-source-sha"):
            u.await_publication("1.2.1",8,"a"*64,"A"*40,request=request,
                inventory=lambda:("fixture",{"1.2.1":"b"*64}),verify_key=lambda _:None,
                verify_source=verify,clock=lambda:now[0],delay=lambda x:now.__setitem__(0,now[0]+x),max_wait=120)
        self.assertEqual(len(calls),2)
        self.assertEqual(len(checks),1)

    def test_delayed_public_repository_does_not_redownload_verified_source(self):
        now=[0];checks=[];metadata=[]
        def request(path):
            row=self.row("1.2.1","succeeded",8)
            row["source_package"]["url"]=u.RESULTS+"/srpm-builds/8/cf-vigil-1.2.1-1.copr.src.rpm"
            return row
        def inventory():
            metadata.append(True)
            return "fixture", {"1.2.0":"b"*64} if len(metadata)==1 else {"1.2.1":"c"*64}
        result=u.await_publication("1.2.1",8,"a"*64,"A"*40,request=request,inventory=inventory,
            verify_key=lambda _:None,verify_source=lambda *args,**kwargs:checks.append(args),
            clock=lambda:now[0],delay=lambda x:now.__setitem__(0,now[0]+x),max_wait=120)
        self.assertEqual(len(checks),1)
        self.assertEqual(len(metadata),2)
        self.assertEqual(result["rpm_sha256"],"c"*64)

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
        self.assertIn("COPR reconcile {0} {1} {2}",w["run-name"])
        self.assertIn("COPR upload {0} {1}",submit["name"])
        for name in ("prepare","submit-first","verify-published","prepare-update"):
            self.assertIn("inputs.reconcile_delivery_id == ''",jobs[name]["if"])
        source=jobs["reconcile-source"];native=jobs["reconcile-native"]
        for condition in ("!inputs.submit_first","!inputs.catch_up_update","inputs.verify_srpm_sha256 == ''","inputs.verify_rpm_sha256 == ''","inputs.verify_key_fingerprint == ''"):
            self.assertIn(condition,source["if"])
        self.assertNotIn("secrets.",str(source)+str(native))
        self.assertNotIn("environment",source);self.assertNotIn("environment",native)
        self.assertIn("copr_update_provider.py reconcile",str(source))
        self.assertIn("COPR reconciled native {0} {1} {2} {3} {4}",native["name"])
        self.assertIn("copr_native_acceptance.sh",str(native))
