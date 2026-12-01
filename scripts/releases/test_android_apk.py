"""APK payload and signing boundaries, including optional real-tool acceptance."""
import base64
import copy
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from android_apk import (ABIS, SECRETS, apk_name, manifest_elements, run_tool, sign_apk,
                         signing_configuration, verify_payload, verify_signature)
from test_packages import apk_manifest
from versions import ROOT, load_release


class ApkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'companion.apk'
        self.release = {'client': {'version': '0.6.0', 'android_version_code': 1}}
        self.sdk = {f'jni/{abi}/libkausway_client.so': b'native' for abi in ABIS}
        self.files = {'AndroidManifest.xml': apk_manifest(), 'classes.dex': b'fixture',
                      **{f'lib/{abi}/libkausway_client.so': b'native' for abi in ABIS},
                      **{f'assets/kausway/{name}': b'notice' for name in
                         ['LICENSE-MIT', 'LICENSE-APACHE', 'NOTICE', 'THIRD-PARTY-NOTICES.tgz']}}

    def write(self, changes=None):
        files = {**self.files, **(changes or {})}
        with zipfile.ZipFile(self.path, 'w') as output:
            for name, contents in files.items():
                if contents is not None:
                    output.writestr(name, contents)

    def test_unsigned_universal_release_identity(self):
        self.write()
        verify_payload(self.path, self.release, self.sdk)

    def test_rejects_debug_package_version_and_counter_mismatches(self):
        for options in [{'debug': True}, {'package': 'io.github.xaque8787.kausway.client.debug'},
                        {'version': '0.6.0-dev'}, {'code': 2}]:
            self.write({'AndroidManifest.xml': apk_manifest(**options)})
            with self.subTest(options=options), self.assertRaises(ValueError):
                verify_payload(self.path, self.release, self.sdk)

    def test_rejects_missing_abi_changed_sdk_bytes_notices_and_debug_signatures(self):
        for changes in [{'lib/x86_64/libkausway_client.so': None},
                        {'lib/arm64-v8a/libkausway_client.so': b'another native build'},
                        {'lib/unexpected/libkausway_client.so': b'native'},
                        {'assets/kausway/NOTICE': None}, {'classes.dex': None},
                        {'META-INF/ANDROIDDEBUGKEY.RSA': b'fixture'}]:
            self.write(changes)
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                verify_payload(self.path, self.release, self.sdk)

    def test_malformed_binary_xml_fails_closed(self):
        for data in [b'', b'<manifest/>', apk_manifest()[:-1], b'\x03\0\x08\0\xff\xff\xff\xff']:
            with self.assertRaises(ValueError):
                manifest_elements(data)

    def test_secrets_are_required_without_exposing_values(self):
        env = {key: 'secret-sentinel' for key in SECRETS}
        for key in SECRETS:
            with self.subTest(key=key), self.assertRaises(ValueError) as failure:
                signing_configuration({k: v for k, v in env.items() if k != key})
            self.assertNotIn('secret-sentinel', str(failure.exception))
        with self.assertRaises(ValueError):
            signing_configuration(env)

    def test_tool_failures_hide_stdout_stderr_and_passwords(self):
        response = subprocess.CompletedProcess([], 1, 'secret-sentinel', 'secret-sentinel')
        with patch('android_apk.subprocess.run', return_value=response), self.assertRaises(ValueError) as failure:
            run_tool(['apksigner', 'sign'])
        self.assertNotIn('secret-sentinel', str(failure.exception))

    def test_wrong_certificate_or_multiple_signers_is_rejected(self):
        for output in ['Signer #1 certificate SHA-256 digest: ' + 'f' * 64 + '\nSigner #1 key algorithm: RSA\n',
                       'Signer #1 certificate SHA-256 digest: ' + 'e' * 64 + '\nSigner #1 key algorithm: EC\n']:
            with patch('android_apk.tool', side_effect=lambda name: name), \
                    patch('android_apk.run_tool', return_value=output), self.assertRaises(ValueError):
                verify_signature(self.path, 'e' * 64)


class RealSigningTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('KAUSWAY_COMPANION_APK'), 'Set KAUSWAY_COMPANION_APK for real Android signing tools')
    def test_real_unsigned_apk_signs_repeatably_and_wrong_key_is_rejected(self):
        from packages import digest, sign_client_candidate, verify_candidate, zip_files
        import test_packages as fixtures
        source = Path(os.environ['KAUSWAY_COMPANION_APK'])
        release = load_release()
        sdk = zip_files(ROOT / f'dist/kausway-client-android-{release["client"]["version"]}.aar')
        verify_payload(source, release, sdk)
        fixture = fixtures.PackageTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.release['client'] = copy.deepcopy(release['client'])
        fixture.fixtures()
        sdk_input = fixture.inputs / 'sdk'
        shutil.copyfile(ROOT / f'dist/kausway-client-android-{release["client"]["version"]}.aar',
                        sdk_input / f'kausway-client-android-{release["client"]["version"]}.aar')
        shutil.copyfile(source, sdk_input / apk_name(release))
        (sdk_input / 'BUILD-INFO.android-sdk.json').unlink()
        fixture.generic(sdk_input, 'android-sdk')
        candidate = fixture.root / 'unsigned-candidate'
        fixtures.assemble(fixture.inputs, candidate, 'client', fixture.release, fixture.sha, '11', 1)
        frozen = digest(candidate / 'RELEASE-MANIFEST.json')
        from apple_sdk import archive_name as apple_archive_name
        apple = apple_archive_name(fixture.release['client']['version'])
        apple_digest = digest(candidate / apple)
        with tempfile.TemporaryDirectory(prefix='kausway-ephemeral-signing-test-') as folder:
            work = Path(folder)
            env = dict(os.environ, ANDROID_SIGNING_STORE_PASSWORD=secrets.token_hex(24), ANDROID_SIGNING_KEY_ALIAS='fixture')
            env['ANDROID_SIGNING_KEY_PASSWORD'] = env['ANDROID_SIGNING_STORE_PASSWORD']
            key = work / 'test.p12'
            run_tool(['keytool', '-genkeypair', '-alias', 'fixture', '-keyalg', 'RSA', '-keysize', '4096',
                      '-validity', '10000', '-dname', 'CN=Kausway Ephemeral Test', '-storetype', 'PKCS12',
                      '-keystore', str(key), '-storepass:env', 'ANDROID_SIGNING_STORE_PASSWORD',
                      '-keypass:env', 'ANDROID_SIGNING_KEY_PASSWORD'], env)
            cert = subprocess.run(['keytool', '-exportcert', '-alias', 'fixture', '-keystore', str(key),
                                   '-storepass:env', 'ANDROID_SIGNING_STORE_PASSWORD'], env=env,
                                  capture_output=True, check=True, timeout=60).stdout
            env['ANDROID_SIGNING_CERT_SHA256'] = hashlib.sha256(cert).hexdigest()
            env['ANDROID_SIGNING_KEYSTORE_BASE64'] = base64.b64encode(key.read_bytes()).decode()
            for name in ['first', 'second']:
                signed = sign_client_candidate(candidate, work / name, fixture.release, env)
                info = verify_candidate(signed, 'client', fixture.release, fixture.sha, require_signed=True)
                self.assertEqual(info['android_signing']['unsigned_apk_sha256'], digest(source))
                self.assertEqual(info['android_signing']['candidate_manifest_sha256'], frozen)
                self.assertEqual(digest(signed / apple), apple_digest)
            self.assertEqual({p.name: digest(p) for p in (work / 'first').iterdir()},
                             {p.name: digest(p) for p in (work / 'second').iterdir()})
            self.assertEqual(digest(candidate / 'RELEASE-MANIFEST.json'), frozen)
            wrong = dict(env, ANDROID_SIGNING_CERT_SHA256='f' * 64)
            with self.assertRaisesRegex(ValueError, 'certificate/algorithm'):
                sign_apk(source, work / 'wrong.apk', wrong)
