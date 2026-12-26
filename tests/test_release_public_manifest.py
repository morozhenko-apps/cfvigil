import json
import unittest
from copy import deepcopy

from public_release_manifest import BASE, SNAP_PAIR, registry, parse, append_snap_pair

PRODUCTS = ('RepoTicker', 'CFVigil', 'ArcVault', 'Picturix', 'rQuickShare')


def raw(value):
    return json.dumps(value, separators=(',', ':')).encode()


def fixture(product, include_optional=False):
    version = '1.2.3'
    revision = 2 if product == 'rQuickShare' else None
    required, optional, _ = registry(product, version, revision)
    paths = required | optional if include_optional else required
    return {'schema': 2, 'product': product, 'version': version,
            'tag': ('native/v' if product == 'rQuickShare' else 'v') + version,
            'commit': 'a' * 40, 'revision': revision,
            'published_at': '2026-12-23T00:00:00Z' if product in ('ArcVault', 'Picturix') else None,
            'release_notes': {'en': 'Fix backup status.'} if product == 'ArcVault' else None,
            'files': [dict(zip(('platform', 'arch', 'flavor', 'format'), key)) |
                      {'url': BASE + product + '/' + path, 'sha256': 'b' * 64, 'size': 101}
                      for key, path in paths.items()]}


