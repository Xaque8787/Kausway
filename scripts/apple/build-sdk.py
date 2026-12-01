#!/usr/bin/env python3
"""Build a development Swift package/XCFramework on macOS. Never publish or sign an app."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import runpy
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/releases'))
from versions import version

TARGETS = ('aarch64-apple-ios', 'aarch64-apple-ios-sim', 'x86_64-apple-ios',
           'aarch64-apple-darwin', 'x86_64-apple-darwin')
EXPECTED_SLICES = {('ios', None): {'arm64'}, ('ios', 'simulator'): {'arm64', 'x86_64'},
                   ('macos', None): {'arm64', 'x86_64'}}


def run(*command, **kwargs):
    return subprocess.run(command, cwd=ROOT / 'rust' if command[0] == 'cargo' else ROOT,
                          check=True, **kwargs)


def verify_framework(path):
    with (path / 'Info.plist').open('rb') as source:
        libraries = plistlib.load(source)['AvailableLibraries']
    found = {}
    for library in libraries:
        key = (library['SupportedPlatform'], library.get('SupportedPlatformVariant'))
        if key in found:
            raise ValueError('Duplicate XCFramework platform slice')
        found[key] = set(library['SupportedArchitectures'])
        for field in ['LibraryIdentifier', 'LibraryPath', 'HeadersPath']:
            if Path(library[field]).is_absolute() or '..' in Path(library[field]).parts:
                raise ValueError('XCFramework path escapes its slice')
        base = path / library['LibraryIdentifier']
        if not (base / library['LibraryPath']).is_file() or not (base / library['HeadersPath'] / 'module.modulemap').is_file():
            raise ValueError('XCFramework is missing a static library or module map')
    if found != EXPECTED_SLICES:
        raise ValueError('XCFramework must contain device ARM64, universal simulator and universal macOS separately')


def prepare(output):
    if platform.system() != 'Darwin':
        raise ValueError('Apple SDK cross-compilation requires macOS and Xcode')
    if os.environ.get('CARGO_BUILD_TARGET'):
        raise ValueError('Unset CARGO_BUILD_TARGET; this script selects each Apple target explicitly')
    if output.exists():
        raise ValueError('Output already exists; use a new directory')
    run(sys.executable, 'scripts/releases/sync-versions.py', '--check')
    run('cargo', 'build', '--locked', '-p', 'kausway-client-ffi', '--features', 'bindgen', '--bin', 'kausway-uniffi-bindgen')
    metadata = json.loads(subprocess.check_output(['cargo', 'metadata', '--locked', '--no-deps', '--format-version', '1'], cwd=ROOT / 'rust'))
    target_dir = Path(metadata['target_directory'])
    generator = target_dir / 'debug/kausway-uniffi-bindgen'
    environment = {**os.environ, 'IPHONEOS_DEPLOYMENT_TARGET': '15.0', 'MACOSX_DEPLOYMENT_TARGET': '12.0'}
    with tempfile.TemporaryDirectory(prefix='kausway-apple-build-') as temporary:
        temporary = Path(temporary)
        sdk = temporary / 'KauswayClient'
        sdk.mkdir()
        for name in ['Package.swift', 'release-version.properties', 'README.md']:
            shutil.copyfile(ROOT / 'sdks/apple' / name, sdk / name)
        for name in ['Sources', 'Tests']:
            shutil.copytree(ROOT / 'sdks/apple' / name, sdk / name)
        headers = sdk / 'Generated/Headers'
        swift = sdk / 'Generated/Swift'
        headers.mkdir(parents=True)
        swift.mkdir(parents=True)
        reference = None
        for target in TARGETS:
            run('cargo', 'rustc', '--release', '--locked', '-p', 'kausway-client-ffi', '--lib',
                '--target', target, '--', '--print', 'native-static-libs', env=environment)
            generated = temporary / f'generated-{target}'
            run(str(generator), 'generate', '--library', str(target_dir / target / 'release/libkausway_client_ffi.dylib'),
                '--language', 'swift', '--config', str(ROOT / 'rust/crates/kausway-client-ffi/bindgen.toml'),
                '--out-dir', str(generated), '--no-format')
            current = {p.name: p.read_bytes() for p in generated.iterdir() if p.is_file()}
            if reference is None:
                reference = current
                shutil.copyfile(generated / 'KauswayClientNative.swift', swift / 'KauswayClientNative.swift')
                shutil.copyfile(generated / 'KauswayClientFFI.h', headers / 'KauswayClientFFI.h')
                shutil.copyfile(generated / 'KauswayClientFFI.modulemap', headers / 'module.modulemap')
            elif current != reference:
                raise ValueError('Generated bindings differ between Apple architectures/platforms')
        macos = temporary / 'macos/libkausway_client_ffi.a'
        simulator = temporary / 'simulator/libkausway_client_ffi.a'
        for path, targets in [(macos, TARGETS[3:]), (simulator, TARGETS[1:3])]:
            path.parent.mkdir()
            run('xcrun', 'lipo', '-create', *(str(target_dir / t / 'release/libkausway_client_ffi.a') for t in targets), '-output', str(path))
            archs = set(subprocess.check_output(['xcrun', 'lipo', '-archs', str(path)], text=True).split())
            if archs != {'arm64', 'x86_64'}:
                raise ValueError('Universal library is missing an architecture')
        artifacts = sdk / 'Artifacts'
        artifacts.mkdir()
        framework = artifacts / 'KauswayClientFFI.xcframework'
        run('xcodebuild', '-create-xcframework', '-library', str(target_dir / TARGETS[0] / 'release/libkausway_client_ffi.a'),
            '-headers', str(headers), '-library', str(simulator), '-headers', str(headers),
            '-library', str(macos), '-headers', str(headers), '-output', str(framework))
        verify_framework(framework)
        consumer = temporary / 'Consumer'
        shutil.copytree(ROOT / 'examples/apple-sdk-consumer', consumer, ignore=shutil.ignore_patterns('DerivedData', '*.xcresult'))
        project = consumer / 'KauswaySDKConsumer.xcodeproj/project.pbxproj'
        text = project.read_text()
        if text.count('../../sdks/apple') != 2:
            raise ValueError('Consumer package/test-source references changed; inspect staging')
        project.write_text(text.replace('../../sdks/apple', '../KauswayClient'))
        output.mkdir(parents=True)
        shutil.copytree(sdk, output / 'KauswayClient')
        shutil.copytree(consumer, output / 'Consumer')
    print(f'Apple development SDK built at {output}; run acceptance tests before finalizing.')


def bundle_notices(licenses):
    if licenses.exists():
        raise ValueError('Notice output already exists; do not overwrite its provenance')
    licenses.mkdir(parents=True)
    for name in ['LICENSE-MIT', 'LICENSE-APACHE']:
        shutil.copyfile(ROOT / name, licenses / name)
    mpl = ROOT / 'scripts/packaging/notices/MPL-2.0.txt'
    shutil.copyfile(mpl, licenses / 'LICENSE-MPL-2.0')
    notices = runpy.run_path(str(ROOT / 'scripts/packaging/package-development.py'))['notices']
    for target in TARGETS:
        metadata = json.loads(subprocess.check_output(['cargo', 'metadata', '--locked', '--format-version', '1', '--filter-platform', target], cwd=ROOT / 'rust'))
        notices(metadata, 'apple', licenses / target, roots=['kausway-client-ffi'], additional_fallbacks={'MPL-2.0': mpl})


def finalize(output):
    sdk = output / 'KauswayClient'
    verify_framework(sdk / 'Artifacts/KauswayClientFFI.xcframework')
    bundle_notices(output / 'licenses')
    metadata = json.loads(subprocess.check_output(['cargo', 'metadata', '--locked', '--format-version', '1'], cwd=ROOT / 'rust'))
    uniffi = next(p['version'] for p in metadata['packages'] if p['name'] == 'uniffi')
    (output / 'BINDINGS.json').write_text(json.dumps({
        'development': True, 'client_version': version('client'), 'uniffi_version': uniffi,
        'targets': TARGETS, 'minimum_ios': '15.0', 'minimum_macos': '12.0',
        'xcode': subprocess.check_output(['xcodebuild', '-version'], text=True).strip(),
        'swift': subprocess.check_output(['swift', '--version'], text=True).strip(),
        'rust': subprocess.check_output(['rustc', '--version'], cwd=ROOT / 'rust', text=True).strip(),
    }, indent=2) + '\n')
    # Build/test caches are not SDK contents. Keep only the explicit package and consumer files.
    with tempfile.TemporaryDirectory(prefix='kausway-apple-package-') as temporary:
        stage = Path(temporary)
        shutil.copytree(output, stage, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('.build', '.swiftpm', 'DerivedData', '*.xcresult'))
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        run(sys.executable, 'scripts/ci/artifact-manifest.py', '--directory', str(stage), '--kind', 'apple-sdk',
            '--target', 'apple-ios-macos-universal', '--commit', commit)
        checksums = []
        for path in sorted(stage.rglob('*')):
            if path.is_file():
                with path.open('rb') as source:
                    checksums.append(f'{hashlib.file_digest(source, "sha256").hexdigest()}  {path.relative_to(stage).as_posix()}\n')
        (stage / 'SHA256SUMS').write_text(''.join(checksums))
        package = output.parent / f'{output.name}-artifact'
        if package.exists():
            raise ValueError('Final artifact directory already exists')
        shutil.copytree(stage, package)
    print(f'Finalized development artifact at {package}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'check-notices', 'finalize'])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'build':
        prepare(args.output.resolve())
    elif args.action == 'check-notices':
        # Cargo metadata and notice collection require neither Xcode nor an SDK
        # build, so missing notices can fail before expensive compilation/tests.
        bundle_notices(args.output.resolve())
    else:
        finalize(args.output.resolve())


if __name__ == '__main__':
    main()
