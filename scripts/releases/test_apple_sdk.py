"""Apple release integrity, target separation and provenance without an Apple account."""
import copy
import io
import json
from pathlib import Path
import plistlib
import shutil
import struct
import tarfile
import tempfile
import unittest

import apple_sdk
from apple_sdk_fixture import create, seal, static, universal
from packages import assemble, digest, verify_candidate, write_inventory
import test_packages


class AppleReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.release = {'client': {'version': '0.7.0', 'android_version_code': 2}}
        self.commit = 'a' * 40
        self.ci = {'commit': self.commit, 'run_id': '11', 'run_attempt': '1'}
        self.source = create(self.root / 'development', self.release, self.ci)

    def verify(self):
        return apple_sdk.verify_tree(self.source, self.release, self.commit, development=True)

    def test_promotion_preserves_tested_package_bytes_and_reseals_metadata(self):
        original = apple_sdk.file_hashes(self.source)
        output = self.root / 'candidate'
        apple_sdk.promote_tree(self.source, output, self.release, self.commit)
        changed = {apple_sdk.MANIFEST, 'BINDINGS.json', 'SHA256SUMS'}
        self.assertEqual(apple_sdk.file_hashes(self.source), original)
        self.assertEqual(apple_sdk.file_hashes(output, changed), {key: value for key, value in original.items() if key not in changed})
        info = apple_sdk.verify_tree(output, self.release, self.commit, development=False)
        self.assertEqual(info['source_manifest_sha256'], digest(self.source / apple_sdk.MANIFEST))

    def test_version_generator_and_commit_mismatches_fail_even_with_updated_checksums(self):
        bindings = self.source / 'BINDINGS.json'
        original = json.loads(bindings.read_text())
        for field, value in [('client_version', '9.9.9'), ('uniffi_version', '0.0.0'),
                             ('targets', list(apple_sdk.TARGETS)[:-1]), ('minimum_ios', '14.0')]:
            with self.subTest(field=field):
                bindings.write_text(json.dumps({**original, field: value}))
                seal(self.source)
                with self.assertRaisesRegex(ValueError, 'binding metadata'):
                    self.verify()
        bindings.write_text(json.dumps(original))
        seal(self.source)
        with self.assertRaisesRegex(ValueError, 'identity mismatch'):
            apple_sdk.verify_tree(self.source, self.release, 'b' * 40, development=True)

    def test_missing_guide_generated_bindings_notices_and_tampered_files_fail(self):
        for name in ['KauswayClient/README.md', 'KauswayClient/Generated/Swift/KauswayClientNative.swift',
                     'licenses/aarch64-apple-ios/THIRD-PARTY.json']:
            with self.subTest(name=name):
                path = self.source / name
                data = path.read_bytes()
                path.unlink()
                seal(self.source)
                with self.assertRaises(ValueError):
                    self.verify()
                path.write_bytes(data)
        seal(self.source)
        (self.source / 'KauswayClient/Package.swift').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'inventory/hash'):
            self.verify()

    def test_device_and_simulator_mach_o_cannot_be_interchanged(self):
        framework = self.source / 'KauswayClient/Artifacts/KauswayClientFFI.xcframework'
        device = next(framework.glob('ios-arm64/*.a'))
        device.write_bytes(static('arm64', 7))
        seal(self.source)
        with self.assertRaisesRegex(ValueError, 'native platform mismatch'):
            self.verify()
        device.write_bytes(static('x86_64', 2))
        seal(self.source)
        with self.assertRaisesRegex(ValueError, 'architecture/header'):
            self.verify()

    def test_framework_headers_platforms_and_paths_are_checked_beyond_file_hashes(self):
        framework = self.source / 'KauswayClient/Artifacts/KauswayClientFFI.xcframework'
        path = framework / 'Info.plist'
        original = plistlib.loads(path.read_bytes())
        for field, value in [('SupportedPlatform', 'tvos'), ('HeadersPath', '../../outside'),
                             ('LibraryPath', '/outside.a'), ('SupportedArchitectures', ['x86_64'])]:
            with self.subTest(field=field):
                info = copy.deepcopy(original)
                info['AvailableLibraries'][0][field] = value
                path.write_bytes(plistlib.dumps(info))
                seal(self.source)
                with self.assertRaises(ValueError):
                    self.verify()
        path.write_bytes(plistlib.dumps(original))
        next(framework.glob('ios-arm64/Headers/*.h')).write_text('different generated interface')
        seal(self.source)
        with self.assertRaisesRegex(ValueError, 'headers do not match'):
            self.verify()

    def test_universal_architecture_table_and_member_bounds_cannot_lie(self):
        path = self.root / 'library.a'
        for content in [b'invalid', static('arm64', 1), universal(7)]:
            path.write_bytes(content)
            with self.assertRaises(ValueError):
                apple_sdk.verify_static_library(path, {'arm64', 'x86_64'}, 1)
        content = bytearray(universal(1))
        struct.pack_into('>I', content, 16, len(content) + 100)
        path.write_bytes(content)
        with self.assertRaisesRegex(ValueError, 'bounds'):
            apple_sdk.verify_static_library(path, {'arm64', 'x86_64'}, 1)

    def test_archive_rejects_unsafe_duplicate_and_linked_members(self):
        path = self.root / 'bad.tar.gz'
        root = apple_sdk.archive_name('0.7.0').removesuffix('.tar.gz')
        for name, kind, duplicate in [(root + '/../escape', tarfile.REGTYPE, False),
                                      (root + '/link', tarfile.SYMTYPE, False),
                                      (root + '/entry', tarfile.REGTYPE, True),
                                      ('wrong/entry', tarfile.REGTYPE, False)]:
            with self.subTest(name=name), tarfile.open(path, 'w:gz') as archive:
                for _ in range(2 if duplicate else 1):
                    entry = tarfile.TarInfo(name)
                    entry.type = kind
                    entry.linkname = '/outside' if kind == tarfile.SYMTYPE else ''
                    archive.addfile(entry, io.BytesIO())
            with self.assertRaises(ValueError):
                apple_sdk.verify_archive(path, self.release, self.commit)

    def test_missing_wrong_run_future_attempt_and_ambiguous_apple_inputs_fail(self):
        fixture = test_packages.PackageTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.fixtures()
        source = fixture.inputs / 'apple-sdk'
        manifest = source / apple_sdk.MANIFEST
        original = json.loads(manifest.read_text())
        # Failed-job reruns may reuse successful SDK evidence from this run's earlier attempt.
        reused = fixture.root / 'reused-earlier-attempt'
        assemble(fixture.inputs, reused, 'client', fixture.release, fixture.sha, '11', 2)
        info = verify_candidate(reused, 'client', fixture.release, fixture.sha)
        self.assertEqual(next(source for source in info['sources'] if source.get('kind') == 'apple-sdk')['ci']['run_attempt'], '1')
        for ci in [{**original['ci'], 'run_id': '12'}, {**original['ci'], 'run_attempt': '2'},
                   {**original['ci'], 'commit': 'b' * 40}]:
            manifest.write_text(json.dumps({**original, 'ci': ci}))
            with self.assertRaises(ValueError):
                assemble(fixture.inputs, fixture.root / 'bad', 'client', fixture.release, fixture.sha, '11', 1)
        manifest.write_text(json.dumps(original))
        shutil.copytree(source, fixture.inputs / 'duplicate-apple-sdk')
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            assemble(fixture.inputs, fixture.root / 'bad', 'client', fixture.release, fixture.sha, '11', 1)
        shutil.rmtree(source)
        shutil.rmtree(fixture.inputs / 'duplicate-apple-sdk')
        with self.assertRaisesRegex(ValueError, 'Missing required input'):
            assemble(fixture.inputs, fixture.root / 'bad', 'client', fixture.release, fixture.sha, '11', 1)

    def test_candidate_rejects_apple_source_substitution_even_if_outer_inventory_is_resealed(self):
        fixture = test_packages.PackageTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.fixtures()
        output = fixture.root / 'client'
        assemble(fixture.inputs, output, 'client', fixture.release, fixture.sha, '11', 1)
        info = verify_candidate(output, 'client', fixture.release, fixture.sha)
        sources = copy.deepcopy(info['sources'])
        next(source for source in sources if source.get('kind') == 'apple-sdk')['ci'] = {**fixture.ci, 'run_id': '12'}
        for path in output.iterdir():
            if path.name not in info['assets']:
                path.unlink()
        write_inventory(output, 'client', fixture.release, fixture.sha, sources)
        with self.assertRaisesRegex(ValueError, 'Apple SDK release provenance'):
            verify_candidate(output, 'client', fixture.release, fixture.sha)


if __name__ == '__main__':
    unittest.main()
