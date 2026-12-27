"""CI structure plus real Git and actual Bash admission; no product mocks."""
from pathlib import Path
import os
import copy
import sys
import shutil
import subprocess
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import snap_candidate
SPEC = {'workflow': 'checks.yml', 'gate': 'stable', 'gate_name': 'Stable UI and Rust verification', 'workers': ['javascript', 'distribution', 'rust'], 'results': {'JS_RESULT': 'javascript', 'PYTHON_RESULT': 'distribution', 'RUST_RESULT': 'rust'}, 'budgets': {'scope': 5, 'javascript': 10, 'distribution': 10, 'rust': 20, 'stable': 5}, 'caches': 1, 'once': ['node --test tests/*.test.mjs', "python3 -m unittest discover -s tests -p 'test_release_*.py'", 'cargo check --locked -p cfvigil', 'cargo test --locked -p cfvigil', 'cargo check --locked -p cfvigil --features snap-portal', 'cargo test --locked -p cfvigil --features snap-portal snap_portal::tests', 'cargo check --locked -p cfvigil --features flatpak-portal', 'cargo test --locked -p cfvigil --features flatpak-portal flatpak_']}
WRITER = "${{ github.ref == 'refs/heads/dev' && github.event_name != 'pull_request' }}"
CACHE = 'Swatinem/rust-cache@d1527c8f67ef9af357290475d4af4b0fab8f12e0'

def workflow(name):
    return yaml.load((ROOT / '.github/workflows' / name).read_text(), Loader=yaml.BaseLoader)

