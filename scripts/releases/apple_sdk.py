"""Apple SDK release verification, using only the Python standard library on any OS."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import struct
import tarfile
import tempfile
import tomllib

from versions import ROOT

TARGETS = ('aarch64-apple-ios', 'aarch64-apple-ios-sim', 'x86_64-apple-ios',
           'aarch64-apple-darwin', 'x86_64-apple-darwin')
SLICES = {('ios', None): ({'arm64'}, 2), ('ios', 'simulator'): ({'arm64', 'x86_64'}, 7),
          ('macos', None): ({'arm64', 'x86_64'}, 1)}
CPU = {'arm64': 0x100000c, 'x86_64': 0x1000007}
MANIFEST = 'BUILD-INFO.apple-sdk.json'


def archive_name(version):
    return f'kausway-client-apple-{version}.tar.gz'


def sha256(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def relative(name):
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or '\\' in name or
            any(part in ('', '.', '..') for part in name.split('/'))):
        raise ValueError('Unsafe Apple SDK path')
    return path


def file_hashes(directory, excluded=()):
    result = {}
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            raise ValueError('Apple SDK contains a link')
        if path.is_file() and path.relative_to(directory).as_posix() not in excluded:
            result[path.relative_to(directory).as_posix()] = sha256(path)
    return result


def sums(directory):
    return ''.join(f'{value}  {name}\n' for name, value in file_hashes(directory, {'SHA256SUMS'}).items())


def verify_static_slice(source, offset, size, architecture, platform):
    """Read BSD/GNU ar member headers and Mach-O load commands; never execute SDK code."""
    source.seek(offset)
    if source.read(8) != b'!<arch>\n':
        raise ValueError('Apple SDK native slice is not a static archive')
    end, current, objects, platforms = offset + size, offset + 8, 0, set()
    while current < end:
        source.seek(current)
        header = source.read(60)
        if len(header) != 60 or header[58:] != b'`\n':
            raise ValueError('Malformed Apple SDK static archive member')
        try:
            length = int(header[48:58])
            extended = int(header[3:16]) if header.startswith(b'#1/') else 0
        except ValueError as error:
            raise ValueError('Malformed Apple SDK static archive size') from error
        start, limit = current + 60 + extended, current + 60 + length
        if length < 0 or extended < 0 or start > limit or limit > end:
            raise ValueError('Apple SDK static archive member escapes its slice')
        source.seek(start)
        raw = source.read(min(32, limit - start))
        if raw[:4] == b'\xcf\xfa\xed\xfe':
            if len(raw) != 32:
                raise ValueError('Truncated Apple SDK Mach-O header')
            _, cpu, _, kind, count, command_size, _, _ = struct.unpack('<8I', raw)
            if cpu != CPU[architecture] or kind != 1 or command_size > limit - start - 32:
                raise ValueError('Apple SDK Mach-O architecture/header mismatch')
            position, command_end = start + 32, start + 32 + command_size
            if count > command_size // 8:
                raise ValueError('Invalid Apple SDK Mach-O command count')
            for _ in range(count):
                source.seek(position)
                command, length_command = struct.unpack('<II', source.read(8))
                if length_command < 8 or position + length_command > command_end:
                    raise ValueError('Invalid Apple SDK Mach-O load command')
                if command == 0x32:  # LC_BUILD_VERSION distinguishes device ARM64 from simulator ARM64.
                    if length_command < 24:
                        raise ValueError('Truncated Apple SDK platform command')
                    platforms.add(struct.unpack('<I', source.read(4))[0])
                elif command in (0x24, 0x25):  # Older clang objects can use LC_VERSION_MIN_*.
                    platforms.add(1 if command == 0x24 else 7 if architecture == 'x86_64' else 2)
                position += length_command
            if position != command_end:
                raise ValueError('Apple SDK Mach-O command size mismatch')
            objects += 1
        current = limit + length % 2
    if current != end or not objects or platforms != {platform}:
        raise ValueError('Apple SDK native platform mismatch or missing Mach-O objects')


def verify_static_library(path, architectures, platform):
    size = path.stat().st_size
    with path.open('rb') as source:
        magic = source.read(4)
        if len(architectures) == 1:
            verify_static_slice(source, 0, size, next(iter(architectures)), platform)
            return
        formats = {b'\xca\xfe\xba\xbe': ('>', False), b'\xbe\xba\xfe\xca': ('<', False),
                   b'\xca\xfe\xba\xbf': ('>', True), b'\xbf\xba\xfe\xca': ('<', True)}
        if magic not in formats:
            raise ValueError('Apple SDK universal library is not a fat binary')
        endian, wide = formats[magic]
        count = struct.unpack(endian + 'I', source.read(4))[0]
        if count != len(architectures):
            raise ValueError('Apple SDK universal architecture count mismatch')
        slices, ranges = {}, []
        for index in range(count):
            source.seek(8 + index * (32 if wide else 20))
            raw = source.read(32 if wide else 20)
            cpu, _, offset, length, *_ = struct.unpack(endian + ('IIQQII' if wide else 'IIIII'), raw)
            if cpu in slices or offset < 8 + count * (32 if wide else 20) or length < 8 or offset + length > size:
                raise ValueError('Invalid Apple SDK universal slice bounds')
            slices[cpu] = (offset, length)
            ranges.append((offset, offset + length))
        if set(slices) != {CPU[arch] for arch in architectures} or any(
                left[1] > right[0] for left, right in zip(sorted(ranges), sorted(ranges)[1:])):
            raise ValueError('Apple SDK universal architectures overlap or mismatch')
        for architecture in architectures:
            verify_static_slice(source, *slices[CPU[architecture]], architecture, platform)


def verify_tree(directory, release, commit, *, development):
    info = json.loads((directory / MANIFEST).read_text())
    if (info.get('format_version') != 1 or info.get('kind') != 'apple-sdk' or
            info.get('target') != 'apple-ios-macos-universal' or info.get('development') is not development or
            info.get('ci', {}).get('commit') != commit or info.get('release_versions', {}).get('client') != release['client']):
        raise ValueError('Apple SDK source/version/target identity mismatch')
    if not development and (info.get('release_candidate') is not True or
                            not re.fullmatch('[0-9a-f]{64}', info.get('source_manifest_sha256', ''))):
        raise ValueError('Apple SDK is not a release candidate')
    if file_hashes(directory, {MANIFEST, 'SHA256SUMS'}) != info['files']:
        raise ValueError('Apple SDK file inventory/hash mismatch')
    if (directory / 'SHA256SUMS').read_text() != sums(directory):
        raise ValueError('Apple SDK checksum inventory mismatch')
    bindings = json.loads((directory / 'BINDINGS.json').read_text())
    uniffi = tomllib.loads((ROOT / 'rust/crates/kausway-client-ffi/Cargo.toml').read_text())['dependencies']['uniffi']['version'].removeprefix('=')
    if (bindings.get('client_version') != release['client']['version'] or bindings.get('development') is not development
            or len(bindings.get('targets', [])) != len(TARGETS) or set(bindings['targets']) != set(TARGETS)
            or bindings.get('minimum_ios') != '15.0' or bindings.get('minimum_macos') != '12.0'
            or bindings.get('uniffi_version') != uniffi
            or not development and bindings.get('release_candidate') is not True
            or not all(bindings.get(key) for key in ('uniffi_version', 'xcode', 'swift', 'rust'))):
        raise ValueError('Apple SDK binding metadata mismatch')
    sdk = directory / 'KauswayClient'
    if (sdk / 'release-version.properties').read_text() != f'version={release["client"]["version"]}\n':
        raise ValueError('Apple SDK synchronized version mismatch')
    required = ['Package.swift', 'README.md', 'Sources/KauswayClient/Configuration.swift',
                'Sources/KauswayClient/KauswayClient.swift', 'Generated/Swift/KauswayClientNative.swift',
                'Generated/Headers/KauswayClientFFI.h', 'Generated/Headers/module.modulemap',
                'Tests/KauswayClientTests/ClientTests.swift']
    if any(not (sdk / name).is_file() or not (sdk / name).stat().st_size for name in required):
        raise ValueError('Apple SDK is missing its Swift package/bindings/usage guide')
    if not (directory / 'Consumer/KauswaySDKConsumer.xcodeproj/project.pbxproj').is_file():
        raise ValueError('Apple SDK is missing its independent consumer')
    for name in ['LICENSE-MIT', 'LICENSE-APACHE', 'LICENSE-MPL-2.0',
                 *[f'{target}/{name}' for target in TARGETS for name in ('THIRD-PARTY.json', 'THIRD-PARTY-NOTICES.md')]]:
        path = directory / 'licenses' / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError('Apple SDK is missing dependency notices')
    for name in info['files']:
        if any(part in ('.build', '.swiftpm', 'DerivedData') or part.endswith('.xcresult') for part in PurePosixPath(name).parts):
            raise ValueError('Apple SDK contains build/test caches')
    framework = sdk / 'Artifacts/KauswayClientFFI.xcframework'
    libraries = plistlib.loads((framework / 'Info.plist').read_bytes())['AvailableLibraries']
    found, identifiers = set(), set()
    for library in libraries:
        key = (library['SupportedPlatform'], library.get('SupportedPlatformVariant'))
        if key in found or key not in SLICES or set(library['SupportedArchitectures']) != SLICES[key][0]:
            raise ValueError('Apple SDK XCFramework platform/architecture mismatch')
        found.add(key)
        identifier = str(relative(library['LibraryIdentifier']))
        if identifier in identifiers:
            raise ValueError('Apple SDK reuses an XCFramework slice directory')
        identifiers.add(identifier)
        base = framework / identifier
        native = base / relative(library['LibraryPath'])
        headers = base / relative(library['HeadersPath'])
        if not native.name.endswith('.a'):
            raise ValueError('Apple SDK must contain static native libraries')
        for name in ('module.modulemap', 'KauswayClientFFI.h'):
            if (headers / name).read_bytes() != (sdk / 'Generated/Headers' / name).read_bytes():
                raise ValueError('Apple SDK slice headers do not match generated bindings')
        verify_static_library(native, *SLICES[key])
    if found != set(SLICES):
        raise ValueError('Apple SDK is missing an XCFramework platform')
    return info


def promote_tree(source, output, release, commit):
    """Change classification/checksums only; compiled and generated payload bytes stay intact."""
    info = verify_tree(source, release, commit, development=True)
    shutil.copytree(source, output)
    bindings = json.loads((output / 'BINDINGS.json').read_text())
    bindings.update(development=False, release_candidate=True)
    (output / 'BINDINGS.json').write_text(json.dumps(bindings, indent=2) + '\n')
    info.update(development=False, release_candidate=True, source_manifest_sha256=sha256(source / MANIFEST))
    info['files'] = file_hashes(output, {MANIFEST, 'SHA256SUMS'})
    (output / MANIFEST).write_text(json.dumps(info, indent=2) + '\n')
    (output / 'SHA256SUMS').write_text(sums(output))
    verify_tree(output, release, commit, development=False)


def verify_archive(path, release, commit):
    root = archive_name(release['client']['version']).removesuffix('.tar.gz')
    with tempfile.TemporaryDirectory(prefix='kausway-apple-verify-') as temporary:
        destination = Path(temporary)
        with tarfile.open(path) as archive:
            seen, total = set(), 0
            for entry in archive:
                name = str(relative(entry.name))
                if name in seen or len(seen) >= 20000 or PurePosixPath(name).parts[0] != root:
                    raise ValueError('Duplicate, excessive or unexpected Apple SDK archive paths')
                seen.add(name)
                total += entry.size
                if total > 6 * 1024**3 or entry.size > 2 * 1024**3 or not (entry.isfile() or entry.isdir()):
                    raise ValueError('Oversized or linked Apple SDK archive payload')
                target = destination / name
                if entry.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(entry) as content, target.open('xb') as output:
                        shutil.copyfileobj(content, output)
        return verify_tree(destination / root, release, commit, development=False)
