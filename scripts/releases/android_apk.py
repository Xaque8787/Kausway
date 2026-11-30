"""Companion APK identity, native payload checks and manual-release signing."""
import base64
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile

PACKAGE_ID = 'io.github.xaque8787.kausway.client'
ABIS = ('arm64-v8a', 'armeabi-v7a', 'x86_64')
BUILD_TOOLS = '35.0.0'
SECRETS = ('ANDROID_SIGNING_KEYSTORE_BASE64', 'ANDROID_SIGNING_STORE_PASSWORD',
           'ANDROID_SIGNING_KEY_ALIAS', 'ANDROID_SIGNING_KEY_PASSWORD', 'ANDROID_SIGNING_CERT_SHA256')


def apk_name(release):
    return f'kausway-companion-{release["client"]["version"]}-android-universal.apk'


def manifest_elements(data):
    """Read the small subset of Android binary XML needed for release identity."""
    def header(offset):
        kind, size, length = struct.unpack_from('<HHI', data, offset)
        if size < 8 or length < size or offset + length > len(data):
            raise ValueError('Invalid APK manifest chunk')
        return kind, size, length

    try:
        kind, size, length = header(0)
        if kind != 3 or length != len(data):
            raise ValueError('APK manifest must be Android binary XML')
        strings, elements, offset = [], [], size
        while offset < len(data):
            kind, size, length = header(offset)
            if kind == 1:
                count, _, flags, start, _ = struct.unpack_from('<IIIII', data, offset + 8)
                if size < 28 or size + count * 4 > start or start >= length:
                    raise ValueError('Invalid APK manifest string pool')
                strings = []
                for i in range(count):
                    position = offset + start + struct.unpack_from('<I', data, offset + size + i * 4)[0]
                    def read_length(position, utf8):
                        value = data[position] if utf8 else struct.unpack_from('<H', data, position)[0]
                        step, flag = (1, 0x80) if utf8 else (2, 0x8000)
                        if value & flag:
                            extra = data[position + step] if utf8 else struct.unpack_from('<H', data, position + step)[0]
                            return ((value & (flag - 1)) << (8 * step)) | extra, position + step * 2
                        return value, position + step
                    utf8 = bool(flags & 0x100)
                    size_value, position = read_length(position, utf8)
                    if utf8:
                        size_value, position = read_length(position, True)
                    end = position + size_value * (1 if utf8 else 2)
                    if end > offset + length:
                        raise ValueError('Invalid APK manifest string')
                    strings.append(data[position:end].decode('utf-8' if utf8 else 'utf-16le'))
            elif kind == 0x102:
                if not strings or size < 16:
                    raise ValueError('Invalid APK manifest element')
                _, name, start, width, count = struct.unpack_from('<IIHHH', data, offset + size)
                if width < 20 or size + start + count * width > length:
                    raise ValueError('Invalid APK manifest attributes')
                attributes = {}
                for index in range(count):
                    position = offset + size + start + index * width
                    namespace, key, raw, _, _, value_type, value = struct.unpack_from('<IIIHBBI', data, position)
                    namespace = '' if namespace == 0xffffffff else strings[namespace]
                    key = (namespace, strings[key])
                    if key in attributes:
                        raise ValueError('Duplicate APK manifest attribute')
                    if value_type == 3:
                        value = strings[value]
                    elif value_type == 0x12:
                        value = bool(value)
                    elif value_type not in (0x10, 0x11):
                        value = strings[raw] if raw != 0xffffffff else None
                    attributes[key] = value
                elements.append((strings[name], attributes))
            offset += length
        return elements
    except (IndexError, struct.error, UnicodeError) as error:
        raise ValueError('Malformed APK manifest') from error