class CIPolicyTests(unittest.TestCase):
    def setUp(self):
        self.doc = workflow(SPEC['workflow'])
        self.gate = self.doc['jobs'][SPEC['gate']]

    def test_GivenOrdinaryJobs_WhenParsed_ThenBudgetsDAGAndTrustRemainStrict(self):
        self.assertEqual(self.doc['permissions'], {'contents': 'read'})
        self.assertEqual(self.doc['on']['push'], {'branches':['dev'], 'paths':['ci/run-preflight.txt']})
        self.assertEqual(set(self.doc['jobs']), set(SPEC['budgets']))
        self.assertEqual(self.doc['concurrency']['cancel-in-progress'], 'true')
        self.assertNotIn('paths', self.doc['on']['pull_request'])
        for name, budget in SPEC['budgets'].items():
            job = self.doc['jobs'][name]
            self.assertEqual(job['timeout-minutes'], str(budget), name)
            self.assertNotIn('environment', job)
            self.assertNotIn('continue-on-error', job)
            for step in job.get('steps', []):
                self.assertNotIn('continue-on-error', step)
                if step.get('uses', '').startswith('actions/checkout@'):
                    self.assertEqual(step['with']['persist-credentials'], 'false')
            if name in SPEC['workers']:
                self.assertEqual(job['needs'], 'scope')
                self.assertEqual(job['if'], "needs.scope.outputs.required == 'true'")
        self.assertEqual(self.gate['name'], SPEC['gate_name'])
        self.assertEqual(self.gate['if'], 'always()')
        self.assertEqual(self.gate['needs'], ['scope', *SPEC['workers']])
        expected = {'SCOPE_RESULT':'${{ needs.scope.result }}', 'REQUIRED':'${{ needs.scope.outputs.required }}'}
        expected.update({key:'${{ needs.' + job + '.result }}' for key,job in SPEC['results'].items()})
        self.assertEqual(self.gate['env'], expected)
        self.assertNotIn('${{ secrets.', str(self.doc))

    def test_GivenCachesAndCommands_WhenParsed_ThenOnlyTrustedWritersAndOneStablePassRemain(self):
        caches = [s['with'] for j in self.doc['jobs'].values() for s in j.get('steps', []) if s.get('uses') == CACHE]
        self.assertEqual(len(caches), SPEC['caches'])
        self.assertEqual(len({c['shared-key'] for c in caches}), len(caches))
        for cache in caches:
            self.assertEqual(cache['save-if'], WRITER)
        commands = '\n'.join(s.get('run','') for j in self.doc['jobs'].values() for s in j.get('steps', []))
        self.assertNotIn('seq 1 10', commands)
        self.assertNotIn('continue-on-error', commands)
        lines = [line.strip() for line in commands.splitlines()]
        for command in SPEC['once']:
            self.assertEqual(lines.count(command), 1, command)
        rust_checks = [line for line in lines if line.startswith(('cargo test ', 'cargo check '))]
        self.assertCountEqual(rust_checks, [line for line in SPEC['once'] if line.startswith('cargo ')])
        for line in lines:
            if any('cargo ' + verb in line for verb in ('test ', 'check ', 'clippy ')):
                self.assertIn('--locked', line)

    def test_GivenDevelopmentCandidates_WhenParsed_ThenOnlyTheirDeliberateTriggersCanBuildPrivatePackages(self):
        for name,marker in (('package-candidate.yml','ci/run-package-candidate.txt'),('windows-candidate.yml','ci/run-windows-candidate.txt'),('snap-candidate.yml','ci/run-snap-candidate.txt')):
            with self.subTest(workflow=name):
                doc=workflow(name)
                expected = {'push': {'branches': ['dev'], 'paths': [marker]}}
                if name == 'snap-candidate.yml':
                    expected['workflow_dispatch'] = ''
                self.assertEqual(doc['on'], expected)
                self.assertEqual(doc['permissions'],{'contents':'read'})
                for job in doc['jobs'].values():self.assertNotIn('environment',job)
                self.assertNotIn('CFVIGIL_R2_',str(doc))
                self.assertNotIn('CFVIGIL_APT_SIGNING',str(doc))

    def run_gate(self, values):
        self.assertEqual(len(self.gate['steps']), 1)
        return subprocess.run(['bash','-c',self.gate['steps'][0]['run']], env={**os.environ,**values},
                              capture_output=True, text=True, timeout=10).returncode

    def test_GivenDependencyOutcomes_WhenAdmissionRuns_ThenOnlyExactApplicableEvidencePasses(self):
        keys = list(SPEC['results'])
        for required, expected in (('true','success'), ('false','skipped')):
            values = dict(SCOPE_RESULT='success', REQUIRED=required, **dict.fromkeys(keys,expected))
            self.assertEqual(self.run_gate(values), 0)
            for key in keys:
                for result in ('success','failure','cancelled','skipped',''):
                    if result == expected: continue
                    with self.subTest(required=required,key=key,result=result):
                        self.assertNotEqual(self.run_gate({**values,key:result}),0)
        for result,required in (('failure','true'),('cancelled','true'),('skipped','false'),('','true'),('success',''),('success','unknown')):
            self.assertNotEqual(self.run_gate(dict(SCOPE_RESULT=result, REQUIRED=required, **dict.fromkeys(keys,'success'))),0)

    def exercise(self, paths, operation='add', event='pull_request'):
        with tempfile.TemporaryDirectory(prefix='ci-scope-') as temp:
            root=Path(temp)
            def git(*args):
                return subprocess.check_output(['git','-c','commit.gpgsign=false','-c','core.hooksPath=/dev/null',
                    '-c','user.name=Fixture','-c','user.email=fixture@invalid.example',*args],cwd=root,stderr=subprocess.DEVNULL,text=True)
            git('init','-q','-b','base')
            (root/'initial').write_text('base\n')
            if operation in ('rename','delete'):
                p=root/paths[0];p.parent.mkdir(parents=True,exist_ok=True);p.write_text('fixture\n'*20)
            git('add','-A');git('commit','-qm','base')
            if event=='pull_request':
                git('checkout','-qb','changes')
                if operation=='add':
                    for name in paths:
                        p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('changed\n')
                elif operation=='rename':
                    (root/paths[1]).parent.mkdir(parents=True,exist_ok=True);git('mv',*paths)
                elif operation=='delete': (root/paths[0]).unlink()
                git('add','-A');git('commit','--allow-empty','-qm','change')
                git('checkout','-q','base');git('merge','--no-ff','-qm','merge','changes')
            output=root/'output'
            run=subprocess.run(['bash',str(ROOT/'scripts/ci-pr-scope.sh')],cwd=root,
                env={**os.environ,'GITHUB_EVENT_NAME':'pull_request' if event=='unmerged' else event,'GITHUB_OUTPUT':str(output)},
                capture_output=True,text=True)
            return run.returncode,output.read_text() if output.exists() else ''

    def test_GivenRealGitChanges_WhenClassified_ThenOnlyKnownProseSkipsAndBothRenameSidesCount(self):
        cases=[(['README.md','docs/guide.md'],'add',False),(['docs/config.json'],'add',True),
          (['docs/prototypes/bus.conf'],'add',True),(['apps/desktop/ui/README.md'],'add',True),
          (['.github/workflows/recover-release.yml'],'add',True),(['scripts/helper.py'],'add',True),(['.unknown'],'add',True),(['other.md'],'add',True),
          (['src/line\nname.rs'],'add',True),(['docs/a.md','src/a.rs'],'add',True),
          (['src/a.rs','docs/a.md'],'rename',True),(['docs/a.md','src/a.rs'],'rename',True),
          (['docs/old.md','docs/new.md'],'rename',False),(['src/a.rs'],'delete',True),(['docs/a.md'],'delete',False)]
        for paths,operation,required in cases:
            with self.subTest(paths=paths,operation=operation):
                code,output=self.exercise(paths,operation)
                self.assertEqual(code,0)
                self.assertEqual(output,'required='+str(required).lower()+'\n')

    def test_GivenMissingMetadataOrExplicitDispatch_WhenClassified_ThenNoFalseSkipIsProduced(self):
        for event in ('push','workflow_dispatch'):
            self.assertEqual(self.exercise([],event=event),(0,'required=true\n'))
        for event in ('schedule','unmerged','pull_request',''):
            self.assertNotEqual(self.exercise([],event=event)[0],0)
        env={**os.environ,'GITHUB_EVENT_NAME':'workflow_dispatch'};env.pop('GITHUB_OUTPUT',None)
        run=subprocess.run(['bash',str(ROOT/'scripts/ci-pr-scope.sh')],env=env,capture_output=True,text=True)
        self.assertNotEqual(run.returncode,0)

