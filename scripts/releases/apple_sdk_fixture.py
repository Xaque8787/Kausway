"""Non-executable Mach-O/archive fixtures for release policy tests on Linux or macOS."""
import json
import plistlib
import struct

import apple_sdk


def static(architecture, platform):
    command = struct.pack('<6I', 0x32, 24, platform, 0x0f0000, 0x0f0000, 0)
    obj = struct.pack('<8I', 0xfeedfacf, apple_sdk.CPU[architecture], 0, 1, 1, len(command), 0, 0) + command
    header = f'{"fixture.o/":<16}{0:<12}{0:<6}{0:<6}{"100644":<8}{len(obj):<10}`\n'.encode()
    return b'!<arch>\n' + header + obj + (b'\n' if len(obj) % 2 else b'')


def universal(platform):
    arm, intel = static('arm64', platform), static('x86_64', platform)
    header = struct.pack('>II', 0xcafebabe, 2)
    header += struct.pack('>5I', apple_sdk.CPU['arm64'], 0, 48, len(arm), 0)
    header += struct.pack('>5I', apple_sdk.CPU['x86_64'], 0, 48 + len(arm), len(intel), 0)
    return header + arm + intel


def seal(directory):
    path = directory / apple_sdk.MANIFEST
    info = json.loads(path.read_text())
    info['files'] = apple_sdk.file_hashes(directory, {apple_sdk.MANIFEST, 'SHA256SUMS'})
    path.write_text(json.dumps(info, indent=2) + '\n')
    (directory / 'SHA256SUMS').write_text(apple_sdk.sums(directory))


def create(directory, release, ci):
    directory.mkdir(parents=True)
    sdk = directory / 'KauswayClient'
    paths = ['Package.swift', 'README.md', 'Sources/KauswayClient/Configuration.swift',
             'Sources/KauswayClient/KauswayClient.swift', 'Generated/Swift/KauswayClientNative.swift',
             'Generated/Headers/KauswayClientFFI.h', 'Generated/Headers/module.modulemap',
             'Tests/KauswayClientTests/ClientTests.swift']
    for name in paths:
        path = sdk / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('fixture ' + name)
    (sdk / 'release-version.properties').write_text(f'version={release["client"]["version"]}\n')
    consumer = directory / 'Consumer/KauswaySDKConsumer.xcodeproj/project.pbxproj'
    consumer.parent.mkdir(parents=True)
    consumer.write_text('fixture consumer')
    framework = sdk / 'Artifacts/KauswayClientFFI.xcframework'
    libraries = []
    for (platform, variant), (architectures, value) in apple_sdk.SLICES.items():
        identifier = platform + '-' + '_'.join(sorted(architectures)) + ('-simulator' if variant else '')
        base = framework / identifier
        (base / 'Headers').mkdir(parents=True)
        for name in ('module.modulemap', 'KauswayClientFFI.h'):
            (base / 'Headers' / name).write_bytes((sdk / 'Generated/Headers' / name).read_bytes())
        (base / 'libkausway_client_ffi.a').write_bytes(static('arm64', value) if len(architectures) == 1 else universal(value))
        item = {'LibraryIdentifier': identifier, 'LibraryPath': 'libkausway_client_ffi.a', 'HeadersPath': 'Headers',
                'SupportedPlatform': platform, 'SupportedArchitectures': sorted(architectures)}
        if variant:
            item['SupportedPlatformVariant'] = variant
        libraries.append(item)
    (framework / 'Info.plist').write_bytes(plistlib.dumps({'AvailableLibraries': libraries}))
    for name in ['LICENSE-MIT', 'LICENSE-APACHE', 'LICENSE-MPL-2.0', *[
            f'{target}/{name}' for target in apple_sdk.TARGETS for name in ('THIRD-PARTY.json', 'THIRD-PARTY-NOTICES.md')]]:
        path = directory / 'licenses' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('[{"name":"fixture"}]' if name.endswith('.json') else 'fixture notice')
    (directory / 'BINDINGS.json').write_text(json.dumps({'development': True, 'client_version': release['client']['version'],
        'uniffi_version': '0.33.0', 'minimum_ios': '15.0', 'minimum_macos': '12.0', 'targets': apple_sdk.TARGETS,
        'xcode': 'fixture', 'swift': 'fixture', 'rust': 'fixture'}))
    (directory / apple_sdk.MANIFEST).write_text(json.dumps({'format_version': 1, 'kind': 'apple-sdk',
        'development': True, 'target': 'apple-ios-macos-universal', 'ci': ci, 'source_dirty': False,
        'release_versions': release}))
    seal(directory)
    return directory