def signing_ids(path):
    """Inspect the signing-block envelope; cryptographic verification is separate."""
    with zipfile.ZipFile(path) as archive, path.open('rb') as source:
        end = archive.start_dir
        if end < 24:
            return set()
        source.seek(end - 24)
        size, magic = struct.unpack('<Q16s', source.read(24))
        if magic != b'APK Sig Block 42':
            return set()
        if size < 24 or size + 8 > end:
            raise ValueError('Invalid APK signing block')
        source.seek(end - size - 8)
        if struct.unpack('<Q', source.read(8))[0] != size:
            raise ValueError('Invalid APK signing block size')
        remaining, identifiers = size - 24, set()
        while remaining:
            if remaining < 12:
                raise ValueError('Invalid APK signing entry')
            length, identifier = struct.unpack('<QI', source.read(12))
            if length < 4 or length + 8 > remaining or identifier in identifiers:
                raise ValueError('Invalid APK signing entry length/identity')
            identifiers.add(identifier)
            source.seek(length - 4, 1)
            remaining -= length + 8
        return identifiers


def verify_payload(path, release, sdk_files, signing=None):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if any(entry.file_size > 256 * 1024 * 1024 for entry in archive.infolist()) or sum(
                entry.file_size for entry in archive.infolist()) > 512 * 1024 * 1024:
            raise ValueError('Oversized APK contents')
        if len(names) != len(set(names)) or archive.testzip() is not None:
            raise ValueError('Invalid APK ZIP contents')
        required = {'AndroidManifest.xml', 'classes.dex', *[f'assets/kausway/{name}' for name in
                    ('LICENSE-MIT', 'LICENSE-APACHE', 'NOTICE', 'THIRD-PARTY-NOTICES.tgz')]}
        if not required <= set(names):
            raise ValueError('APK is missing application code or dependency notices')
        elements = manifest_elements(archive.read('AndroidManifest.xml'))
        android = 'http://schemas.android.com/apk/res/android'
        def one(name):
            matches = [attributes for tag, attributes in elements if tag == name]
            if len(matches) != 1:
                raise ValueError(f'APK requires exactly one {name}')
            return matches[0]
        manifest, sdk, application = one('manifest'), one('uses-sdk'), one('application')
        expected = {('', 'package'): PACKAGE_ID, (android, 'versionName'): release['client']['version'],
                    (android, 'versionCode'): release['client']['android_version_code']}
        if any(manifest.get(key) != value for key, value in expected.items()):
            raise ValueError('Companion APK package/version identity mismatch')
        if manifest.get((android, 'versionCodeMajor'), 0) != 0:
            raise ValueError('Companion APK must use the synchronized 32-bit versionCode')
        if sdk.get((android, 'minSdkVersion')) != 24 or sdk.get((android, 'targetSdkVersion')) != 35:
            raise ValueError('Companion APK Android API mismatch')
        if application.get((android, 'debuggable'), False) or application.get((android, 'testOnly'), False):
            raise ValueError('Debug/test-only APK cannot be released')
        if 'classes.dex' not in names:
            raise ValueError('APK is missing application code')
        expected_libs = {f'lib/{abi}/libkausway_client.so' for abi in ABIS}
        if {name for name in names if name.startswith('lib/') and name.endswith('.so')} != expected_libs:
            raise ValueError('Companion APK native ABI inventory mismatch')
        for abi in ABIS:
            if archive.read(f'lib/{abi}/libkausway_client.so') != sdk_files[f'jni/{abi}/libkausway_client.so']:
                raise ValueError('Companion APK native bytes differ from its released SDK')
        for name in ('LICENSE-MIT', 'LICENSE-APACHE', 'NOTICE', 'THIRD-PARTY-NOTICES.tgz'):
            if not archive.read('assets/kausway/' + name):
                raise ValueError('APK is missing dependency notices')
        v1 = any(re.fullmatch(r'META-INF/[^/]+\.(RSA|DSA|EC)', name, re.I) for name in names)
    ids = signing_ids(path)
    if signing is None:
        if ids or v1:
            raise ValueError('CI companion candidate must be unsigned')
    else:
        if not {0x7109871a, 0xf05368c0} <= ids or v1:
            raise ValueError('Published companion requires APK v2/v3 signatures')
        if (set(signing) != {'certificate_sha256', 'unsigned_apk_sha256', 'candidate_manifest_sha256', 'key_algorithm'}
                or signing['key_algorithm'] != 'RSA'
                or any(not re.fullmatch('[0-9a-f]{64}', signing[key]) for key in
                       ('certificate_sha256', 'unsigned_apk_sha256', 'candidate_manifest_sha256'))):
            raise ValueError('Invalid APK signing provenance')


