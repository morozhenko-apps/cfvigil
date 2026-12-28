"""Offline exact release provenance and bounded artifact transport tests."""
from copy import deepcopy
from io import BytesIO
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import sys
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from copr_release_admission import PROFILES, admit, download
from public_release_manifest import BASE, registry


class CoprReleaseAdmissionTests(unittest.TestCase):
    def fixture(self, product, *, include_tar=True):
        repo, workflow = PROFILES[product]
        version, commit = "1.2.3", "a" * 40
        required, optional, _ = registry(product, version, None)
        files = [dict(platform=k[0], arch=k[1], flavor=k[2], format=k[3], url=BASE+product+"/"+v,
                      size=10, sha256="b"*64) for k,v in required.items()]
        if include_tar:
            files.append(dict(platform="linux", arch="x64", flavor="desktop", format="tar.gz",
                              url=BASE+product+"/"+optional[("linux", "x64", "desktop", "tar.gz")],
                              size=10, sha256="c"*64))
        manifest = dict(schema=2, product=product, version=version, tag="v"+version, commit=commit,
                        revision=None, published_at=None, release_notes=None, files=files)
        run = dict(id=17,status="completed",conclusion="success",event="push",path=workflow+"@refs/tags/v1.2.3",
                   head_repository={"full_name":repo},head_sha=commit,head_branch="v1.2.3")
        ref = dict(ref="refs/tags/v1.2.3",object={"type":"commit","sha":commit})
        return repo, manifest, {f"repos/{repo}/actions/runs/17":run, f"repos/{repo}/git/ref/tags/v1.2.3":ref}

    def evaluate(self, product, repo, manifest, api, rid="17"):
        return admit(product, repo, rid, api=api.__getitem__, pointer=lambda _:json.dumps(manifest).encode())

    def test_given_published_exact_tag_when_admitted_then_archive_selected(self):
        for product in PROFILES:
            for annotated in (False, True):
                with self.subTest(product=product, annotated=annotated):
                    repo, manifest, api = self.fixture(product)
                    if annotated:
                        sha="d"*40
                        api[f"repos/{repo}/git/ref/tags/v1.2.3"]["object"]={"type":"tag","sha":sha}
                        api[f"repos/{repo}/git/tags/{sha}"]={"sha":sha,"tag":"v1.2.3","object":{"type":"commit","sha":manifest["commit"]}}
                    _, state, item=self.evaluate(product,repo,manifest,api)
                    self.assertEqual(state,manifest)
                    self.assertEqual(item,manifest["files"][-1])

    def test_given_untrusted_or_unfinished_run_when_admitted_then_refuse(self):
        for product in PROFILES:
            for field,value in {"id":18,"status":"in_progress","conclusion":"failure","event":"workflow_dispatch",
                                "path":".github/workflows/other.yml","head_repository":{"full_name":"other/repo"},
                                "head_sha":"d"*40,"head_branch":"dev"}.items():
                with self.subTest(product=product,field=field):
                    repo, manifest, api=self.fixture(product)
                    api[f"repos/{repo}/actions/runs/17"][field]=value
                    with self.assertRaises(ValueError):self.evaluate(product,repo,manifest,api)

    def test_given_missing_archive_or_different_tag_when_admitted_then_refuse(self):
        for product in PROFILES:
            for label in ('no-archive','old-schema','wrong-source','wrong-tag','foreign-url','wrong-repo','invalid-id','annotated-mismatch'):
                with self.subTest(product=product,label=label):
                    repo, manifest, api=self.fixture(product,include_tar=label!='no-archive')
                    rid='17'
                    if label=='old-schema':manifest['schema']=1
                    if label=='wrong-source':api[f'repos/{repo}/git/ref/tags/v1.2.3']['object']['sha']='d'*40
                    if label=='wrong-tag':api[f'repos/{repo}/git/ref/tags/v1.2.3']['ref']='refs/tags/v0.0.1'
                    if label=='foreign-url':manifest['files'][-1]['url']='https://example.invalid/artifact'
                    if label=='wrong-repo':repo='other/repo'
                    if label=='invalid-id':rid='17/../18'
                    if label=='annotated-mismatch':
                        sha='c'*40
                        api[f'repos/{repo}/git/ref/tags/v1.2.3']['object']={'type':'tag','sha':sha}
                        api[f'repos/{repo}/git/tags/{sha}']={'sha':sha,'tag':'v1.2.2','object':{'type':'commit','sha':manifest['commit']}}
                    with self.assertRaises(ValueError):self.evaluate(product,repo,manifest,api,rid)

    def test_given_exact_bytes_when_download_then_validate_and_never_overwrite(self):
        data=b'tested artifact'
        descriptor={'url':BASE+'RepoTicker/linux/RepoTicker-1.2.3-linux-x64.tar.gz',
                    'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/descriptor['url'].rsplit('/',1)[-1]
            download(descriptor,path,open_stream=lambda _:BytesIO(data))
            self.assertEqual(path.read_bytes(),data)
            with self.assertRaises(FileExistsError):download(descriptor,path,open_stream=lambda _:BytesIO(data))
            self.assertEqual(path.read_bytes(),data)
        for label,actual in [('short',data[:-1]),('long',data+b'x'),('tamper',b'x'+data[1:])]:
            with self.subTest(label=label),tempfile.TemporaryDirectory() as temp:
                path=Path(temp)/descriptor['url'].rsplit('/',1)[-1]
                with self.assertRaises(ValueError):download(descriptor,path,open_stream=lambda _:BytesIO(actual))


class ProductWorkflowContract(unittest.TestCase):
    def test_given_manual_preparation_when_workflow_parsed_then_no_provider_write(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        workflow = yaml.load((root / '.github/workflows/copr-release.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow['on']), {'workflow_dispatch', 'workflow_run'})
        self.assertEqual(workflow['permissions'], {'contents':'read','actions':'read'})
        self.assertEqual(set(workflow['jobs']), {'prepare','submit-first','status','verify-published','prepare-update','submit-update','verify-update','reconcile-source','reconcile-native'})
        job = workflow['jobs']['prepare']
        self.assertNotIn('environment', job)
        self.assertNotIn('secrets.', str(job))
        self.assertNotIn('secrets.', str(workflow['jobs']['status']))
        self.assertIn("github.event_name == 'workflow_dispatch'", job['if'])
        self.assertIn('!inputs.catch_up_update', job['if'])
        steps = job['steps']
        admit_step = next(step for step in steps if 'copr_release_admission.py' in step.get('run',''))
        self.assertIn('--product CFVigil', admit_step['run'])
        self.assertIn('--run-id "$RELEASE_RUN_ID"', admit_step['run'])
        self.assertEqual(admit_step['env']['GH_TOKEN'], '${{ github.token }}')
        upload = next(step['with'] for step in steps if step.get('uses','').startswith('actions/upload-artifact@'))
        self.assertEqual(upload['retention-days'], '1')
        self.assertEqual(upload['if-no-files-found'], 'error')
        self.assertEqual(len(upload['path'].splitlines()), 3)
        submit = workflow['jobs']['submit-first']
        self.assertEqual(submit['environment'], 'copr-release')
        for required in ('inputs.submit_first', "refs/heads/main", 'vars.COPR_SUBMISSION_ENABLED', 'github.run_attempt == 1', "inputs.verify_build_id == ''"):
            self.assertIn(required, submit['if'])
        self.assertEqual(workflow['on']['workflow_dispatch']['inputs']['submit_first']['default'], 'false')
        self.assertIn('needs.prepare.outputs.artifact_id', str(submit))
        self.assertIn('needs.prepare.outputs.srpm_sha256', str(submit))
        self.assertIn('scripts/copr_first_provider.py first-submit', str(submit))
        self.assertIn('COPR_LOGIN', str(submit));self.assertIn('COPR_TOKEN', str(submit))
        self.assertIn('scripts/copr_first_provider.py status', str(workflow['jobs']['status']))
        self.assertIn('COPR first submission is not enabled', str(job))

    def test_given_acceptance_mode_when_workflow_parsed_then_read_only_exact_signed_transaction(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        workflow = yaml.load((root / '.github/workflows/copr-release.yml').read_text(), Loader=yaml.BaseLoader)
        gate = workflow['jobs']['verify-published']
        self.assertIn("inputs.verify_build_id != ''",gate['if'])
        self.assertNotIn('environment',gate)
        self.assertNotIn('secrets.',str(gate))
        self.assertNotIn('first-submit',str(gate))
        self.assertIn('"$SUBMIT_FIRST" == false',str(gate))
        source = next(step for step in gate["steps"] if "verify-source" in step.get("run",""))
        self.assertIn('--expected-sha "$SRPM_SHA"',source["run"])
        self.assertEqual(source["env"]["SRPM_SHA"], "${{ inputs.verify_srpm_sha256 }}")
        native = next(step for step in gate["steps"] if "copr_native_acceptance.sh" in step.get("run",""))
        self.assertEqual(native["env"]["RPM_SHA"], "${{ inputs.verify_rpm_sha256 }}")
        self.assertEqual(native["env"]["KEY_FINGERPRINT"], "${{ inputs.verify_key_fingerprint }}")
        self.assertNotIn("SRPM_SHA",native["env"])
        script_path = root / 'scripts/copr_native_acceptance.sh'
        result = subprocess.run(["bash","-n",str(script_path)],capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr.decode())
        script = script_path.read_text()
        self.assertIn("gpgcheck=1",script)
        self.assertNotIn("gpgcheck=0",script)
        self.assertNotIn("--nogpgcheck",script)
        self.assertIn("--checksig --verbose",script)
        self.assertIn('python3 /copr-download.py key --version "$version"',script)
        self.assertIn('python3 /copr-download.py rpm --version "$version" --sha256 "$sha"',script)
        self.assertIn('target=/copr-download.py,readonly',script)
        self.assertNotIn("curl -L",script)
        self.assertIn('--setopt="system_cachedir=$work/cache"',script)
        self.assertIn('install --from-repo="$repo"',script)
        self.assertIn('reinstall --from-repo="$repo"',script)
        self.assertIn('source_name="cf-vigil-$version-$release.src.rpm"',script)
        self.assertIn("rpm -V",script)
        self.assertIn("ldd -r",script)
        self.assertIn("/usr/lib/CFVigil/gstreamer-1.0/libgsttauriasset.so",script)
        self.assertIn("/usr/share/metainfo/com.morozhenko.cfvigil.metainfo.xml",script)
        self.assertIn('product file left after removal',script)
        self.assertIn('synthetic data lost',script)
        self.assertIn("no GUI or device acceptance",script)
