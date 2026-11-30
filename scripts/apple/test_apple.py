"""Fail-closed Apple packaging and acceptance evidence, runnable without Xcode."""
import importlib.util
from pathlib import Path
import plistlib
import tempfile
import unittest


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


sdk = module('apple_sdk_builder', 'build-sdk.py')
acceptance = module('apple_sdk_acceptance', 'test-sdk.py')


class AppleSDKTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
