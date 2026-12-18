#!/usr/bin/env python3
"""Build the flat Jellyfin distribution ZIP. Docker uses package-plugin.sh separately."""
import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/releases'))
from versions import load_release, plugin_version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('publish', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    base = ROOT / 'integrations/jellyfin'
    meta = json.loads((base / 'meta.json').read_text())
    version = plugin_version(load_release())
    project = ET.parse(base / 'plugin/Jellyfin.Plugin.Kausway.csproj')
    sdk = {p.get('Version') for p in project.findall('.//PackageReference') if p.get('Include').startswith('Jellyfin.')}
    if meta['version'] != version or sdk != {meta['targetAbi'].removesuffix('.0')}:
        raise ValueError('Jellyfin metadata must match Suite version and Jellyfin SDK')
    args.destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.destination / f'JellyfinKausway_{version}.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
        for source in [args.publish / 'Jellyfin.Plugin.Kausway.dll', base / 'meta.json', ROOT / 'LICENSE-MIT', ROOT / 'LICENSE-APACHE']:
            archive.write(source, source.name)


if __name__ == '__main__':
    main()
