#!/usr/bin/env python3
"""Run native host acceptance from the checksum-verified, extracted distribution."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, required=True)
    parser.add_argument('--client', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=False)
    verifier = runpy.run_path(str(ROOT / 'scripts/ci/development-package-smoke.py'))
    archives = [*args.artifacts.glob('*.tar.gz'), *args.artifacts.glob('*.zip')]
    if len(archives) != 1:
        raise ValueError('Expected exactly one host-only native archive')
    archive = archives[0]
    expected = archive.with_name(archive.name + '.sha256').read_text().split()
    if len(expected) != 2 or expected[1] != archive.name:
        raise ValueError('Incorrect native archive checksum file')
    tree, manifest = verifier['verify_archive'](archive, expected[0], args.work / 'extracted')
    if manifest['component'] != 'host' or manifest['release_track'] != 'suite' or len(manifest['binaries']) != 1:
        raise ValueError('Native distribution must contain only the Suite host')
    host = tree / manifest['binaries'][0]
    if manifest['platform'] == 'macos':
        subprocess.run(['codesign', '--verify', '--strict', str(host)], check=True)
    client = Path(str(args.client) + '.exe') if os.name == 'nt' else args.client
    subprocess.run([sys.executable, str(ROOT / 'scripts/ci/native-host-smoke.py'), '--host', str(host),
                    '--client', str(client), '--work', str(args.work / 'runtime')], check=True)


if __name__ == '__main__':
    main()
