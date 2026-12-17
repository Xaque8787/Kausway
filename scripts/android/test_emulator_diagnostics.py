"""Bound diagnostic collection so it cannot save packet payloads or arbitrary environment secrets."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import signal
import tempfile
import threading
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('emulator_diagnostics', Path(__file__).with_name('emulator-diagnostics.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class DiagnosticsTests(unittest.TestCase):
    def test_packet_filter_uses_only_validated_host_udp_ports_and_never_payload_output(self):
        command = module.packet_command([49000, 40000, 49000])
        self.assertEqual(command[-1], 'udp and (port 40000 or port 49000)')
        self.assertIn('-q', command)
        self.assertIn('-nn', command)
        for flag in ['-A', '-X', '-XX', '-x', '-w', '-v', '-vv']:
            self.assertNotIn(flag, command)
        for ports in [[], [0], [65536], ['40000 or tcp'], [-1], [True]]:
            with self.assertRaises(ValueError):
                module.packet_command(ports)

    def test_endpoint_ports_ignore_non_ip_routes_and_handle_ipv6(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'endpoint.json'
            path.write_text(json.dumps({'id': 'PUBLIC-ID', 'addrs': [
                {'Ip': '10.1.0.1:1234'}, {'Ip': '[::1]:5678'}, {'Relay': 'https://relay.invalid'},
            ]}))
            self.assertEqual(module.endpoint_ports(path), [1234, 5678])
            path.write_text(json.dumps({'addrs': [{'Ip': '127.0.0.1:0'}]}))
            with self.assertRaises(ValueError):
                module.endpoint_ports(path)

    def test_packet_records_keep_only_headers_even_if_tool_outputs_other_text(self):
        line = ('2026-12-01 00:00:00.123456 eth0 In IP 10.0.2.15.50000 > 10.1.0.5.40000: '
                'UDP, length 1200 SECRET kausway://invite/SECRET http://127.0.0.1:9/SECRET/')
        record = module.packet_record(line)
        self.assertEqual(record['source_ip'], '10.0.2.15')
        self.assertEqual(record['destination_port'], 40000)
        self.assertEqual(record['udp_payload_bytes'], 1200)
        self.assertNotIn('SECRET', json.dumps(record))
        self.assertNotIn('://', json.dumps(record))
        record = module.packet_record('00:00:00 IP6 ::1.1234 > fe80::1.5678: UDP, length 48')
        self.assertEqual(record['source_ip'], '::1')
        for line in ['SECRET', 'IP bogus.1 > 127.0.0.1.2: UDP, length 12',
                     'IP 127.0.0.1.0 > 127.0.0.1.2: UDP, length 12',
                     'IP 127.0.0.1.1 > 127.0.0.1.2: TCP, length 12']:
            self.assertIsNone(module.packet_record(line))

    def test_logcat_is_restricted_to_explicit_fixture_tags(self):
        command = module.logcat_command()
        self.assertIn('KauswayNative:I', command)
        self.assertIn('KauswayFixture:I', command)
        self.assertEqual(command[-1], '*:S')
        self.assertNotIn('*:V', command)

    def test_environment_never_dumps_credentials_or_process_arguments(self):
        with patch.dict(os.environ, {'GITHUB_SHA': 'a' * 40, 'GH_TOKEN': 'SECRET',
                                      'KAUSWAY_INVITE': 'kausway://invite/SECRET'}, clear=True), \
             patch.object(module, 'command_result', return_value={'output': 'fixture-version'}):
            result = module.environment(Path('/nonexistent-host'))
        self.assertEqual(result['ci'], {'GITHUB_SHA': 'a' * 40})
        self.assertNotIn('SECRET', json.dumps(result))

    def test_collection_records_unavailable_tools_and_command_failures(self):
        with patch.object(module.subprocess, 'run', side_effect=FileNotFoundError()):
            self.assertEqual(module.command_result(['missing']), {'unavailable': 'FileNotFoundError'})
        with patch.object(module.subprocess, 'run', side_effect=subprocess.TimeoutExpired('adb', 4)):
            self.assertEqual(module.command_result(['adb']), {'unavailable': 'TimeoutExpired'})

    def test_observer_streams_only_packet_metadata_and_stops_its_children(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binaries = root / 'bin'
            binaries.mkdir()
            for name in ['adb', 'tcpdump']:
                path = binaries / name
                path.write_text('#!/usr/bin/env python3\nimport time\n'
                                'print("2026-12-01 00:00:00.123 IP 127.0.0.1.1234 > 10.0.2.15.5678: UDP, length 1200 SECRET", flush=True)\n'
                                'time.sleep(60)\n')
                path.chmod(0o755)
            endpoint = root / 'endpoint.json'
            endpoint.write_text('{"addrs": [{"Ip": "127.0.0.1:1234"}]}')
            directory = root / 'diagnostics'
            arguments = ['emulator-diagnostics.py', '--directory', str(directory), '--endpoint', str(endpoint),
                         '--host', '/unused', '--ready', str(root / 'ready.json')]
            callbacks = {}
            timer = threading.Timer(0.75, lambda: callbacks[signal.SIGTERM]())
            with patch.object(module.os, 'geteuid', return_value=0), \
                 patch.dict(os.environ, {'PATH': str(binaries) + os.pathsep + os.environ['PATH']}), \
                 patch.object(module.signal, 'signal', side_effect=lambda sig, callback: callbacks.update({sig: callback})), \
                 patch.object(module, 'environment', return_value={'fixture': True}), \
                 patch('sys.argv', arguments):
                timer.start()
                try:
                    module.main()
                finally:
                    timer.cancel()
            records = (directory / 'host-udp-metadata.jsonl').read_text()
            self.assertIn('udp_payload_bytes', records)
            self.assertNotIn('SECRET', records)
            status = json.loads((directory / 'observer-status.json').read_text())
            for name in ['native-events', 'host-udp-metadata']:
                self.assertIsInstance(status[name]['exit_code'], int)

    def test_fixture_keeps_failed_gradle_status_when_collecting_diagnostics(self):
        # Run the actual shell fixture against local stand-ins, without an emulator
        # or network sockets. Its EXIT trap must preserve a failing required test.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scripts = root / 'scripts/android'
            scripts.mkdir(parents=True)
            (root / 'scripts/ci').mkdir()
            sdk = root / 'sdks/android'
            sdk.mkdir(parents=True)
            binary = root / 'target/debug/kausway-host'
            binary.parent.mkdir(parents=True)
            shim = root / 'bin'
            shim.mkdir()
            (scripts / 'emulator-e2e.sh').write_bytes(Path(__file__).with_name('emulator-e2e.sh').read_bytes())
            writer = ('import sys,json,time\nfrom pathlib import Path\n'
                      'args=sys.argv\n'
                      'if "--output" in args: Path(args[args.index("--output")+1]).write_text("{}")\n'
                      'if "--ready" in args: Path(args[args.index("--ready")+1]).write_text(json.dumps({"port":1234}))\n'
                      'if "--data-dir" in args:\n'
                      ' p=Path(args[args.index("--data-dir")+1]);p.mkdir(exist_ok=True);'
                      '(p/"endpoint-addr.json").write_text(json.dumps({"addrs":[{"Ip":"10.1.0.4:1234"},{"Ip":"172.17.0.1:1234"}]}))\n'
                      'if "invite" in args:\n'
                      ' import base64\n'
                      ' doc={"v":1,"token":"fixture-token","addr":{"id":"fixture-host","addrs":[{"Ip":"10.1.0.4:1234"},{"Ip":"172.17.0.1:1234"}]}}\n'
                      ' print("kausway://invite/"+base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip("="));sys.exit(0)\n'
                      'if "--ready" in args or "serve" in args or "--directory" in args: time.sleep(60)\n')
            for name in ['wait-emulator-network.py', 'emulator-udp-probe.py', 'emulator-diagnostics.py']:
                (scripts / name).write_text(writer)
            (scripts / 'rewrite-emulator-invite.py').write_bytes(Path(__file__).with_name('rewrite-emulator-invite.py').read_bytes())
            (root / 'scripts/ci/range-origin.py').write_text('import time\ntime.sleep(60)\n')
            binary.write_text('#!/usr/bin/env python3\n' + writer)
            binary.chmod(0o755)
            adb = shim / 'adb'
            adb.write_text('#!/bin/sh\nexit 0\n')
            adb.chmod(0o755)
            ip = shim / 'ip'
            ip.write_text('#!/bin/sh\nprintf \'[{"dev":"eth0","prefsrc":"10.1.0.4"}]\\n\'\n')
            ip.chmod(0o755)
            gradle = sdk / 'gradlew'
            gradle.write_text('#!/usr/bin/env python3\nimport sys,json,base64\n'
                              'invite=next(arg.split("=",1)[1] for arg in sys.argv if "kauswayInvite=" in arg)\n'
                              'payload=invite.split("/invite/",1)[1]\n'
                              'doc=json.loads(base64.urlsafe_b64decode(payload+"="*(-len(payload)%4)))\n'
                              'assert doc["addr"]["addrs"]==[{"Ip":"10.1.0.4:1234"}]\n'
                              'assert doc["token"]=="fixture-token"\n'
                              'assert "-Pandroid.testInstrumentationRunnerArguments.kauswayUdpProbe=10.1.0.4:1234" in sys.argv\n'
                              'sys.exit(37)\n')
            gradle.chmod(0o755)
            env = {**os.environ, 'CARGO_TARGET_DIR': str(root / 'target'),
                   'PATH': str(shim) + os.pathsep + os.environ['PATH'], 'KAUSWAY_ANDROID_DIAGNOSTICS': '1'}
            result = subprocess.run(['bash', str(scripts / 'emulator-e2e.sh')], env=env,
                                    text=True, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 37, result.stdout + result.stderr)
            diagnostics = root / 'dist/android-emulator-diagnostics/all'
            self.assertTrue((diagnostics / 'network-readiness.json').is_file())
            # A prepared CI boot must never run network preparation a second
            # time or mix test output with the failed first boot's diagnostics.
            (scripts / 'wait-emulator-network.py').write_text('raise SystemExit(99)\n')
            result = subprocess.run(['bash', str(scripts / 'emulator-e2e.sh'), 'all', '--network-prepared'],
                                    env=env, text=True, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 37, result.stdout + result.stderr)
            self.assertTrue((diagnostics / 'acceptance/host-routes.json').is_file())


if __name__ == '__main__':
    unittest.main()