class SnapCandidatePolicyTests(unittest.TestCase):
    def setUp(self):
        self.version = snap_candidate.source_version()
        self.meta = {
            'name': 'cfvigil', 'version': self.version, 'base': 'core24',
            'grade': 'devel', 'confinement': 'strict', 'architectures': ['amd64'],
            'hooks': {'configure': {'plugs': ['desktop'],
                                    'command-chain': ['snap/command-chain/hooks-configure-fonts']}},
            'apps': {'cfvigil': {'command': 'usr/bin/launch-cfvigil',
                                 'autostart': 'CFVigil.desktop',
                                 'plugs': ['network', 'desktop', 'desktop-legacy', 'wayland', 'x11',
                                           'opengl', 'gsettings', 'gtk-3-themes', 'gnome-46-2404']}},
            'plugs': {'gtk-3-themes': {'interface': 'content'}, 'gnome-46-2404': {'interface': 'content'},
                      'desktop': {'interface': 'desktop', 'mount-host-font-cache': False}},
        }

    def test_GivenCandidateWorkflow_WhenParsed_ThenOnlyDeliberateDevBuildsAreAdmitted(self):
        doc = workflow('snap-candidate.yml')
        self.assertEqual(doc['on'], {'push': {'branches': ['dev'],
                         'paths': ['ci/run-snap-candidate.txt']}, 'workflow_dispatch': ''})
        self.assertEqual(doc['permissions'], {'contents': 'read'})
        self.assertEqual(doc['concurrency'], {'group': 'cfvigil-snap-candidate-${{ github.ref }}',
                                              'cancel-in-progress': 'true'})
        self.assertEqual(set(doc['jobs']), {'snap-candidate'})
        job = doc['jobs']['snap-candidate']
        self.assertEqual(job['if'], "github.ref == 'refs/heads/dev'")
        self.assertNotIn('environment', job)
        self.assertEqual(job['steps'][0]['with']['persist-credentials'], 'false')

    def test_GivenCandidateRecipe_WhenParsed_ThenOnlyConfinedDevelopmentBuildIsConfigured(self):
        recipe = yaml.safe_load((ROOT / 'packaging/snap/snapcraft.yaml.in').read_text().replace('@VERSION@', self.version))
        self.assertEqual(recipe['version'], self.version)
        self.assertEqual(recipe['name'], 'cfvigil')
        self.assertEqual(recipe['base'], 'core24')
        self.assertEqual(recipe['confinement'], 'strict')
        self.assertEqual(recipe['grade'], 'devel')
        self.assertEqual(set(recipe['platforms']), {'amd64'})
        self.assertEqual(recipe['apps'], {'cfvigil': {'command': 'usr/bin/launch-cfvigil',
                         'desktop': 'usr/share/applications/cfvigil.desktop', 'autostart': 'CFVigil.desktop',
                         'extensions': ['gnome'], 'plugs': ['network']}})
        self.assertEqual(recipe['parts']['cfvigil']['source'], 'payload')
        self.assertIn('libsecret-1-0', recipe['parts']['cfvigil']['stage-packages'])
        product = __import__('json').loads((ROOT / 'apps/desktop/src-tauri/tauri.conf.json').read_text())
        self.assertEqual(recipe['apps']['cfvigil']['autostart'], product['productName'] + '.desktop')
        job = workflow('snap-candidate.yml')['jobs']['snap-candidate']
        self.assertEqual(job['runs-on'], 'ubuntu-24.04')
        self.assertEqual(job['timeout-minutes'], '60')
        commands = '\n'.join(step.get('run', '') for step in job['steps'])
        self.assertIn('cargo build --release --locked -p cfvigil --features snap-portal', commands)
        self.assertIn('scripts/snap_candidate.py verify', commands)
        self.assertIn('sudo /snap/bin/snapcraft pack --destructive-mode', commands)
        self.assertNotIn('snapcraft upload', commands)
        self.assertNotIn('snapcraft release', commands)
        self.assertNotIn('snap install --dangerous', commands)
        self.assertNotIn('${{ secrets.', str(job))
        upload = job['steps'][-1]['with']
        self.assertEqual(upload['retention-days'], '1')
        self.assertEqual(upload['if-no-files-found'], 'error')
        self.assertEqual(len(upload['path'].splitlines()), 2)

    def test_GivenStableSnapSource_WhenParsed_ThenSelectionAndIndependentAdmissionRemainStrict(self):
        release = workflow('protected-release.yml')
        job = release['jobs']['snap']
        self.assertEqual(job['needs'], 'validate')
        self.assertEqual(job['if'], "needs.validate.outputs.snap_enabled == 'true'")
        self.assertNotIn('environment', job)
        commands = '\n'.join(step.get('run','') for step in job['steps'])
        self.assertIn('cargo build --release --locked -p cfvigil --features snap-portal',commands)
        self.assertIn('snap_candidate.py stage --grade stable',commands)
        self.assertIn('snap_release.py seal',commands)
        self.assertNotIn('${{ secrets.', str(job))
        gate=release['jobs']['build-gate']
        self.assertEqual(gate['needs'],['validate','linux','windows','snap'])
        self.assertIn("needs.snap.result == 'success'",gate['if'])
        self.assertIn("needs.snap.result == 'skipped'",gate['if'])
        self.assertEqual(job['steps'][-1]['with']['retention-days'],'1')
        admission=workflow('snap-release.yml')
        self.assertEqual(set(admission['on']),{'workflow_dispatch'})
        self.assertEqual(admission['permissions'],{'contents':'read','actions':'read'})
        self.assertNotIn('${{ secrets.',str(admission))
        self.assertNotIn('snapcraft upload',str(admission))
        self.assertNotIn('snapcraft release',str(admission))
        self.assertNotIn('--dangerous',str(admission))

    def test_GivenSnapMetadata_WhenValidated_ThenOnlyExpectedIdentityAndPermissionsPass(self):
        snap_candidate.validate_metadata(self.meta, self.version)
        snap_candidate.validate_metadata({**self.meta, 'grade': 'stable'}, self.version, 'stable')
        with self.assertRaises(ValueError):
            snap_candidate.validate_metadata(self.meta, self.version, 'stable')
        without_grade = dict(self.meta)
        del without_grade['grade']
        snap_candidate.validate_metadata(without_grade, self.version)
        for key, value in {'name': 'other', 'version': '0.0.0', 'base': 'core22', 'grade': 'stable',
                           'confinement': 'classic', 'architectures': ['arm64'], 'hooks': {'install': {}},
                           'slots': {'unexpected': {}}}.items():
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    snap_candidate.validate_metadata({**self.meta, key: value}, self.version)
        for key, value in [('command', 'usr/bin/cfvigil'), ('autostart', 'other.desktop'), ('daemon', 'simple'),
                           ('slots', ['unexpected']), ('plugs', ['network']), ('plugs', ['desktop'])]:
            with self.subTest(key=key, value=value):
                meta = copy.deepcopy(self.meta)
                meta['apps']['cfvigil'][key] = value
                with self.assertRaises(ValueError):
                    snap_candidate.validate_metadata(meta, self.version)
        for plug in ['password-manager-service', 'home', 'system-files', 'personal-files', 'network-bind', 'process-control']:
            with self.subTest(plug=plug):
                meta = copy.deepcopy(self.meta)
                meta['apps']['cfvigil']['plugs'].append(plug)
                with self.assertRaises(ValueError):
                    snap_candidate.validate_metadata(meta, self.version)
                meta = copy.deepcopy(self.meta)
                meta['plugs'][plug] = {'interface': plug}
                with self.assertRaises(ValueError):
                    snap_candidate.validate_metadata(meta, self.version)
        meta = copy.deepcopy(self.meta)
        meta['plugs']['desktop']['interface'] = 'password-manager-service'
        with self.assertRaises(ValueError):
            snap_candidate.validate_metadata(meta, self.version)
        meta = copy.deepcopy(self.meta)
        meta['apps']['unexpected'] = meta['apps']['cfvigil']
        with self.assertRaises(ValueError):
            snap_candidate.validate_metadata(meta, self.version)

    def test_GivenGnomeFontHook_WhenValidated_ThenOnlyExactDesktopHookPasses(self):
        snap_candidate.validate_metadata(self.meta, self.version)
        absent = copy.deepcopy(self.meta)
        del absent['hooks']
        with self.assertRaises(ValueError):
            snap_candidate.validate_metadata(absent, self.version)
        for hooks in ({}, None, [], {'install': {}},
                      {'configure': {}, 'install': {}},
                      {'configure': {'plugs': ['desktop', 'network'],
                                     'command-chain': ['snap/command-chain/hooks-configure-fonts']}},
                      {'configure': {'plugs': ['password-manager-service'],
                                     'command-chain': ['snap/command-chain/hooks-configure-fonts']}},
                      {'configure': {'plugs': ['desktop'], 'command-chain': ['usr/bin/cfvigil']}},
                      {'configure': {'plugs': ['desktop'],
                                     'command-chain': ['snap/command-chain/hooks-configure-fonts', 'usr/bin/cfvigil']}},
                      {'configure': {'plugs': ['desktop'],
                                     'command-chain': ['snap/command-chain/hooks-configure-fonts'],
                                     'environment': {'UNEXPECTED': '1'}}}):
            with self.subTest(hooks=hooks), self.assertRaises(ValueError):
                snap_candidate.validate_metadata({**self.meta, 'hooks': hooks}, self.version)

    def test_GivenRealElfAndSquashfs_WhenStagedAndVerified_ThenBytesAndMetadataAreExact(self):
        with tempfile.TemporaryDirectory(prefix='snap-candidate-test-') as tmp:
            root = Path(tmp)
            # A real, inert ELF fixture exercises the dependency contract. It is not the application.
            (root / 'lib.c').write_text('int fixture(void) { return 7; }\n')
            (root / 'main.c').write_text('extern int fixture(void); int main(void) { return fixture(); }\n')
            lib = root / 'libsecret-1.so.0'
            binary = root / 'fixture'
            subprocess.run(['cc', '-shared', '-fPIC', '-Wl,-soname,libsecret-1.so.0', str(root / 'lib.c'), '-o', str(lib)], check=True)
            subprocess.run(['cc', str(root / 'main.c'), '-L'+str(root), '-l:libsecret-1.so.0', '-o', str(binary)], check=True)
            project = root / 'project'
            self.assertEqual(snap_candidate.stage(binary, project), self.version)
            self.assertEqual((project / 'payload' / snap_candidate.BINARY).read_bytes(), binary.read_bytes())
            existing = project / 'payload' / 'usr/bin/launch-cfvigil'
            self.assertEqual(existing.stat().st_mode & 0o777, 0o755)
            with self.assertRaises(ValueError):
                snap_candidate.stage(binary, project)
            with self.assertRaises(ValueError):
                snap_candidate.verify_binary(Path('/usr/bin/true'))
            with self.assertRaises(ValueError):
                snap_candidate.verify_binary(lib)
            link = root / 'link'
            link.symlink_to(binary)
            with self.assertRaises(ValueError):
                snap_candidate.verify_binary(link)
            payload = root / 'archive-root'
            shutil.copytree(project / 'payload', payload)
            (payload / 'meta/gui').mkdir(parents=True)
            (payload / 'meta/snap.yaml').write_text(yaml.safe_dump(self.meta))
            (payload / 'meta/gui/cfvigil.desktop').write_bytes((payload / 'usr/share/applications/cfvigil.desktop').read_bytes())
            snap = root / 'candidate.snap'
            def pack():
                subprocess.run(['mksquashfs', str(payload), str(snap), '-noappend', '-processors', '1', '-no-progress'],
                               check=True, stdout=subprocess.DEVNULL)
            pack()
            self.assertEqual(snap_candidate.verify(snap, project), self.version)
            # Keep the stage source authoritative: mutate only the exported artifact.
            meta = copy.deepcopy(self.meta)
            meta['confinement'] = 'devmode'
            (payload / 'meta/snap.yaml').write_text(yaml.safe_dump(meta))
            pack()
            with self.assertRaises(ValueError):
                snap_candidate.verify(snap, project)
            (payload / 'meta/snap.yaml').write_text(yaml.safe_dump(self.meta))
            (payload / 'usr/bin/launch-cfvigil').write_text('#!/bin/sh\nexit 0\n')
            pack()
            with self.assertRaises(ValueError):
                snap_candidate.verify(snap, project)
            (payload / 'usr/bin/launch-cfvigil').write_bytes(existing.read_bytes())
            (payload / 'meta/gui/cfvigil.desktop').write_text('[Desktop Entry]\nExec=usr/bin/cfvigil\n')
            pack()
            with self.assertRaises(ValueError):
                snap_candidate.verify(snap, project)

            stable_project = root / 'stable-project'
            self.assertEqual(snap_candidate.stage(binary, stable_project, 'stable'), self.version)
            self.assertIn('grade: stable\n', (stable_project / 'snap/snapcraft.yaml').read_text())
            (payload / 'meta/gui/cfvigil.desktop').write_bytes((payload / 'usr/share/applications/cfvigil.desktop').read_bytes())
            (payload / 'meta/snap.yaml').write_text(yaml.safe_dump({**self.meta, 'grade': 'stable'}))
            pack()
            self.assertEqual(snap_candidate.verify(snap, stable_project, 'stable'), self.version)
            with self.assertRaises(ValueError):
                snap_candidate.verify(snap, stable_project)


if __name__=='__main__': unittest.main()