class PublicReleaseManifestTests(unittest.TestCase):
    def test_exact_published_paths(self):
        expected = {
            'RepoTicker': {'linux/repoticker_1.2.3_amd64.deb', 'linux/RepoTicker-1.2.3-linux-x64.AppImage', 'windows/RepoTicker-Setup-1.2.3-win-x64.exe', 'linux/RepoTicker-1.2.3-linux-x64.tar.gz', 'linux/repoticker-1.2.3-1.x86_64.rpm'},
            'CFVigil': {'linux/cfvigil_1.2.3_amd64.deb', 'linux/CFVigil-1.2.3-linux-x64.AppImage', 'windows/CFVigil-Setup-1.2.3-win-x64.exe', 'linux/CFVigil-1.2.3-linux-x64.tar.gz', 'linux/cf-vigil-1.2.3-1.x86_64.rpm', 'linux/cfvigil_1.2.3_amd64.snap', 'linux/cfvigil_1.2.3_amd64.assert'},
            'ArcVault': {'linux/ArcVault-1.2.3-linux-amd64.deb', 'windows/ArcVault-Setup-1.2.3-win-x64.exe'},
            'Picturix': {'linux/Picturix-1.2.3-linux-x64.AppImage', 'linux/Picturix-CLI-1.2.3-linux-x64.tar.gz', 'windows/Picturix-Setup-1.2.3-win-x64.exe', 'macos/Picturix-1.2.3-macos-x64.dmg', 'macos/Picturix-1.2.3-macos-arm64.dmg'},
            'rQuickShare': {'linux/rquickshare-native_1.2.3-2_amd64.deb', 'linux/rquickshare-native_1.2.3-2_arm64.deb'},
        }
        for product in PRODUCTS:
            with self.subTest(product=product):
                value = fixture(product, True)
                self.assertEqual({f['url'].removeprefix(BASE+product+'/') for f in value['files']}, expected[product])
                self.assertEqual(parse(raw(value), product), value)
                for item in value['files']:
                    if item['platform'] == 'windows':
                        expected_format = 'inno' if product in ('ArcVault', 'Picturix') else 'nsis'
                        self.assertEqual(item['format'], expected_format)
                        invalid = deepcopy(value)
                        target = next(f for f in invalid['files'] if f['platform'] == 'windows')
                        target['format'] = 'nsis' if expected_format == 'inno' else 'inno'
                        with self.assertRaises(ValueError):
                            parse(raw(invalid), product)
                self.assertEqual(parse(raw(fixture(product)), product, enabled_optional=[]), fixture(product))
                _, optional, _ = registry(product, value['version'], value['revision'])
                if optional:
                    with self.assertRaises(ValueError):
                        parse(raw(value), product, enabled_optional=[])
                    self.assertEqual(parse(raw(value), product, enabled_optional=optional), value)

    def test_reject_invalid_root_and_descriptors(self):
        for product in PRODUCTS:
            value = fixture(product)
            roots = [{'schema': True}, {'schema': 3}, {'product': 'other'}, {'version': '01.2.3'}, {'version': '2147483648.2.3'}, {'tag': 'v9.9.9'}, {'commit': 'A'*40}, {'commit': 'a'*40+'\n'}, {'files': []}, {'extra': True}]
            for patch in roots:
                with self.subTest(product=product, patch=patch), self.assertRaises(ValueError):
                    parse(raw(value | patch), product)
            for patch in [{'url': value['files'][0]['url']+'?x=1'}, {'url': 'https://example.com/a'}, {'url': value['files'][0]['url'].replace('1.2.3', '1.2.4')}, {'arch': 'unknown'}, {'platform': []}, {'flavor': 'store'}, {'format': 'zip'}, {'sha256': 'b'*63}, {'sha256': 'B'*64}, {'size': True}, {'size': 0}, {'size': 5_000_000_001}, {'extra': 1}]:
                candidate = deepcopy(value)
                candidate['files'][0].update(patch)
                with self.subTest(product=product, patch=patch), self.assertRaises(ValueError):
                    parse(raw(candidate), product)
            for files in [value['files'][1:], value['files'] + [value['files'][0]]]:
                with self.subTest(product=product, files=files), self.assertRaises(ValueError):
                    parse(raw(value | {'files': files}), product)

    def test_product_size_bounds_and_optional_subset(self):
        for product in PRODUCTS:
            value = fixture(product)
            required, optional, limit = registry(product, value['version'], value['revision'])
            value['files'][0]['size'] = limit
            with self.subTest(product=product):
                self.assertEqual(parse(raw(value), product), value)
                value['files'][0]['size'] = limit + 1
                with self.assertRaises(ValueError):
                    parse(raw(value), product)
            if product in ('RepoTicker', 'CFVigil', 'rQuickShare'):
                for key in optional:
                    selected = set(SNAP_PAIR) if key in SNAP_PAIR else {key}
                    candidate = fixture(product, True)
                    candidate['files'] = [f for f in candidate['files'] if tuple(f[k] for k in ('platform', 'arch', 'flavor', 'format')) in required.keys() | selected]
                    self.assertEqual(parse(raw(candidate), product, enabled_optional=selected), candidate)

    def test_snap_pair_is_optional_coupled_bounded_and_only_for_cfvigil(self):
        value = fixture('CFVigil', True)
        pair = [item for item in value['files'] if item['format'] in {'snap','snap-assert'}]
        prior = value | {'files': [item for item in value['files'] if item not in pair]}
        self.assertEqual(append_snap_pair(raw(prior), pair), value)
        self.assertEqual(append_snap_pair(raw(value), pair), value)
        for item in pair:
            with self.assertRaises(ValueError):
                parse(raw(prior | {'files': prior['files'] + [item]}), 'CFVigil')
        for bad in ([pair[0]], pair[::-1], [pair[0],pair[0]],
                    [pair[0], pair[1] | {'size': 1024**2+1}],
                    [pair[0] | {'url': pair[0]['url'].replace('1.2.3','1.2.4')}, pair[1]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError): append_snap_pair(raw(prior), bad)
        with self.assertRaises(ValueError): append_snap_pair(raw(value), [pair[0] | {'sha256':'c'*64},pair[1]])
        for product in set(PRODUCTS)-{'CFVigil'}:
            other=fixture(product)
            with self.assertRaises(ValueError):parse(raw(other | {'files':other['files']+pair}),product)

    def test_invalid_wire_and_metadata(self):
        invalid = [b'', b'\xff', b'{}', b' '*8193, b'{"schema":2,"schema":2}', b'['*2000+b']'*2000]
        for data in invalid:
            with self.subTest(data=data[:30]), self.assertRaises(ValueError):
                parse(data, 'Picturix')
        for product, patch in [('Picturix', {'published_at': '2026-02-31T00:00:00Z'}), ('ArcVault', {'release_notes': {'en': ''}}), ('rQuickShare', {'revision': True}), ('RepoTicker', {'revision': 1})]:
            with self.subTest(product=product), self.assertRaises(ValueError):
                parse(raw(fixture(product) | patch), product)
        picturix = fixture('Picturix', True)
        picturix['files'].pop()
        with self.assertRaises(ValueError):
            parse(raw(picturix), 'Picturix')


if __name__ == '__main__':
    unittest.main()
