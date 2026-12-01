import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('emulator_network', Path(__file__).with_name('wait-emulator-network.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class EmulatorNetworkTests(unittest.TestCase):
    def run_readiness(self, responses, interface='eth0'):
        self.clock = 0.0
        self.observations = []
        pending = iter(responses)
        last = ''

        def query(command, **kwargs):
            nonlocal last
            self.assertEqual(command[-2:], ['dev', interface])
            last = next(pending, last)
            self.observations.append(self.clock)
            if isinstance(last, Exception):
                raise last
            return subprocess.CompletedProcess(command, 0, last, '')

        def sleep(seconds):
            self.clock += seconds

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'network.json'
            with patch.object(module.time, 'monotonic', side_effect=lambda: self.clock), \
                 patch.object(module.time, 'sleep', side_effect=sleep), \
                 patch.object(module.subprocess, 'run', side_effect=query), \
                 patch('builtins.print'):
                try:
                    module.wait_for_network(output, interface)
                    error = None
                except SystemExit as caught:
                    error = caught
            return json.loads(output.read_text()), error

    def test_waits_for_stable_address_after_address_change_and_query_failure(self):
        state, error = self.run_readiness([
            'inet 10.0.2.15/24', 'inet 10.0.2.16/24',
            subprocess.TimeoutExpired('adb', 3), 'inet 10.0.2.15/24',
        ])
        self.assertIsNone(error)
        self.assertTrue(state['ready'])
        self.assertEqual(state['interface'], 'eth0')
        self.assertEqual(state['observed_stable_seconds'], 3)
        self.assertGreaterEqual(self.clock, 4.5)

    def test_transient_address_does_not_qualify_and_failure_retains_diagnostics(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24', 'Cannot find device eth0'])
        self.assertIsNotNone(error)
        self.assertIn('no stable usable IPv4', str(error))
        self.assertFalse(state['ready'])
        self.assertEqual(state['addresses'], 'Cannot find device eth0')
        self.assertEqual(state['observed_stable_seconds'], 0)

    def test_accepts_wifi_and_ethernet_addresses_without_requiring_public_internet(self):
        for addresses in ['2: wlan0: <UP>\n    inet 10.0.2.16/24 brd 10.0.2.255 scope global wlan0',
                          '3: eth0: <UP>\n    inet 10.0.2.15/24 scope global eth0']:
            self.assertTrue(module.usable_ipv4_address(addresses))

    def test_rejects_missing_unusable_or_loopback_only_addresses(self):
        for addresses in ['', 'request send failed: Permission denied',
                          '1: lo: <UP>\n    inet 127.0.0.1/8 scope host lo',
                          'inet 0.0.0.0/32', 'inet 169.254.1.2/16',
                          'inet6 fe80::1/64', 'inet bad-ip']:
            self.assertFalse(module.usable_ipv4_address(addresses))
