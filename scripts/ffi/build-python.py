#!/usr/bin/env python3
"""Build, generate, test and stage a Linux x86-64 development binding artifact. Never publish."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'rust/Cargo.toml'
TARGET = 'x86_64-unknown-linux-gnu'


def run(*command, **kwargs):
    # rustup chooses a toolchain from cwd, not --manifest-path.
    directory = ROOT / 'rust' if command[0] == 'cargo' else ROOT
    return subprocess.run(command, cwd=directory, check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New or empty artifact directory')
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        parser.error('This validation artifact supports Linux x86-64 only')
    output = args.output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        parser.error('Output must be a new or empty directory; artifacts are never overwritten')
    if os.environ.get('CARGO_BUILD_TARGET') not in (None, TARGET):
        parser.error('Unset CARGO_BUILD_TARGET: this script builds for the local Linux host')

    run(sys.executable, 'scripts/releases/sync-versions.py', '--check')
    run('cargo', 'build', '--manifest-path', str(MANIFEST), '--locked', '-p', 'kausway-client-ffi', '--lib')
    metadata = json.loads(subprocess.check_output(['cargo', 'metadata', '--manifest-path', str(MANIFEST),
                                                  '--locked', '--format-version', '1', '--filter-platform', TARGET], cwd=ROOT / 'rust'))
    target = Path(metadata['target_directory'])
    binaries = target / (TARGET if os.environ.get('CARGO_BUILD_TARGET') else '') / 'debug'
    with tempfile.TemporaryDirectory(prefix='kausway-python-package-') as temporary:
        stage = Path(temporary)
        # Capture the runtime-only build before enabling the optional generator feature.
        shutil.copyfile(binaries / 'libkausway_client_ffi.so', stage / 'libkausway_client_ffi.so')
        run('cargo', 'run', '--manifest-path', str(MANIFEST), '--locked', '-p', 'kausway-client-ffi',
            '--features', 'bindgen', '--bin', 'kausway-uniffi-bindgen', '--', 'generate',
            '--library', str(stage / 'libkausway_client_ffi.so'), '--language', 'python',
            '--config', str(ROOT / 'rust/crates/kausway-client-ffi/bindgen.toml'),
            '--out-dir', str(stage), '--no-format')
        run('cargo', 'build', '--manifest-path', str(MANIFEST), '--locked', '-p', 'kausway-host', '--bin', 'kausway-host')
        run(sys.executable, 'scripts/ffi/python-integration.py', '--bindings', str(stage), '--host', str(binaries / 'kausway-host'),
            env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        shutil.copyfile(ROOT / 'scripts/ffi/example.py', stage / 'example.py')
        shutil.copyfile(ROOT / 'scripts/ffi/README-artifact.md', stage / 'README.md')
        for name in ['LICENSE-MIT', 'LICENSE-APACHE']:
            shutil.copyfile(ROOT / name, stage / name)
        mpl = ROOT / 'scripts/packaging/notices/MPL-2.0.txt'
        shutil.copyfile(mpl, stage / 'LICENSE-MPL-2.0')
        notices = runpy.run_path(str(ROOT / 'scripts/packaging/package-development.py'))['notices']
        notices(metadata, 'linux', stage / 'licenses', roots=['kausway-client-ffi'], additional_fallbacks={'MPL-2.0': mpl})
        package = next(item for item in metadata['packages'] if item['name'] == 'kausway-client-ffi')
        uniffi = next(item for item in metadata['packages'] if item['name'] == 'uniffi')
        (stage / 'BINDINGS.json').write_text(json.dumps({
            'client_version': package['version'], 'uniffi_version': uniffi['version'], 'target': TARGET,
            'profile': 'debug', 'python_minimum': '3.11', 'validation_python': platform.python_version(),
            'development': True,
        }, indent=2) + '\n')
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        run(sys.executable, 'scripts/ci/artifact-manifest.py', '--directory', str(stage), '--kind', 'client-ffi-python',
            '--target', TARGET, '--commit', commit)
        checksums = []
        for path in sorted(stage.rglob('*')):
            if path.is_file():
                with path.open('rb') as source:
                    checksums.append(f'{hashlib.file_digest(source, "sha256").hexdigest()}  {path.relative_to(stage).as_posix()}\n')
        (stage / 'SHA256SUMS').write_text(''.join(checksums))
        output.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, output, dirs_exist_ok=True)
    print(f'Validated Python development bindings staged at {output}')


if __name__ == '__main__':
    main()
