"""Fail-closed Apple packaging and acceptance evidence, runnable without Xcode."""
import importlib.util
import hashlib
import json
from pathlib import Path
import plistlib
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


sdk = module('apple_sdk_builder', 'build-sdk.py')
acceptance = module('apple_sdk_acceptance', 'test-sdk.py')
ios = module('apple_sdk_simulator', 'test-ios.py')


class AppleSDKTests(unittest.TestCase):
    def test_apple_archive_notice_supplements_preserve_upstream_and_fail_closed(self):
        supplements = {
            'block2': '0.6.2', 'dispatch2': '0.3.1', 'objc2': '0.6.5',
            'objc2-encode': '4.1.0',
            'objc2-core-foundation': '0.3.2', 'objc2-security': '0.3.2',
            'objc2-system-configuration': '0.3.2',
        }
        notices = runpy.run_path(str(sdk.ROOT / 'scripts/packaging/package-development.py'))['notices']
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packages = []
            for name, version in supplements.items():
                source = root / name
                source.mkdir()
                # Published archives have no license file; do not rely on the
                # developer's registry cache or notices from another dependency.
                packages.append({'id': name, 'name': name, 'version': version,
                                 'source': 'registry', 'manifest_path': str(source / 'Cargo.toml'),
                                 'license': 'MIT' if name in ['block2', 'objc2', 'objc2-encode']
                                            else 'Zlib OR Apache-2.0 OR MIT'})
            metadata = {'packages': packages, 'resolve': {'nodes': [{'id': name, 'deps': []} for name in supplements]}}
            output = root / 'notices'
            notices(metadata, 'apple', output, roots=list(supplements))
            inventory = json.loads((output / 'THIRD-PARTY.json').read_text())
            self.assertEqual(len(inventory), len(supplements))
            for record in inventory:
                folder = output / 'third-party' / f"{record['name']}-{record['version']}"
                upstream = sdk.ROOT / 'scripts/packaging/notices' / folder.name
                self.assertEqual((folder / 'LICENSE.md').read_bytes(), (upstream / 'LICENSE.md').read_bytes())
                self.assertIn(hashlib.sha256((folder / 'LICENSE.md').read_bytes()).hexdigest(),
                              (folder / 'SOURCE.md').read_text())
                self.assertEqual(record['fallback'], None)
                self.assertIn('LICENSE.md', record['notice_files'])
            # A new MIT-only dependency still needs its actual upstream notice;
            # Kausway's own copyright/license must not be substituted for it.
            packages[0] = {**packages[0], 'id': 'unreviewed', 'name': 'unreviewed'}
            metadata['resolve']['nodes'][0]['id'] = 'unreviewed'
            with self.assertRaisesRegex(ValueError, 'No bundled notice.*unreviewed'):
                notices(metadata, 'apple', root / 'unreviewed', roots=['unreviewed'])

    def test_framework_keeps_ios_device_and_simulator_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            libraries = []
            for index, ((platform, variant), archs) in enumerate(sdk.EXPECTED_SLICES.items()):
                folder = root / str(index)
                (folder / 'Headers').mkdir(parents=True)
                (folder / 'Headers/module.modulemap').write_text('module KauswayClientFFI {}')
                (folder / 'libkausway_client_ffi.a').write_bytes(b'fixture')
                item = {'LibraryIdentifier': str(index), 'LibraryPath': 'libkausway_client_ffi.a',
                        'HeadersPath': 'Headers', 'SupportedPlatform': platform, 'SupportedArchitectures': sorted(archs)}
                if variant:
                    item['SupportedPlatformVariant'] = variant
                libraries.append(item)

            def write():
                with (root / 'Info.plist').open('wb') as output:
                    plistlib.dump({'AvailableLibraries': libraries}, output)

            write()
            sdk.verify_framework(root)
            libraries[1]['SupportedPlatformVariant'] = 'maccatalyst'
            write()
            with self.assertRaises(ValueError):
                sdk.verify_framework(root)
            libraries[1]['SupportedPlatformVariant'] = 'simulator'
            libraries[1]['SupportedArchitectures'] = ['arm64']
            write()
            with self.assertRaises(ValueError):
                sdk.verify_framework(root)
            libraries[1]['SupportedArchitectures'] = ['arm64', 'x86_64']
            libraries[0]['LibraryPath'] = '../outside.a'
            write()
            with self.assertRaises(ValueError):
                sdk.verify_framework(root)

    def test_junit_rejects_missing_skipped_or_failed_acceptance(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / 'result.xml'
            cases = ''.join(f'<testcase name="case{i}"/>' for i in range(6))
            report.write_text(f'<testsuite>{cases}</testsuite>')
            acceptance.verify_junit(report)
            for detail in ['<skipped/>', '<failure/>', '<error/>']:
                report.write_text(f'<testsuite>{cases}<testcase>{detail}</testcase></testsuite>')
                with self.assertRaises(ValueError):
                    acceptance.verify_junit(report)
            report.write_text('<testsuite><testcase/></testsuite>')
            with self.assertRaises(ValueError):
                acceptance.verify_junit(report)
            report.write_text(f'<testsuite skipped="1">{cases}</testsuite>')
            with self.assertRaises(ValueError):
                acceptance.verify_junit(report)

    def test_simulator_plan_gets_the_fixture_environment_without_shell_secrets(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'sdk.xctestrun'
            plan = {'TestConfigurations': [{'TestTargets': [{'TestBundlePath': '__TESTROOT__/SDK.xctest',
                                                            'EnvironmentVariables': {'EXISTING': 'value'}}]}]}
            with path.open('wb') as output:
                plistlib.dump(plan, output)
            acceptance.set_test_environment(path, {'KAUSWAY_APPLE_FIXTURE_URL': 'http://127.0.0.1:1234'})
            with path.open('rb') as source:
                result = plistlib.load(source)['TestConfigurations'][0]['TestTargets'][0]['EnvironmentVariables']
            self.assertEqual(result['EXISTING'], 'value')
            self.assertEqual(result['KAUSWAY_APPLE_FIXTURE_URL'], 'http://127.0.0.1:1234')
            with path.open('wb') as output:
                plistlib.dump({'TestConfigurations': []}, output)
            with self.assertRaises(ValueError):
                acceptance.set_test_environment(path, {})

    def test_simulator_build_aligns_package_and_consumer_and_preserves_acceptance(self):
        for build_fails in (False, True):
            with self.subTest(build_fails=build_fails), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                work = root / 'tests'
                products = work / 'DerivedData/Build/Products'
                plan = products / 'SDK.xctestrun'
                runner = products / 'Debug-iphonesimulator/SDK-Runner.app/Info.plist'
                device = {'name': 'iPhone Fixture', 'isAvailable': True,
                          'deviceTypeIdentifier': 'fixture-type'}
                output = [json.dumps({'devices': {'fixture.iOS-18-5': [device]}}).encode(),
                          json.dumps({'devicetypes': []}).encode(), 'owned-simulator\n']
                commands = []

                def run(*command):
                    commands.append(command)
                    if command[:2] == ('xcodebuild', 'build-for-testing'):
                        # The override must reach SwiftPM dependencies as well as
                        # the consumer; a target-only setting leaves them mismatched.
                        self.assertIn('ONLY_ACTIVE_ARCH=YES', command)
                        self.assertIn('platform=iOS Simulator,id=owned-simulator', command)
                        self.assertFalse(any(arg.startswith('ARCHS=') for arg in command))
                        if build_fails:
                            raise subprocess.CalledProcessError(65, command)
                        runner.parent.mkdir(parents=True)
                        with runner.open('wb') as destination:
                            plistlib.dump({'CFBundleName': 'Fixture'}, destination)
                        plan.write_bytes(b'generated test plan')

                arguments = ['test-ios.py', '--artifact', str(root / 'artifact'), '--host', str(root / 'host'),
                             '--encoder', str(root / 'encoder'), '--work', str(work)]
                with patch.object(ios.sys, 'argv', arguments), \
                     patch.object(ios.subprocess, 'check_output', side_effect=output), \
                     patch.object(ios, 'run', side_effect=run), \
                     patch.object(ios.subprocess, 'run') as cleanup:
                    if build_fails:
                        with self.assertRaises(subprocess.CalledProcessError):
                            ios.main()
                    else:
                        ios.main()
                    cleanup.assert_has_calls([
                        call(['xcrun', 'simctl', 'shutdown', 'owned-simulator'], check=False),
                        call(['xcrun', 'simctl', 'delete', 'owned-simulator'], check=False),
                    ])
                acceptance_commands = [command for command in commands if '--xctestrun' in command]
                if build_fails:
                    self.assertEqual(acceptance_commands, [])
                else:
                    self.assertEqual(len(acceptance_commands), 1)
                    command = acceptance_commands[0]
                    self.assertEqual(command[1], str(ios.ROOT / 'scripts/apple/test-sdk.py'))
                    self.assertEqual(command[command.index('--xctestrun') + 1], str(plan))
                    self.assertIn('test-without-building', command)
                    with runner.open('rb') as source:
                        info = plistlib.load(source)
                    self.assertEqual(info['CFBundleName'], 'Fixture')
                    self.assertTrue(info['NSAppTransportSecurity']['NSAllowsLocalNetworking'])


if __name__ == '__main__':
    unittest.main()
