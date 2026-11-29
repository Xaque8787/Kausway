import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('emulator_exit', Path(__file__).with_name('wait-emulator-exit.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class EmulatorExitTests(unittest.TestCase):
    def test_waits_for_offline_transport_and_both_emulator_ports_to_disappear(self):
        offline = subprocess.CompletedProcess([], 0, 'List of devices attached\nemulator-5554\toffline\n', '')
        gone = subprocess.CompletedProcess([], 0, 'List of devices attached\n', '')
        with patch.object(module.time, 'monotonic', return_value=0), \
             patch.object(module.time, 'sleep') as sleep, \
             patch.object(module.subprocess, 'run', side_effect=[offline, gone, gone, gone]) as query, \
             patch.object(module, 'port_released', side_effect=[True, True, False, True, True, False, True, True]):
            module.wait_for_exit(5554, 10)
        self.assertEqual(query.call_count, 4)
        self.assertEqual(sleep.call_count, 3)

    def test_failed_adb_query_does_not_count_as_emulator_shutdown(self):
        failure = subprocess.CompletedProcess([], 1, '', 'ADB unavailable')
        with patch.object(module.time, 'monotonic', side_effect=[0, 0, 0, 2]), \
             patch.object(module.time, 'sleep'), \
             patch.object(module.subprocess, 'run', return_value=failure), \
             patch.object(module, 'port_released', return_value=True):
            with self.assertRaisesRegex(RuntimeError, 'did not finish shutting down: ADB exit=1'):
                module.wait_for_exit(5554, 1)

    def test_adb_timeout_blocks_handoff(self):
        with patch.object(module.time, 'monotonic', side_effect=[0, 0, 0, 2]), \
             patch.object(module.time, 'sleep'), \
             patch.object(module.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['adb', 'devices'], 3)):
            with self.assertRaisesRegex(RuntimeError, 'ADB device query timed out'):
                module.wait_for_exit(5554, 1)

    def test_inconclusive_port_probe_does_not_count_as_released(self):
        with patch.object(module.socket, 'create_connection', side_effect=TimeoutError):
            self.assertFalse(module.port_released(5554))


if __name__ == '__main__':
    unittest.main()
