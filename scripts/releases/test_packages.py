"""Release policy and end-to-end packaging fixtures; fixture ELF files are never executed."""
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from layout import SUITE, TARGETS, archive_name, archive_root, assets, groups
from packages import (assemble, binary_tools, digest, verify_candidate, verify_container_descriptor,
                      verify_inventory)
from versions import ROOT, plugin_version
from android_apk import PACKAGE_ID, apk_name
import apple_sdk_fixture
import native_binary_fixture


def jar(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as output:
        for name in entries:
            output.writestr(name, b'fixture')
    return buffer.getvalue()


def apk_manifest(version='0.6.0', code=1, package=PACKAGE_ID, debug=False):
    """Minimal binary XML fixture; no code in fixture APKs is executed."""
    android = 'http://schemas.android.com/apk/res/android'
    nodes = [('manifest', {('', 'package'): package, (android, 'versionName'): version, (android, 'versionCode'): code}),
             ('uses-sdk', {(android, 'minSdkVersion'): 24, (android, 'targetSdkVersion'): 35}),
             ('application', {(android, 'debuggable'): debug})]
    strings = []
    for tag, attrs in nodes:
        for value in [tag, *[s for (ns, key), v in attrs.items() for s in [ns, key, v] if isinstance(s, str)]]:
            if value not in strings:
                strings.append(value)
    encoded, offsets = b'', []
    for value in strings:
        data = value.encode()
        offsets.append(len(encoded))
        encoded += bytes([len(value), len(data)]) + data + b'\0'
    encoded += b'\0' * (-len(encoded) % 4)
    start = 28 + 4 * len(strings)
    pool = struct.pack('<HHIIIIII', 1, 28, start + len(encoded), len(strings), 0, 0x100, start, 0)
    pool += struct.pack('<' + 'I' * len(offsets), *offsets) + encoded
    elements = b''
    for tag, attrs in nodes:
        attributes = b''
        for (ns, key), value in attrs.items():
            kind = 0x12 if type(value) is bool else 0x10 if type(value) is int else 3
            raw = strings.index(value) if kind == 3 else 0xffffffff
            attributes += struct.pack('<IIIHBBI', strings.index(ns) if ns else 0xffffffff,
                                      strings.index(key), raw, 8, 0, kind, raw if kind == 3 else int(value))
        elements += struct.pack('<HHIII', 0x102, 16, 36 + len(attributes), 1, 0xffffffff)
        elements += struct.pack('<IIHHHHHH', 0xffffffff, strings.index(tag), 20, 20, len(attrs), 0, 0, 0) + attributes
    return struct.pack('<HHI', 3, 8, 8 + len(pool) + len(elements)) + pool + elements


def fake_signed_client(directory, release):
    """Insert structurally valid test signatures; tests mock only crypto verification."""
    from packages import write_inventory
    info = json.loads((directory / 'RELEASE-MANIFEST.json').read_text())
    path = directory / apk_name(release)
    unsigned, manifest = digest(path), digest(directory / 'RELEASE-MANIFEST.json')
    data = path.read_bytes()
    end = data.rfind(b'PK\x05\x06')
    central = struct.unpack_from('<I', data, end + 16)[0]
    entries = b''.join(struct.pack('<QI', 11, i) + b'fixture' for i in [0x7109871a, 0xf05368c0])
    size = len(entries) + 24
    block = struct.pack('<Q', size) + entries + struct.pack('<Q', size) + b'APK Sig Block 42'
    changed = bytearray(data[:central] + block + data[central:])
    struct.pack_into('<I', changed, end + len(block) + 16, central + len(block))
    path.write_bytes(changed)
    for p in directory.iterdir():
        if p.name not in assets('client', release):
            p.unlink()
    write_inventory(directory, 'client', release, info['commit'], info['sources'],
                    {'certificate_sha256': 'e' * 64, 'unsigned_apk_sha256': unsigned,
                     'candidate_manifest_sha256': manifest, 'key_algorithm': 'RSA'})


def elf(target):
    short = target == 'armv7-linux-androideabi'
    android = 'android' in target
    machine = 40 if short else 62 if target.startswith('x86_64') else 183
    ident = b'\x7fELF' + bytes([1 if short else 2, 1, 1]) + bytes(9)
    interpreter = b'/system/bin/linker\0' if short else b'/system/bin/linker64\0'
    if short:
        header = struct.pack('<16sHHIIIIIHHHHHH', ident, 2, machine, 1, 0, 52, 0, 0, 52, 32, 1, 0, 0, 0)
        program = struct.pack('<IIIIIIII', 3, 84, 0, 0, len(interpreter), len(interpreter), 4, 1)
    else:
        header = struct.pack('<16sHHIQQQIHHHHHH', ident, 2, machine, 1, 0, 64 if android else 0, 0, 0, 64, 56, int(android), 0, 0, 0)
        program = struct.pack('<IIQQQQQQ', 3, 4, 120, 0, 0, len(interpreter), len(interpreter), 1)
    return header + (program + interpreter if android else b'')


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kausway-package-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inputs = self.root / 'inputs'
        self.inputs.mkdir()
        self.release = {'schema_version': 1, 'suite': {'version': '0.5.0'}, 'client': {'version': '0.6.0', 'android_version_code': 1},
                        'container': {'version': '0.2.0', 'suite_version': '0.5.0'}}
        self.sha = 'a' * 40
        self.ci = {'commit': self.sha, 'repository': os.environ.get('GITHUB_REPOSITORY'),
                   'ref': 'refs/heads/topic', 'event': 'push', 'run_id': '11', 'run_attempt': '1'}
        self.verifier, self.package = binary_tools()

    def generic(self, directory, kind):
        info = {'format_version': 1, 'kind': kind, 'development': True, 'ci': self.ci,
                'source_dirty': False, 'release_versions': self.release,
                'files': {p.relative_to(directory).as_posix(): digest(p) for p in directory.rglob('*') if p.is_file()}}
        (directory / f'BUILD-INFO.{kind}.json').write_text(json.dumps(info))

    def fixtures(self):
        for target in TARGETS:
            for track, component, binaries in groups(target):
                version = self.release[track]['version']
                build = f'{version}-dev.g{self.sha[:12]}'
                name = archive_name(component, build, target)
                tree = self.root / 'trees' / archive_root(name)
                (tree / 'licenses').mkdir(parents=True)
                (tree / 'licenses/THIRD-PARTY.json').write_text('[{"name":"fixture"}]')
                for license in ['LICENSE-MIT', 'LICENSE-APACHE']:
                    (tree / 'licenses' / license).write_text('fixture notice')
                (tree / 'README.md').write_text('fixture')
                (tree / 'config.example.toml').write_text('schema_version=1\n[manager]\nhost_enabled=false\n')
                for binary in binaries:
                    (tree / binary).write_bytes(native_binary_fixture.macho(target) if 'apple' in target else
                                               native_binary_fixture.pe() if 'windows' in target else elf(target))
                    (tree / binary).chmod(0o755)
                info = {'format_version': 1, 'development': True, 'base_version': version, 'build_id': build,
                        'release_track': track, 'versions': {track: version}, 'ci': self.ci, 'commit': self.sha,
                        'source_dirty': False, 'target': target, 'component': component,
                        'platform': self.package['TARGETS'][target][0],
                        'minimum_android_api': 24 if 'android' in target else None, 'binaries': binaries,
                        'binary_versions': {name: version for name in binaries},
                        'files': {p.relative_to(tree).as_posix(): digest(p) for p in tree.rglob('*') if p.is_file()}}
                (tree / 'BUILD-INFO.json').write_text(json.dumps(info))
                path = self.inputs / name
                self.package['archive'](tree, path, 123456)
                (self.inputs / (name + '.sha256')).write_text(f'{digest(path)}  {name}\n')
        plugin = self.inputs / 'plugin'
        plugin.mkdir()
        numeric = plugin_version(self.release)
        with zipfile.ZipFile(plugin / f'JellyfinKausway_{numeric}.zip', 'w') as output:
            for name in ['Jellyfin.Plugin.Kausway.dll', 'LICENSE-MIT', 'LICENSE-APACHE']:
                output.writestr(name, b'fixture')
            meta = json.loads((ROOT / 'integrations/jellyfin/meta.json').read_text())
            output.writestr('meta.json', json.dumps(dict(meta, version=numeric)))
        self.generic(plugin, 'jellyfin-plugin')
        sdk = self.inputs / 'sdk'
        sdk.mkdir()
        base = f'kausway-client-android-{self.release["client"]["version"]}'
        with zipfile.ZipFile(sdk / (base + '.aar'), 'w') as output:
            for abi in ['arm64-v8a', 'armeabi-v7a', 'x86_64']:
                output.writestr(f'jni/{abi}/libkausway_client.so', b'fixture')
            output.writestr('AndroidManifest.xml', b'fixture')
            output.writestr('classes.jar', jar([f'io/github/xaque8787/kausway/{name}.class' for name in
                                              ['KauswayClient', 'NativeBridge', 'ConnectionStatus', 'KauswayConfig', 'ProxyOptions']]))
            output.writestr('libs/rustls-platform-verifier.jar', jar(['org/rustls/platformverifier/CertificateVerifier.class']))
        (sdk / (base + '.pom')).write_text(f'<project><groupId>io.github.xaque8787</groupId>'
                                         f'<artifactId>kausway-client-android</artifactId><packaging>aar</packaging>'
                                         f'<version>{self.release["client"]["version"]}</version></project>')
        (sdk / (base + '-sources.jar')).write_bytes(jar(['Client.kt']))
        notices = self.root / 'notices'
        notices.mkdir()
        for suffix in ['LICENSE-MIT', 'LICENSE-APACHE', *[f'{target}/THIRD-PARTY.json' for target in
                       ['aarch64-linux-android', 'armv7-linux-androideabi', 'x86_64-linux-android']]]:
            p = notices / suffix
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('fixture')
        with tarfile.open(sdk / (base + '-notices.tar.gz'), 'w:gz') as output:
            output.add(notices, arcname='notices')
        (sdk / (base + '-README.md')).write_text('fixture SDK guide')
        with zipfile.ZipFile(sdk / apk_name(self.release), 'w') as output:
            output.writestr('AndroidManifest.xml', apk_manifest(self.release['client']['version'], self.release['client']['android_version_code']))
            output.writestr('classes.dex', b'fixture')
            for abi in ['arm64-v8a', 'armeabi-v7a', 'x86_64']:
                output.writestr(f'lib/{abi}/libkausway_client.so', b'fixture')
            for name in ['LICENSE-MIT', 'LICENSE-APACHE', 'NOTICE', 'THIRD-PARTY-NOTICES.tgz']:
                output.writestr('assets/kausway/' + name, b'fixture')
        (sdk / f'kausway-companion-{self.release["client"]["version"]}-README.md').write_text('fixture companion guide')
        self.generic(sdk, 'android-sdk')
        apple_sdk_fixture.create(self.inputs / 'apple-sdk', self.release, self.ci)

    def test_expected_assets_are_independent_and_prerelease_plugin_is_excluded(self):
        self.assertEqual(len(assets('suite', self.release)), 14)
        self.assertEqual(len(assets('client', self.release)), 12)
        self.assertTrue(all('test-client' not in name for name in assets('suite', self.release)))
        self.release['suite']['version'] = '0.5.0-rc.1'
        self.assertEqual(len(assets('suite', self.release)), 13)
        self.assertFalse(any('Jellyfin' in name for name in assets('suite', self.release)))

    def test_legacy_suite_is_only_accepted_for_explicit_selected_release_verification(self):
        self.fixtures()
        output = self.root / 'suite'
        assemble(self.inputs, output, 'suite', self.release, self.sha, '11', 1)
        manifest = output / 'RELEASE-MANIFEST.json'
        info = json.loads(manifest.read_text())
        plugin = next(output.glob('Jellyfin*.zip'))
        with zipfile.ZipFile(plugin) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        with zipfile.ZipFile(plugin, 'w') as archive:
            for name, data in files.items():
                archive.writestr(f'{plugin.stem}/{name}', data)
        checksum = digest(plugin)
        info['assets'][plugin.name] = {'size': plugin.stat().st_size, 'sha256': checksum}
        (output / (plugin.name + '.sha256')).write_text(f'{checksum}  {plugin.name}\n')
        info['layout_version'] = 2
        manifest.write_text(json.dumps(info))
        (output / 'SHA256SUMS').write_text(''.join(f'{digest(path)}  {path.name}\n' for path in sorted(output.iterdir())
                                                 if path.name != 'SHA256SUMS'))
        with self.assertRaisesRegex(ValueError, 'Current release layout required'):
            verify_candidate(output, 'suite', self.release)
        verify_candidate(output, 'suite', self.release, allow_legacy=True)
        legacy = set(assets('suite', self.release, 1))
        for name in set(info['assets']) - legacy:
            (output / name).unlink()
            (output / (name + '.sha256')).unlink()
            del info['assets'][name]
        del info['layout_version']
        manifest.write_text(json.dumps(info))
        (output / 'SHA256SUMS').write_text(''.join(f'{digest(path)}  {path.name}\n' for path in sorted(output.iterdir())
                                                 if path.name != 'SHA256SUMS'))
        with self.assertRaisesRegex(ValueError, 'Current release layout required'):
            verify_candidate(output, 'suite', self.release)
        verified = verify_candidate(output, 'suite', self.release, allow_legacy=True)
        self.assertEqual(set(verified['assets']), legacy)
        spec = importlib.util.spec_from_file_location('stage_legacy_release', ROOT / 'scripts/packaging/stage-container-release.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        context = self.root / 'legacy-image'
        with patch.object(helper, 'load_release', return_value=self.release):
            helper.stage(output, context, TARGETS[0], 'b' * 40)
        self.assertEqual({path.name for path in (context / 'bin').iterdir()}, set(SUITE))

    def test_client_inventory_does_not_require_rereleasing_unchanged_assets(self):
        self.fixtures()
        output = self.root / 'client'
        assemble(self.inputs, output, 'client', self.release, self.sha, '11', 1)
        manifest = output / 'RELEASE-MANIFEST.json'
        info = json.loads(manifest.read_text())
        del info['layout_version']
        manifest.write_text(json.dumps(info))
        (output / 'SHA256SUMS').write_text(''.join(f'{digest(path)}  {path.name}\n' for path in sorted(output.iterdir())
                                                 if path.name != 'SHA256SUMS'))
        verify_candidate(output, 'client', self.release)

    def test_every_new_desktop_host_is_required_for_a_suite_candidate(self):
        self.fixtures()
        from layout import DESKTOP_TARGETS
        for target in DESKTOP_TARGETS:
            name = archive_name('host', f'{self.release["suite"]["version"]}-dev.g{self.sha[:12]}', target)
            asset = self.inputs / name
            hidden = asset.with_name(asset.name + '.hidden')
            asset.rename(hidden)
            try:
                with self.assertRaises(ValueError):
                    assemble(self.inputs, self.root / 'missing', 'suite', self.release, self.sha, '11', 1)
            finally:
                hidden.rename(asset)

    def test_complete_suite_and_client_candidates(self):
        self.fixtures()
        for track in ['suite', 'client']:
            output = self.root / track
            assemble(self.inputs, output, track, self.release, self.sha, '11', 1)
            info = verify_candidate(output, track, self.release, self.sha)
            self.assertEqual(set(info['assets']), set(assets(track, self.release)))
            self.assertFalse(info['source_dirty'])

    def test_prerelease_does_not_require_or_distribute_plugin(self):
        self.release['suite']['version'] = '0.5.0-rc.1'
        self.fixtures()
        shutil.rmtree(self.inputs / 'plugin')
        output = self.root / 'suite'
        assemble(self.inputs, output, 'suite', self.release, self.sha, '11', 1)
        self.assertFalse(list(output.glob('Jellyfin*.zip')))
        self.assertTrue(verify_candidate(output, 'suite', self.release)['prerelease'])

    def test_missing_architecture_stable_plugin_and_sdk_companions_fail(self):
        self.fixtures()
        victim = self.inputs / archive_name('host', f'0.5.0-dev.g{self.sha[:12]}', TARGETS[1])
        backup = victim.read_bytes()
        victim.unlink()
        with self.assertRaises(ValueError):
            assemble(self.inputs, self.root / 'missing-target', 'suite', self.release, self.sha, '11', 1)
        victim.write_bytes(backup)
        plugin = self.inputs / 'plugin/BUILD-INFO.jellyfin-plugin.json'
        plugin.unlink()
        with self.assertRaises(ValueError):
            assemble(self.inputs, self.root / 'missing-plugin', 'suite', self.release, self.sha, '11', 1)
        next((self.inputs / 'sdk').glob('*-sources.jar')).unlink()
        with self.assertRaises(ValueError):
            assemble(self.inputs, self.root / 'missing-sdk', 'client', self.release, self.sha, '11', 1)

    def test_wrong_commit_run_and_corruption_fail(self):
        self.fixtures()
        for sha, run in [('b' * 40, '11'), (self.sha, '12')]:
            with self.assertRaises(ValueError):
                assemble(self.inputs, self.root / 'bad-source', 'suite', self.release, sha, run, 1)
        victim = self.inputs / archive_name('suite', f'0.5.0-dev.g{self.sha[:12]}', TARGETS[0])
        victim.write_bytes(victim.read_bytes() + b'changed')
        with self.assertRaises(ValueError):
            assemble(self.inputs, self.root / 'bad-hash', 'suite', self.release, self.sha, '11', 1)

    def test_sdk_pom_identity_is_checked_beyond_hashes(self):
        self.fixtures()
        sdk = self.inputs / 'sdk'
        pom = next(sdk.glob('*.pom'))
        pom.write_text(pom.read_text().replace('kausway-client-android', 'different-sdk'))
        (sdk / 'BUILD-INFO.android-sdk.json').unlink()
        self.generic(sdk, 'android-sdk')
        with self.assertRaises(ValueError):
            assemble(self.inputs, self.root / 'wrong-sdk', 'client', self.release, self.sha, '11', 1)

    def test_unsigned_candidates_cannot_be_published_and_signed_payloads_cannot_be_ci_candidates(self):
        self.fixtures()
        output = self.root / 'client'
        assemble(self.inputs, output, 'client', self.release, self.sha, '11', 1)
        with self.assertRaisesRegex(ValueError, 'requires a signed'):
            verify_candidate(output, 'client', self.release, require_signed=True)
        fake_signed_client(output, self.release)
        with self.assertRaisesRegex(ValueError, 'must not contain a signed'):
            verify_candidate(output, 'client', self.release, require_signed=False)

    def test_release_inventory_rejects_extras_missing_files_and_modified_payloads(self):
        self.fixtures()
        output = self.root / 'suite'
        assemble(self.inputs, output, 'suite', self.release, self.sha, '11', 1)
        extra = output / 'unexpected.txt'
        extra.write_text('extra')
        with self.assertRaises(ValueError):
            verify_inventory(output, 'suite', self.release)
        extra.unlink()
        asset = output / assets('suite', self.release)[0]
        asset.write_bytes(asset.read_bytes() + b'changed')
        with self.assertRaises(ValueError):
            verify_inventory(output, 'suite', self.release)

    def test_selected_suite_preserves_binary_hashes_and_separate_source_commit(self):
        self.fixtures()
        output = self.root / 'suite'
        assemble(self.inputs, output, 'suite', self.release, self.sha, '11', 1)
        spec = importlib.util.spec_from_file_location('stage_release', ROOT / 'scripts/packaging/stage-container-release.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        context = self.root / 'image'
        with patch.object(helper, 'load_release', return_value=self.release):
            helper.stage(output, context, TARGETS[0], 'b' * 40)
        metadata = json.loads((context / 'share/kausway/BUILD-INFO.json').read_text())
        self.assertEqual(metadata['suite_source_commit'], self.sha)
        self.assertEqual(metadata['revision'], 'b' * 40)
        self.assertEqual({p.name for p in (context / 'bin').iterdir()}, set(SUITE))
        for name in SUITE:
            self.assertEqual(digest(context / 'bin' / name), metadata['binaries'][name])
        changed = copy.deepcopy(self.release)
        changed['container']['suite_version'] = '0.4.9'
        with patch.object(helper, 'load_release', return_value=changed), self.assertRaises(ValueError):
            helper.stage(output, self.root / 'wrong-image', TARGETS[0], 'b' * 40)

    def test_container_descriptor_tags_and_platforms(self):
        value = 'sha256:' + 'c' * 64
        info = {'format_version': 1, 'image': 'ghcr.io/owner/project', 'suite_manifest_sha256': 'd' * 64,
                'version': '0.2.0', 'suite_version': '0.5.0', 'commit': self.sha, 'suite_commit': 'b' * 40,
                'index_digest': value, 'platforms': {'linux/amd64': value, 'linux/arm64': value},
                'tags': {'0.2.0': value, f'sha-{self.sha}': value, 'latest': value}}
        verify_container_descriptor(info, self.release, self.sha)
        wrong = copy.deepcopy(info)
        wrong['tags']['latest'] = 'sha256:' + 'd' * 64
        with self.assertRaises(ValueError):
            verify_container_descriptor(wrong, self.release, self.sha)
        release = copy.deepcopy(self.release)
        release['container']['version'] = '0.2.0-rc.1'
        info['version'] = '0.2.0-rc.1'
        info['tags'] = {'0.2.0-rc.1': value, f'sha-{self.sha}': value}
        verify_container_descriptor(info, release, self.sha)
        info['tags']['latest'] = value
        with self.assertRaises(ValueError):
            verify_container_descriptor(info, release, self.sha)

    def test_source_jar_normalization_deduplicates_only_identical_content(self):
        spec = importlib.util.spec_from_file_location('sdk_sources', ROOT / 'scripts/packaging/package-sdk-sources.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        source, output = self.root / 'sources.jar', self.root / 'normalized.jar'
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with zipfile.ZipFile(source, 'w') as jar_file:
                jar_file.writestr('Client.kt', b'API')
                jar_file.writestr('Client.kt', b'API')
        helper.normalize(source, output)
        original = output.read_bytes()
        helper.normalize(source, output)
        self.assertEqual(original, output.read_bytes())
        with zipfile.ZipFile(output) as jar_file:
            self.assertEqual(len(jar_file.namelist()), len(set(jar_file.namelist())))
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with zipfile.ZipFile(source, 'a') as jar_file:
                jar_file.writestr('Client.kt', b'Different API')
        with self.assertRaises(ValueError):
            helper.normalize(source, output)

    def test_source_jar_rejects_agp_shared_local_header_records(self):
        spec = importlib.util.spec_from_file_location('sdk_sources_overlap', ROOT / 'scripts/packaging/package-sdk-sources.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        source, output = self.root / 'overlap.jar', self.root / 'must-not-exist.jar'
        source.write_bytes(jar(['Client.kt']))
        # Reproduce AGP's two central-directory records referencing one local file.
        # Private ZIP writer fields are used only to construct this malformed fixture.
        with zipfile.ZipFile(source, 'a') as archive:
            archive.filelist.append(copy.copy(archive.infolist()[0]))
            archive._didModify = True
        with self.assertRaises(zipfile.BadZipFile):
            helper.normalize(source, output)
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
