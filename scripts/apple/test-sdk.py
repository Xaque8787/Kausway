#!/usr/bin/env python3
"""Run a Swift/Xcode SDK consumer with a local real-host fixture; reject skipped tests."""
import argparse
import base64
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import plistlib
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
INTEGRATION = runpy.run_path(str(ROOT / 'scripts/ffi/python-integration.py'))
FIXTURE = INTEGRATION['FIXTURE']
sys.path.insert(0, str(ROOT / 'scripts/releases'))
from versions import version


def verify_junit(path):
    root = ET.parse(path).getroot()
    cases = list(root.iter('testcase'))
    aggregate_failure = any(int(suite.get(field, '0')) != 0 for suite in root.iter('testsuite')
                            for field in ['errors', 'failures', 'skipped'])
    if aggregate_failure or len(cases) < 6 or any(list(case.iter(tag)) for case in cases for tag in ['skipped', 'failure', 'error']):
        raise ValueError('Apple SDK acceptance requires all six or more tests to pass without skips')


def verify_xcresult(path):
    report = json.loads(subprocess.check_output(['xcrun', 'xcresulttool', 'get', 'test-results', 'summary', '--path', str(path)]))
    if report.get('passedTests', 0) < 6 or report.get('failedTests') != 0 or report.get('skippedTests') != 0:
        raise ValueError('Simulator acceptance requires all SDK tests to pass without skips')


def set_test_environment(path, values):
    with path.open('rb') as source:
        plan = plistlib.load(source)
    found = 0

    def visit(node):
        nonlocal found
        if isinstance(node, dict):
            if 'TestBundlePath' in node:
                node.setdefault('EnvironmentVariables', {}).update(values)
                found += 1
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(plan)
    if found != 1:
        raise ValueError('Expected exactly one SDK consumer test target in xctestrun')
    with path.open('wb') as destination:
        plistlib.dump(plan, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=Path, required=True)
    parser.add_argument('--encoder', type=Path, required=True)
    result = parser.add_mutually_exclusive_group(required=True)
    result.add_argument('--junit', type=Path)
    result.add_argument('--xcresult', type=Path)
    parser.add_argument('--xctestrun', type=Path, help='Inject fixture environment into an already built simulator test plan')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('Supply the Swift or xcodebuild command after --')
    for path in [args.junit, args.xcresult]:
        if path and path.exists():
            parser.error('Result output already exists; stale results must not qualify a new run')
    with tempfile.TemporaryDirectory(prefix='kausway-apple-tests-') as temporary, ExitStack() as stack:
        directory = Path(temporary)
        invite, _, gateway = stack.enter_context(INTEGRATION['host_fixture'](args.host.resolve(), directory))
        pending = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        pending.bind(('127.0.0.1', 0))
        released = threading.Event()

        class HoldingGateway(FIXTURE['Gateway']):
            def do_GET(self):
                released.wait(10)
                try:
                    self.send_error(404)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        _, holding = stack.enter_context(FIXTURE['server'](HoldingGateway))

        class API(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                try:
                    if self.path == '/settings':
                        data = {'gateway': gateway, 'holding_gateway': holding}
                    elif self.path == '/available-port':
                        with socket.socket() as reserved:
                            reserved.bind(('127.0.0.1', 0))
                            data = {'port': reserved.getsockname()[1]}
                    elif self.path in ['/invite', '/pending-invite']:
                        original = invite()
                        payload = {'link': original['link'], 'port': pending.getsockname()[1] if self.path == '/pending-invite' else None}
                        encoded = subprocess.run([str(args.encoder.resolve())], input=json.dumps(payload),
                                                 capture_output=True, text=True, timeout=10)
                        if encoded.returncode:
                            raise ValueError('Fixture encoder failed')
                        data = json.loads(encoded.stdout)
                        with FIXTURE['Gateway'].guard:
                            FIXTURE['Gateway'].records['/' + data.pop('key')] = base64.b64decode(data.pop('packet'))
                        data['gateway'] = gateway
                    else:
                        self.send_error(404)
                        return
                    raw = json.dumps(data).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception:
                    self.send_error(500, 'Local fixture failed')  # Never print secret-bearing payloads.

        _, api = stack.enter_context(FIXTURE['server'](API))
        environment = {**os.environ, 'KAUSWAY_APPLE_FIXTURE_URL': api,
                       'KAUSWAY_APPLE_EXPECTED_VERSION': version('client')}
        if Path(command[0]).name == 'xcodebuild':
            if not args.xctestrun:
                raise ValueError('Simulator tests require an explicit generated xctestrun plan')
            set_test_environment(args.xctestrun, {key: environment[key] for key in
                                 ['KAUSWAY_APPLE_FIXTURE_URL', 'KAUSWAY_APPLE_EXPECTED_VERSION']})
        try:
            subprocess.run(command, env=environment, cwd=ROOT, check=True)
            if args.junit:
                verify_junit(args.junit)
            else:
                verify_xcresult(args.xcresult)
        finally:
            released.set()
    print('Apple SDK consumer acceptance passed with real local host and zero skipped tests.')


if __name__ == '__main__':
    main()
