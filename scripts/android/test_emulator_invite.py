import base64
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('emulator_invite', Path(__file__).with_name('rewrite-emulator-invite.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def encode(doc):
    return module.PREFIX + base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip('=')


def decode(link):
    payload = link[len(module.PREFIX):]
    return json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))


def invitation(routes):
    return {'v': 1, 'token': 'SECRET-fixture-token', 'expires': 12345,
            'addr': {'id': 'fixture-host', 'addrs': routes}, 'extra': {'preserved': True}}


class EmulatorInvitationTests(unittest.TestCase):
    def test_preserves_every_field_except_routes_and_keeps_actual_listener_port(self):
        original = invitation([{'Ip': '[fd00::1]:4000'}, {'Ip': '10.1.0.4:5000'},
                               {'Ip': '172.17.0.1:5000'}, {'Ip': '10.0.2.2:5000'},
                               {'Relay': 'https://unused.invalid'}])
        expected = copy.deepcopy(original)
        expected['addr']['addrs'] = [{'Ip': '10.1.0.4:5000'}]
        rewritten = decode(module.emulator_invitation(encode(original), '10.1.0.4'))
        self.assertEqual(rewritten, expected)
        self.assertEqual(decode(module.emulator_invitation(encode(rewritten), '10.1.0.4')), expected)

    def test_deduplicates_identical_selected_routes(self):
        original = invitation([{'Ip': '10.1.0.4:5000'}, {'Ip': '10.1.0.4:5000'}])
        rewritten = decode(module.emulator_invitation(encode(original), '10.1.0.4'))
        self.assertEqual(rewritten['addr']['addrs'], [{'Ip': '10.1.0.4:5000'}])

    def test_missing_or_ambiguous_listener_fails_without_fabricating_a_route(self):
        for routes in [[{'Ip': '10.0.2.2:5000'}, {'Ip': '172.17.0.1:5000'}],
                       [{'Ip': '[fd00::1]:5000'}],
                       [{'Ip': '10.1.0.4:4000'}, {'Ip': '10.1.0.4:5000'}]]:
            with self.assertRaisesRegex(ValueError, 'exactly one advertised UDP port') as caught:
                module.emulator_invitation(encode(invitation(routes)), '10.1.0.4')
            self.assertNotIn('SECRET', str(caught.exception))

    def test_rejects_unusable_or_alias_runner_addresses(self):
        for address in ['127.0.0.1', '0.0.0.0', '10.0.2.2', '169.254.1.2',
                        '224.0.0.1', '::1', 'SECRET-invalid-address']:
            with self.assertRaisesRegex(ValueError, 'real runner IPv4') as caught:
                module.emulator_invitation(encode(invitation([])), address)
            self.assertNotIn('SECRET', str(caught.exception))

    def test_rejects_invalid_advertised_ports(self):
        for port in [0, 65536, -1, 'SECRET-invalid-port']:
            with self.assertRaisesRegex(ValueError, 'invalid advertised UDP port') as caught:
                module.emulator_invitation(encode(invitation([{'Ip': f'10.1.0.4:{port}'}])), '10.1.0.4')
            self.assertNotIn('SECRET', str(caught.exception))

    def test_selects_kernel_route_source_and_records_only_interface_and_address(self):
        result = subprocess.CompletedProcess([], 0, json.dumps([
            {'dst': '192.0.2.1', 'dev': 'eth0', 'gateway': '10.1.0.1', 'prefsrc': '10.1.0.4', 'uid': 1000},
        ]), '')
        with patch.object(module.subprocess, 'run', return_value=result) as run:
            self.assertEqual(module.select_runner_route(), {'interface': 'eth0', 'address': '10.1.0.4'})
        run.assert_called_once_with(['ip', '-j', '-4', 'route', 'get', '192.0.2.1'],
                                    text=True, capture_output=True, check=True, timeout=5)

    def test_missing_ambiguous_or_unusable_kernel_route_fails(self):
        for routes in [[], [{'dev': 'eth0'}], [{'prefsrc': '10.1.0.4'}],
                       [{'dev': 'lo', 'prefsrc': '127.0.0.1'}],
                       [{'dev': 'eth0', 'prefsrc': '10.1.0.4'}] * 2]:
            with patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, json.dumps(routes), '')):
                with self.assertRaises(ValueError):
                    module.select_runner_route()

    def test_route_lookup_failure_does_not_fall_back_to_an_alias(self):
        for error in [subprocess.CalledProcessError(2, 'ip'), subprocess.TimeoutExpired('ip', 5)]:
            with patch.object(module.subprocess, 'run', side_effect=error):
                with self.assertRaises(type(error)):
                    module.select_runner_route()
