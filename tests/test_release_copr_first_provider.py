"""Offline provider boundary and exact first-submission contract."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from urllib.parse import urlparse, parse_qs

from copr_first_provider import CHROOT, OWNER, PROJECTS, PROFILES, first_submit, release_status, list_builds, check_prepared
import test_release_copr_admission as fixtures


class FirstProviderTests(unittest.TestCase):
    def fixture(self, product, state="succeeded", version="1.2.3-1.copr", build_id=7):
        name=PROJECTS[product]
        return dict(id=build_id, ownername=OWNER, projectname=name, project_dirname=name, chroots=[CHROOT],
                    state=state, source_package={"name":PROFILES[product][0],"version":version})

    def test_given_inventory_when_status_then_never_infer_repository_visibility(self):
        for product in PROJECTS:
            for provider, expected in (("succeeded","built_unverified"),("running","pending"),("failed","failed"),("future","unknown")):
                with self.subTest(product=product,state=provider):
                    row=self.fixture(product,provider)
                    self.assertEqual(release_status(product,"1.2.3",[row]),{"state":expected,"version":"1.2.3","build_id":7})
            self.assertEqual(release_status(product,"1.2.3",[])["state"],"missing")
            self.assertEqual(release_status(product,"1.2.3",[self.fixture(product,version="1.2.2-1.copr")])["state"],"missing")
            for entries in ([self.fixture(product,version="1.2.3-2.copr")],
                            [self.fixture(product) | {"source_package":None}],
                            [self.fixture(product),self.fixture(product,build_id=8)]):
                self.assertEqual(release_status(product,"1.2.3",entries)["state"],"unknown")

    def test_given_paginated_inventory_when_read_then_all_rows_or_failure(self):
        product="RepoTicker"
        def request(path):
            args=parse_qs(urlparse(path).query); offset=int(args['offset'][0])
            self.assertEqual(args['limit'],['100'])
            return {"meta":{"limit":100,"offset":offset,"order":"id","order_type":"DESC"},
                    "items":[self.fixture(product,build_id=i) for i in range(101-offset,max(1,1-offset),-1)]}
        self.assertEqual(len(list_builds(product,request)),100)
        for altered in ({'meta':{'limit':None,'offset':0,'order':'id','order_type':'DESC'},'items':[]},
                        {'meta':{'limit':100,'offset':0,'order':'id','order_type':'DESC'},'items':[self.fixture(product,build_id=4),self.fixture(product,build_id=4)]}):
            with self.assertRaises(ValueError):list_builds(product,lambda path:altered)

    def api(self, product, *, initial=None, incorrect=False, ambiguous=False):
        calls=[]; name=PROJECTS[product]
        project={"ownername":OWNER,"name":name,"full_name":OWNER+"/"+name,"follow_fedora_branching":False,
                 "enable_net":False,"chroot_repos":{CHROOT:"https://example.invalid/"}}
        if incorrect:project['chroot_repos']['rawhide-x86_64']='invalid'
        row=self.fixture(product,"pending") | {"source_package":None}
        def api(path, **kwargs):
            calls.append((path,kwargs))
            if path.startswith('/project?'):return project
            if path.startswith('/build/list?'):return {"meta":{"limit":100,"offset":0,"order":"id","order_type":"DESC"},"items":initial or []}
            if path=='/build/create/upload':
                if ambiguous:raise OSError('fixture')
                self.assertIn(b'name="pkgs"; filename=',kwargs['data'])
                self.assertIn(b'"enable_net": false',kwargs['data'])
                self.assertIn(CHROOT.encode(),kwargs['data'])
                self.assertTrue(kwargs['headers']['Authorization'].startswith('Basic '))
                return row
            if path=='/build/7':return row
            raise AssertionError('unexpected API')
        return api,calls

    def submit(self, product, api):
        return first_submit(product,'1.2.3',PROFILES[product][0]+'-1.2.3-1.copr.src.rpm',b'\xed\xab\xee\xdbfixture','synthetic-login','synthetic-token',request=api)

    def test_given_empty_exact_project_when_first_submit_then_single_post_and_readback(self):
        for product in PROJECTS:
            api,calls=self.api(product)
            result=self.submit(product,api)
            self.assertEqual(result,{'state':'submitted_not_verified','version':'1.2.3','build_id':7,'provider_state':'pending'})
            self.assertEqual(sum(p=='/build/create/upload' for p,_ in calls),1)
            self.assertEqual(calls[-1][0],'/build/7')

    def test_given_nonempty_or_wrong_project_when_submit_then_no_write(self):
        product='CFVigil'
        for options in ({'initial':[self.fixture(product)]},{'incorrect':True}):
            api,calls=self.api(product,**options)
            with self.assertRaises(ValueError):self.submit(product,api)
            self.assertFalse(any(path=='/build/create/upload' for path,_ in calls))

    def test_given_ambiguous_submission_when_reconciled_then_never_retry_post(self):
        api,calls=self.api('RepoTicker',ambiguous=True)
        with self.assertRaisesRegex(ValueError,'submission-uncertain'):
            self.submit('RepoTicker',api)
        self.assertEqual(sum(path=='/build/create/upload' for path,_ in calls),1)
        self.assertTrue(calls[-1][0].startswith('/build/list?'))

    def test_given_bound_prepared_artifact_when_admitted_then_exact_bytes_or_refusal(self):
        product='RepoTicker';repo,manifest,_=fixtures.CoprReleaseAdmissionTests().fixture(product);source=manifest['files'][-1]
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);directory=root/'prepared';directory.mkdir();template=root/'source.spec';template.write_bytes(b'fixture spec')
            name='repoticker-1.2.3-1.copr.src.rpm';data=b'\xed\xab\xee\xdbfixture';sha=hashlib.sha256(data).hexdigest()
            srpm=directory/name;srpm.write_bytes(data);side=directory/(name+'.sha256');side.write_text(f'{sha}  {name}\n')
            receipt=dict(schema=1,state='prepared_not_submitted',source_authority='manifest_input',channel='copr',product=product,package='repoticker',version='1.2.3',commit=manifest['commit'],source=source,release_run_id=17,template_sha256=hashlib.sha256(template.read_bytes()).hexdigest(),requested_release='1.copr%{?dist}',spec_sha256='e'*64,srpm=dict(name=name,sha256=sha,size=len(data)))
            meta=directory/'copr-prepared.json';meta.write_text(json.dumps(receipt))
            def admit(*args):return b'fixture',manifest,source
            def check(expected=sha):return check_prepared(product,repo,'17',directory,expected,template,admit_release=admit)
            self.assertEqual(check(),('1.2.3',name,data))
            for field,value in (('commit','b'*40),('release_run_id',18),('state','submitted'),('source',{}),('requested_release','1.obs'),('srpm',{})):
                meta.write_text(json.dumps(receipt | {field:value}))
                with self.subTest(field=field),self.assertRaises(ValueError):check()
            meta.write_text(json.dumps(receipt))
            with self.assertRaises(ValueError):check('c'*64)
            srpm.write_bytes(data+b'x')
            with self.assertRaises(ValueError):check()
            srpm.write_bytes(data);side.write_text('broken')
            with self.assertRaises(ValueError):check()