def tool(name):
    home = os.environ.get('ANDROID_HOME') or os.environ.get('ANDROID_SDK_ROOT')
    path = Path(home) / 'build-tools' / BUILD_TOOLS / name if home else None
    if path and path.is_file():
        return str(path)
    found = shutil.which(name)
    if found:
        return found
    raise ValueError(f'Android build-tools {BUILD_TOOLS} required: {name}')


def run_tool(command, env=None):
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise ValueError('Android signing tool timed out') from error
    if result.returncode:
        # Signing errors can contain keystore details; never echo arguments or tool output.
        raise ValueError(f'Android {Path(command[0]).name} failed; check signing configuration and APK integrity')
    return result.stdout


def verify_signature(path, fingerprint):
    text = run_tool([tool('apksigner'), 'verify', '--verbose', '--print-certs', str(path)])
    found = re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]{64})$', text, re.M)
    algorithms = re.findall(r'^Signer #\d+ key algorithm: (\S+)$', text, re.M)
    if [value.lower() for value in found] != [fingerprint] or algorithms != ['RSA']:
        raise ValueError('APK signing certificate/algorithm does not match the pinned RSA identity')
    run_tool([tool('zipalign'), '-c', '-P', '16', '4', str(path)])


def signing_configuration(env):
    if any(not env.get(key) for key in SECRETS):
        raise ValueError('Missing Android signing configuration for manual Client publication')
    fingerprint = env['ANDROID_SIGNING_CERT_SHA256'].replace(':', '').lower()
    if not re.fullmatch('[0-9a-f]{64}', fingerprint):
        raise ValueError('ANDROID_SIGNING_CERT_SHA256 must be a SHA-256 certificate fingerprint')
    try:
        keystore = base64.b64decode(''.join(env['ANDROID_SIGNING_KEYSTORE_BASE64'].split()), validate=True)
    except ValueError as error:
        raise ValueError('ANDROID_SIGNING_KEYSTORE_BASE64 is not valid base64') from error
    if not keystore or len(keystore) > 1024 * 1024:
        raise ValueError('Invalid Android keystore size')
    return fingerprint, keystore


def sign_apk(source, destination, env):
    fingerprint, keystore = signing_configuration(env)
    if destination.exists():
        raise ValueError('APK signing output already exists')
    with tempfile.TemporaryDirectory(prefix='kausway-signing-') as temporary:
        work = Path(temporary)
        key, aligned = work / 'release.p12', work / 'aligned.apk'
        key.write_bytes(keystore)
        key.chmod(0o600)
        run_tool([tool('zipalign'), '-P', '16', '-f', '4', str(source), str(aligned)])
        run_tool([tool('apksigner'), 'sign', '--ks', str(key), '--ks-key-alias', env['ANDROID_SIGNING_KEY_ALIAS'],
                  '--ks-pass', 'env:ANDROID_SIGNING_STORE_PASSWORD', '--key-pass', 'env:ANDROID_SIGNING_KEY_PASSWORD',
                  '--min-sdk-version', '24', '--v1-signing-enabled', 'false', '--v2-signing-enabled', 'true',
                  '--v3-signing-enabled', 'true', '--v4-signing-enabled', 'false',
                  '--out', str(destination), str(aligned)], env=dict(env))
    verify_signature(destination, fingerprint)
    with zipfile.ZipFile(source) as before, zipfile.ZipFile(destination) as after:
        if (before.namelist() != after.namelist()
                or any(before.read(name) != after.read(name) for name in before.namelist())):
            raise ValueError('Signing changed the validated APK contents')
    return fingerprint
