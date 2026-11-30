#!/usr/bin/env python3
"""Build and run the independent SDK consumer on an owned iPhone simulator."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def run(*command):
    subprocess.run(command, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--host', type=Path, required=True)
    parser.add_argument('--encoder', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    if args.work.exists():
        parser.error('Use a new work directory; stale simulator results must not be reused')
    args.work.mkdir(parents=True)
    devices = json.loads(subprocess.check_output(['xcrun', 'simctl', 'list', 'devices', 'available', '--json']))['devices']
    types = json.loads(subprocess.check_output(['xcrun', 'simctl', 'list', 'devicetypes', '--json']))['devicetypes']
    candidates = [(runtime, device) for runtime, entries in devices.items() if '.iOS-' in runtime
                  for device in entries if device.get('isAvailable') and device['name'].startswith('iPhone')]
    if not candidates:
        raise ValueError('No available iPhone simulator runtime is installed')
    runtime, device = sorted(candidates, key=lambda item: tuple(int(p) for p in item[0].split('.iOS-', 1)[1].split('-')), reverse=True)[0]
    device_type = device.get('deviceTypeIdentifier') or next(t['identifier'] for t in types if t['name'] == device['name'])
    udid = subprocess.check_output(['xcrun', 'simctl', 'create', f'KauswaySDK-{os.getpid()}', device_type, runtime], text=True).strip()
    try:
        run('xcrun', 'simctl', 'boot', udid)
        run('xcrun', 'simctl', 'bootstatus', udid, '-b')
        derived = args.work / 'DerivedData'
        project = args.artifact / 'Consumer/KauswaySDKConsumer.xcodeproj'
        run('xcodebuild', 'build-for-testing', '-project', str(project), '-scheme', 'KauswaySDKConsumer',
            '-configuration', 'Debug', '-destination', f'platform=iOS Simulator,id={udid}',
            # Apply to the consumer and SwiftPM dependencies together. Otherwise Xcode
            # can build the tests for both simulator architectures but the package
            # only for the selected device, leaving an unimportable Swift module.
            '-derivedDataPath', str(derived), 'ONLY_ACTIVE_ARCH=YES', 'CODE_SIGNING_ALLOWED=NO')
        plans = list((derived / 'Build/Products').glob('*.xctestrun'))
        if len(plans) != 1:
            raise ValueError('Expected exactly one generated SDK simulator test plan')
        # XCTest owns its runner app. Configure that test-only runner, never a developer's app.
        for path in (derived / 'Build/Products').glob('Debug-iphonesimulator/*-Runner.app/Info.plist'):
            with path.open('rb') as source:
                info = plistlib.load(source)
            info.setdefault('NSAppTransportSecurity', {})['NSAllowsLocalNetworking'] = True
            info['NSLocalNetworkUsageDescription'] = 'Exercise the Kausway SDK against a local test host.'
            with path.open('wb') as destination:
                plistlib.dump(info, destination)
        result = args.work / 'sdk-ios.xcresult'
        run(sys.executable, str(ROOT / 'scripts/apple/test-sdk.py'), '--host', str(args.host), '--encoder', str(args.encoder),
            '--xcresult', str(result), '--xctestrun', str(plans[0]), '--', 'xcodebuild', 'test-without-building',
            '-xctestrun', str(plans[0]), '-destination', f'platform=iOS Simulator,id={udid}',
            '-resultBundlePath', str(result), 'CODE_SIGNING_ALLOWED=NO')
    finally:
        subprocess.run(['xcrun', 'simctl', 'shutdown', udid], check=False)
        subprocess.run(['xcrun', 'simctl', 'delete', udid], check=False)


if __name__ == '__main__':
    main()
