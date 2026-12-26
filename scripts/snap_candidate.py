#!/usr/bin/env python3
"""Stage and verify the isolated, unsigned Snap candidate; no installation."""
import argparse
import re
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / 'packaging/snap'
ASSETS = {
    'usr/bin/launch-cfvigil': PACKAGING / 'launch-cfvigil',
    'usr/share/applications/cfvigil.desktop': PACKAGING / 'cfvigil.desktop',
    'usr/share/icons/hicolor/256x256/apps/cfvigil.png': ROOT / 'apps/desktop/src-tauri/icons/icon.png',
    'usr/share/doc/cfvigil/LICENSE': ROOT / 'LICENSE',
    'usr/share/doc/cfvigil/NOTICE': ROOT / 'NOTICE',
}
BINARY = 'usr/bin/cfvigil'
ALLOWED_PLUGS = {
    'network': 'network', 'desktop': 'desktop', 'desktop-legacy': 'desktop-legacy',
    'opengl': 'opengl', 'wayland': 'wayland', 'x11': 'x11', 'gsettings': 'gsettings',
    'gtk-3-themes': 'content', 'icon-themes': 'content', 'sound-themes': 'content',
    'gnome-46-2404': 'content', 'gpu-2404': 'content',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def source_version():
    version = subprocess.check_output(
        ['node', str(ROOT / 'scripts/candidate-version.mjs'), '--check'], text=True
    ).strip()
    require(re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version),
            'Invalid source version')
    return version


def verify_binary(binary):
    require(binary.is_file() and not binary.is_symlink() and binary.stat().st_size > 0
            and os.access(binary, os.X_OK), 'Missing regular candidate executable')
    def readelf(option):
        try:
            return subprocess.check_output(['readelf', option, str(binary)], text=True,
                                           env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'},
                                           stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError as error:
            raise ValueError('Invalid candidate ELF') from error
    header, dynamic, segments = (readelf(option) for option in ('-h', '-d', '-l'))
    require(re.search(r'^\s*Class:\s+ELF64\s*$', header, re.M) and
            re.search(r'^\s*Machine:\s+Advanced Micro Devices X86-64\s*$', header, re.M) and
            re.search(r'^\s*Type:\s+(?:EXEC|DYN)\b', header, re.M) and
            re.search(r'^\s*INTERP\s', segments, re.M), 'Expected x86_64 executable')
    require(re.search(r'\(NEEDED\).*\[libsecret-1\.so\.0\]', dynamic),
            'Candidate does not link the required Secret portal library')


def stage(binary, project, grade="devel"):
    require(grade in {"devel", "stable"}, "Invalid requested Snap grade")
    version = source_version()
    verify_binary(binary)
    require(not project.exists() and not project.is_symlink(), 'Candidate project must be new')
    template = (PACKAGING / 'snapcraft.yaml.in').read_text()
    require(template.count('@VERSION@') == 1 and template.count('grade: devel\n') == 1,
            'Invalid staged Snap template')
    template = template.replace('grade: devel\n', f'grade: {grade}\n')
    (project / 'snap').mkdir(parents=True, mode=0o700)
    (project / 'snap/snapcraft.yaml').write_text(template.replace('@VERSION@', version))
    for relative, source in ({BINARY: binary} | ASSETS).items():
        require(source.is_file() and not source.is_symlink() and source.stat().st_size > 0,
                'Missing regular candidate asset')
        target = project / 'payload' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o755 if relative.startswith('usr/bin/') else 0o644)
    return version


def validate_metadata(meta, version, grade="devel"):
    require(grade in {"devel", "stable"}, "Invalid requested Snap grade")
    require(isinstance(meta, dict), 'Invalid Snap metadata')
    for key, value in {'name': 'cfvigil', 'version': version, 'base': 'core24',
                       'confinement': 'strict', 'architectures': ['amd64']}.items():
        require(meta.get(key) == value, 'Invalid Snap ' + key)
    # Grade is a build-time Snapcraft attribute and may be absent from snap.yaml.
    require(meta.get('grade', grade) == grade, 'Invalid Snap grade')
    require(not meta.get('slots'), 'Unexpected Snap slots')
    # The core24 GNOME extension declares this configure hook for font setup.
    # No extra hook, slot, interface or command-chain entry is admitted.
    require(meta.get('hooks') == {
        'configure': {
            'plugs': ['desktop'],
            'command-chain': ['snap/command-chain/hooks-configure-fonts'],
        },
    }, 'Unexpected or missing GNOME font configure hook')
    apps = meta.get('apps')
    require(isinstance(apps, dict) and set(apps) == {'cfvigil'}, 'Unexpected Snap applications')
    app = apps['cfvigil']
    require(isinstance(app, dict) and app.get('command') == 'usr/bin/launch-cfvigil' and
            app.get('autostart') == 'CFVigil.desktop' and not app.get('daemon') and
            not app.get('slots'), 'Invalid confined application entry')
    plugs = app.get('plugs')
    require(isinstance(plugs, list) and all(isinstance(p, str) for p in plugs) and
            len(set(plugs)) == len(plugs) and {'network', 'desktop'} <= set(plugs) <= set(ALLOWED_PLUGS),
            'Unexpected or missing application interfaces')
    declared = meta.get('plugs', {})
    require(isinstance(declared, dict) and set(declared) <= set(ALLOWED_PLUGS),
            'Unexpected declared interfaces')
    for name, value in declared.items():
        interface = value.get('interface', name) if isinstance(value, dict) else value or name
        require(interface == ALLOWED_PLUGS[name], 'Unexpected interface mapping')


def verify(snap, project, grade="devel"):
    require(grade in {"devel", "stable"}, "Invalid requested Snap grade")
    import yaml  # CI-only, pinned by requirements-ci.txt.
    version = source_version()
    require(snap.is_file() and not snap.is_symlink() and snap.stat().st_size > 0,
            'Missing candidate archive')
    def extract(path):
        return subprocess.check_output(['unsquashfs', '-cat', str(snap), path])
    recipe = yaml.safe_load((project / 'snap/snapcraft.yaml').read_text())
    require(isinstance(recipe, dict) and recipe.get('grade') == grade and
            recipe.get('version') == version and recipe.get('confinement') == 'strict',
            'Invalid staged candidate recipe')
    validate_metadata(yaml.safe_load(extract('meta/snap.yaml')), version, grade)
    for relative in (BINARY, *ASSETS):
        require(extract(relative) == (project / 'payload' / relative).read_bytes(),
                'Candidate payload differs: ' + relative)
    # The exported launcher must exist as well as the exact staged desktop file.
    exported = extract('meta/gui/cfvigil.desktop').decode('utf-8')
    require(re.search(r'^Exec=cfvigil\s*$', exported, re.M), 'Invalid exported desktop launcher')
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    staging = sub.add_parser('stage')
    staging.add_argument('--binary', type=Path, required=True)
    staging.add_argument('--project', type=Path, required=True)
    staging.add_argument('--grade', choices=('devel', 'stable'), default='devel')
    checking = sub.add_parser('verify')
    checking.add_argument('--snap', type=Path, required=True)
    checking.add_argument('--project', type=Path, required=True)
    checking.add_argument('--grade', choices=('devel', 'stable'), default='devel')
    args = parser.parse_args()
    result = stage(args.binary, args.project, args.grade) if args.operation == 'stage' else verify(args.snap, args.project, args.grade)
    print(result)


if __name__ == '__main__':
    main()
