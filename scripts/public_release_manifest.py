"""Offline conformance for the public download pointer, never a publisher."""
from __future__ import annotations

from datetime import datetime
import json
import re

MAX_BYTES = 8192
BASE = 'https://download.morozhenko.com/dist/'
ROOT_FIELDS = {'schema', 'product', 'version', 'tag', 'commit', 'revision',
               'published_at', 'release_notes', 'files'}
FILE_FIELDS = {'platform', 'arch', 'flavor', 'format', 'url', 'sha256', 'size'}
SNAP_PAIR = (('linux', 'x64', 'desktop', 'snap'), ('linux', 'x64', 'desktop', 'snap-assert'))
MAX_SNAP_ASSERT_BYTES = 1024**2


def require(condition):
    if not condition:
        raise ValueError('Invalid public release manifest')


def version_parts(version):
    require(isinstance(version, str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,9})\.(?:0|[1-9][0-9]{0,9})\.(?:0|[1-9][0-9]{0,9})', version))
    parts = tuple(map(int, version.split('.')))
    require(all(p <= 2147483647 for p in parts))
    return parts


def registry(product, version, revision):
    """Return required and optional tuple/path maps; optional is not enabled."""
    version_parts(version)
    require(product in ('RepoTicker', 'CFVigil', 'ArcVault', 'Picturix', 'rQuickShare'))
    linux = 'linux', 'x64', 'desktop'
    win = 'windows', 'x64', 'desktop', 'inno' if product in ('Picturix', 'ArcVault') else 'nsis'
    if product == 'rQuickShare':
        require(type(revision) is int and 0 < revision <= 2147483647)
        name = f'linux/rquickshare-native_{version}-{revision}_'
        return ({(*linux, 'deb'): name + 'amd64.deb'},
                {('linux', 'arm64', 'desktop', 'deb'): name + 'arm64.deb'}, 1024**3)
    require(revision is None)
    if product == 'Picturix':
        return ({(*linux, 'appimage'): f'linux/Picturix-{version}-linux-x64.AppImage',
                 ('linux', 'x64', 'cli', 'tar.gz'): f'linux/Picturix-CLI-{version}-linux-x64.tar.gz',
                 win: f'windows/Picturix-Setup-{version}-win-x64.exe'},
                {('macos', arch, 'desktop', 'dmg'): f'macos/Picturix-{version}-macos-{arch}.dmg' for arch in ('x64', 'arm64')},
                5_000_000_000)
    required = {win: f'windows/{product}-Setup-{version}-win-x64.exe'}
    if product == 'ArcVault':
        required[(*linux, 'deb')] = f'linux/ArcVault-{version}-linux-amd64.deb'
        return required, {}, 350 * 1024**2
    slug = product.lower()
    required[(*linux, 'deb')] = f'linux/{slug}_{version}_amd64.deb'
    required[(*linux, 'appimage')] = f'linux/{product}-{version}-linux-x64.AppImage'
    rpm = 'cf-vigil' if product == 'CFVigil' else slug
    optional = {(*linux, 'tar.gz'): f'linux/{product}-{version}-linux-x64.tar.gz',
                (*linux, 'rpm'): f'linux/{rpm}-{version}-1.x86_64.rpm'}
    if product == 'CFVigil':
        optional.update({SNAP_PAIR[0]: f'linux/cfvigil_{version}_amd64.snap',
                         SNAP_PAIR[1]: f'linux/cfvigil_{version}_amd64.assert'})
    return required, optional, 350 * 1024**2


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def parse(raw, product, *, enabled_optional=None):
    """Return validated public data; producers pass exact enabled optional tuples."""
    require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_pairs)
    except (UnicodeError, RecursionError, ValueError) as error:
        raise ValueError('Invalid public release manifest') from error
    require(type(value) is dict and set(value) == ROOT_FIELDS)
    require(type(value['schema']) is int and value['schema'] == 2 and value['product'] == product)
    version_parts(value['version'])
    require(value['tag'] == ('native/v' if product == 'rQuickShare' else 'v') + value['version'])
    require(isinstance(value['commit'], str) and re.fullmatch(r'[a-f0-9]{40}', value['commit']))
    required, optional, limit = registry(product, value['version'], value['revision'])
    stamp = value['published_at']
    if product in ('Picturix', 'ArcVault'):
        require(isinstance(stamp, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', stamp))
        datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')
    else:
        require(stamp is None)
    notes = value['release_notes']
    if product == 'ArcVault':
        require(type(notes) is dict and set(notes) == {'en'} and isinstance(notes['en'], str) and 0 < len(notes['en']) <= 500 and notes['en'].strip())
    else:
        require(notes is None)
    files = value['files']
    require(type(files) is list and 0 < len(files) <= len(required) + len(optional))
    paths = required | optional
    seen = set()
    for item in files:
        require(type(item) is dict and set(item) == FILE_FIELDS)
        key = tuple(item[field] for field in ('platform', 'arch', 'flavor', 'format'))
        require(all(type(part) is str for part in key) and key in paths and key not in seen)
        require(item['url'] == BASE + product + '/' + paths[key])
        require(isinstance(item['sha256'], str) and re.fullmatch(r'[a-f0-9]{64}', item['sha256']))
        require(type(item['size']) is int and 0 < item['size'] <=
                (MAX_SNAP_ASSERT_BYTES if key == SNAP_PAIR[1] else limit))
        seen.add(key)
    require(set(required) <= seen)
    if product == 'Picturix':
        require(not seen.intersection(optional) or set(optional) <= seen)
    if product == 'CFVigil':
        require(not seen.intersection(SNAP_PAIR) or set(SNAP_PAIR) <= seen)
    if enabled_optional is not None:
        enabled = set(enabled_optional)
        require(enabled <= optional.keys() and seen == required.keys() | enabled)
    return value


def append_snap_pair(prior_raw, pair):
    """Offline exact monotonic amendment; publisher owns trust and CAS checks."""
    prior = parse(prior_raw, 'CFVigil')
    require(type(pair) is list and len(pair) == 2)
    keys = ('platform', 'arch', 'flavor', 'format')
    require(all(type(item) is dict and set(item) == FILE_FIELDS for item in pair))
    require(tuple(tuple(item[field] for field in keys) for item in pair) == SNAP_PAIR)
    existing = [item for item in prior['files'] if tuple(item[field] for field in keys) in SNAP_PAIR]
    if existing:
        require(existing == pair)
        return prior
    amended = prior | {'files': prior['files'] + pair}
    return parse(json.dumps(amended, separators=(',', ':')).encode(), 'CFVigil')
