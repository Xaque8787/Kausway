"""Exercise startup disconnects without retrying or weakening application acceptance."""
import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('emulator_runner', Path(__file__).with_name('run-emulator.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Clock:
    def __init__(self): self.now = 0
    def monotonic(self): return self.now
    def sleep(self, seconds): self.now += seconds


class EmulatorRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.clock = Clock()
        for name in ('monotonic', 'sleep'):
            value = patch.object(module.time, name, getattr(self.clock, name))
            value.start()
            self.addCleanup(value.stop)
        self.runner = module.Runner(5556, self.root / 'diagnostics', stable_seconds=1, setup_timeout=8)

    def test_readiness_requires_all_services_and_resets_stability_on_disconnect(self):
        calls = []
        def adb(arguments, deadline):
            calls.append(tuple(arguments))
            if arguments == ['get-state']:
                # One good sample, an offline observation, then sustained success.
                count = calls.count(('get-state',))
                if count == 2: return 1, '', True
                return 0, 'device', False
            if arguments[-1] == 'sys.boot_completed': return 0, '1', False
            if arguments[-1] == 'android': return 0, 'package:/system/framework/framework-res.apk', False
            return 0, '2.0', False
        with patch.object(self.runner, 'adb', side_effect=adb):
            self.runner.wait_ready(8)
        self.assertEqual(calls.count(('get-state',)), 5)
        self.assertEqual(self.clock.now, 2)
        self.assertTrue(any(call[-1] == 'android' for call in calls))
        self.assertEqual(self.runner.report['events'][-1]['operation'], 'stable_ready')

    def test_boot_property_alone_cannot_start_setup(self):
        def adb(arguments, deadline):
            if arguments == ['get-state']: return 0, 'device', False
            if arguments[-1] == 'sys.boot_completed': return 0, '1', False
            return 1, '', False
        with patch.object(self.runner, 'adb', side_effect=adb):
            with self.assertRaisesRegex(module.StartupError, 'did not remain ready'):
                self.runner.wait_ready(2)
        self.assertFalse(self.runner.report['test_started'])

    def test_transient_animation_write_recovers_and_is_read_back(self):
        calls, failures = [], [True]
        def adb(arguments, deadline):
            calls.append(arguments)
            if failures and arguments[:4] == ['shell', 'settings', 'put', 'global']:
                failures.pop()
                return 255, '', True
            return (0, '0.0', False) if 'get' in arguments else (0, '', False)
        with patch.object(self.runner, 'adb', side_effect=adb), patch.object(self.runner, 'wait_ready') as ready:
            self.runner.configure()
        self.assertEqual(ready.call_count, 2)  # Recovery, then final readiness verification.
        first = ['shell', 'settings', 'put', 'global', module.ANIMATIONS[0], '0.0']
        self.assertEqual(calls.count(first), 2)
        for setting in module.ANIMATIONS:
            self.assertIn(['shell', 'settings', 'get', 'global', setting], calls)
        self.assertFalse(self.runner.report['test_started'])

    def test_permission_error_is_not_retried_and_wrong_readback_is_fatal(self):
        for replies in [[(1, 'Permission denied', False), (0, 'device', False)],
                        [(0, '', False), (0, '', False), (0, '1.0', False)]]:
            with self.subTest(replies=replies), patch.object(self.runner, 'adb', side_effect=replies) as adb, \
                 patch.object(self.runner, 'wait_ready') as wait:
                with self.assertRaisesRegex(module.StartupError, 'failed verification'):
                    self.runner.configure()
                wait.assert_not_called()
                self.assertLessEqual(adb.call_count, 3)

    def test_persistent_startup_disconnect_has_bounded_deadline(self):
        def wait(deadline): self.clock.now = deadline
        with patch.object(self.runner, 'adb', return_value=(255, '', True)), \
             patch.object(self.runner, 'wait_ready', side_effect=wait):
            with self.assertRaisesRegex(module.StartupError, 'setup deadline expired'):
                self.runner.configure()
        self.assertEqual(self.clock.now, 8)
        self.assertFalse(self.runner.report['test_started'])

    def test_adb_classifies_transport_only_and_never_persists_raw_output(self):
        for code, message, expected in [(255, '', True), (1, "adb: device 'emulator-5556' not found", True),
                                        (1, 'adb: device offline', True), (1, 'Permission denied', False)]:
            with self.subTest(message=message), patch.object(module.subprocess, 'run', return_value=
                    subprocess.CompletedProcess([], code, '', message)):
                self.assertEqual(self.runner.adb(['get-state'], 10)[2], expected)
        with patch.object(module.subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 5)):
            self.assertEqual(self.runner.adb(['get-state'], 10), (None, '', True))
        self.runner.record('fixed_stage', exit_code=255)
        report = (self.runner.directory / 'startup.json').read_text()
        self.assertNotIn('Permission denied', report)

    def test_emulator_crash_stops_readiness_immediately(self):
        self.runner.process = Mock()
        self.runner.process.poll.return_value = 139
        self.runner.process.returncode = 139
        with patch.object(module.subprocess, 'run') as run:
            with self.assertRaisesRegex(module.StartupError, 'Emulator exited'):
                self.runner.wait_ready(600)
            run.assert_not_called()

    def test_acceptance_failure_is_returned_once_without_setup_recovery(self):
        with patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 37)) as run, \
             patch.object(self.runner, 'wait_ready') as ready:
            self.assertEqual(self.runner.test('companion-tv'), 37)
        self.assertEqual(run.call_count, 1)
        ready.assert_not_called()
        self.assertEqual(run.call_args.args[0], ['bash', str(module.ROOT / 'scripts/android/emulator-e2e.sh'),
                                                 'companion-tv', '--network-prepared'])
        self.assertEqual(run.call_args.kwargs['env']['ANDROID_SERIAL'], 'emulator-5556')
        self.assertNotIn('kauswayInvite', (self.runner.directory / 'startup.json').read_text())

    def test_existing_emulator_or_port_prevents_launch(self):
        for registered in (True, False):
            result = subprocess.CompletedProcess([], 0, 'emulator-5554\toffline\n' if registered else 'List of devices attached\n', '')
            with patch.object(module.subprocess, 'run', return_value=result), \
                 patch.object(module.socket, 'create_connection', return_value=Mock(__enter__=Mock(), __exit__=Mock(return_value=False))):
                with self.assertRaises(module.StartupError):
                    module.require_free(5556)

    def test_cleanup_forces_only_owned_group_when_adb_is_unavailable(self):
        process = self.runner.process = Mock(pid=12345, returncode=-15)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired([], 10), -15, -15, -15]
        waiter = Mock()
        with patch.object(module.subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 5)), \
             patch.object(module.os, 'killpg') as kill, \
             patch.object(module.importlib.util, 'spec_from_file_location') as spec, \
             patch.object(module.importlib.util, 'module_from_spec', return_value=waiter):
            spec.return_value.loader.exec_module.return_value = None
            self.runner.stop()
        self.assertEqual([call.args[0] for call in kill.call_args_list], [12345, 12345])
        waiter.wait_for_exit.assert_called_once_with(5556, 30)

    def test_execute_preserves_test_exit_and_freezes_only_startup_log(self):
        args = argparse.Namespace(port=5556, api_level=36, target='android-tv', profile='tv_1080p',
                                  avd_name='companion-tv', mode='companion-tv', boot_timeout=600)
        def popen(*arguments, **options):
            options['stdout'].write(b'emulator startup\n')
            options['stdout'].flush()
            return Mock(**{'poll.return_value': None})
        for test_exit, startup_failure, expected in [(37, None, 37), (0, None, 1),
                                                    (None, module.StartupError('ADB never stabilized'), 1)]:
            def tests(self, mode):
                self.report.update(test_started=True, test_exit_code=test_exit)
                return test_exit
            with self.subTest(test_exit=test_exit), contextlib.redirect_stdout(io.StringIO()), \
                 contextlib.redirect_stderr(io.StringIO()), patch.object(module, 'ROOT', self.root), \
                 patch.object(module, 'require_free'), \
                 patch.dict(module.os.environ, {'ANDROID_HOME': '/sdk'}), \
                 patch.object(module, 'create_avd') as create, patch.object(module.network, 'wait_for_network'), \
                 patch.object(module.subprocess, 'Popen', side_effect=popen) as launch, \
                 patch.object(module.Runner, 'wait_ready'), \
                 patch.object(module.Runner, 'configure', side_effect=startup_failure), \
                 patch.object(module.Runner, 'test', autospec=True, side_effect=tests) as acceptance, \
                 patch.object(module.Runner, 'stop', side_effect=RuntimeError('cleanup also failed')):
                self.assertEqual(module.execute(args), expected)
                self.assertEqual(acceptance.call_count, 0 if startup_failure else 1)
            directory = self.root / 'dist/android-emulator-diagnostics/companion-tv/attempt-1'
            self.assertEqual((directory / 'emulator-startup.log').read_text(), 'emulator startup\n')
            report = json.loads((directory / 'startup.json').read_text())
            self.assertEqual(report['exit_code'], expected)
            self.assertEqual(report['test_started'], startup_failure is None)
            self.assertTrue(launch.call_args.kwargs['start_new_session'])
            self.assertEqual(launch.call_args.kwargs['env']['ANDROID_AVD_HOME'], str(create.call_args.args[1]))

    def test_only_network_timeout_with_clean_teardown_can_replace_a_boot(self):
        timeout = module.network.NetworkTimeout('eth0 down')
        args = argparse.Namespace(port=5554, api_level=35, target='default', profile='pixel_2',
                                  avd_name='test', mode='all', boot_timeout=600)
        for outcomes, cleanup_error, test_exit, expected in [
            ([None], None, 0, 0),
            ([None], None, 1, 1),
            ([timeout, None], None, 37, 37),
            ([timeout, None], None, 0, 0),
            ([timeout, timeout], None, None, 1),
            ([timeout], RuntimeError('ports occupied'), None, 1),
            ([module.network.NetworkSetupError('permission denied')], None, None, 1),
        ]:
            calls = []
            def stop():
                calls.append('stop')
                if cleanup_error:
                    raise cleanup_error
            def prepared(*args, **kwargs):
                calls.append('network')
                self.assertEqual(kwargs['serial'], 'emulator-5554')
                self.assertTrue(kwargs['disable_wifi'])
                failure = outcomes[calls.count('network') - 1]
                if failure:
                    raise failure
            def acceptance(*args, **kwargs):
                calls.append('acceptance')
                return subprocess.CompletedProcess([], test_exit)

            with self.subTest(outcomes=outcomes, test_exit=test_exit), contextlib.redirect_stdout(io.StringIO()) as out, \
                 contextlib.redirect_stderr(io.StringIO()), patch.object(module, 'ROOT', self.root), \
                 patch.dict(module.os.environ, {'ANDROID_HOME': '/sdk', 'KAUSWAY_EMULATOR_INTERFACE': 'eth0'}), \
                 patch.object(module, 'require_free', side_effect=lambda port: calls.append('preflight')), \
                 patch.object(module, 'create_avd') as create, patch.object(module.Runner, 'wait_ready'), \
                 patch.object(module.subprocess, 'Popen', return_value=Mock(**{'poll.return_value': None})), \
                 patch.object(module.Runner, 'configure'), patch.object(module.Runner, 'stop', side_effect=stop), \
                 patch.object(module.network, 'wait_for_network', side_effect=prepared), \
                 patch.object(module.subprocess, 'run', side_effect=acceptance):
                self.assertEqual(module.execute(args), expected)
                self.assertEqual(calls, ['preflight', 'network', 'stop'] * (len(outcomes) - 1)
                                 + ['preflight', 'network'] + ([] if test_exit is None else ['acceptance']) + ['stop'])
                self.assertEqual(len({c.args[1] for c in create.call_args_list}), len(outcomes))
                self.assertEqual('::warning::' in out.getvalue(), len(outcomes) == 2)
                for index, failure in enumerate(outcomes, 1):
                    report = self.root / f'dist/android-emulator-diagnostics/all/attempt-{index}/startup.json'
                    self.assertEqual(json.loads(report.read_text())['test_started'], failure is None)

    def test_fresh_avd_home_is_created_before_avdmanager_and_data_path_is_explicit(self):
        args = argparse.Namespace(api_level=35, target='default', profile='pixel_2', avd_name='test')
        home = self.root / 'missing-parent/avd'
        self.assertFalse(home.exists())
        environment = {'ANDROID_AVD_HOME': str(home)}
        def avdmanager(command, **options):
            # Model the real SDK contract: a missing AVD home would be ignored.
            self.assertTrue(home.is_dir())
            self.assertEqual(options['env']['ANDROID_AVD_HOME'], str(home))
            data = Path(command[command.index('--path') + 1])
            self.assertEqual(data, home / 'test.avd')
            self.assertEqual(command[command.index('--package') + 1], 'system-images;android-35;default;x86_64')
            data.mkdir()
            (data / 'config.ini').write_text('hw.cpu.ncore=1\n')
            (home / 'test.ini').write_text(f'path={data}\n')
            return subprocess.CompletedProcess(command, 0)
        with patch.object(module.subprocess, 'run', side_effect=avdmanager) as run:
            module.create_avd(args, home, environment)
        run.assert_called_once()
        self.assertIn('hw.cpu.ncore=2\n', (home / 'test.avd/config.ini').read_text())

    def test_successful_avdmanager_without_config_or_registration_fails_before_boot(self):
        args = argparse.Namespace(api_level=36, target='android-tv', profile='tv_1080p', avd_name='test')
        home = self.root / 'avd'
        for create_config in (False, True):
            with self.subTest(create_config=create_config):
                if create_config:
                    (home / 'test.avd').mkdir()
                    (home / 'test.avd/config.ini').write_text('fixture')
                with patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
                    with self.assertRaisesRegex(module.StartupError, 'configuration and registration'):
                        module.create_avd(args, home, {'ANDROID_AVD_HOME': str(home)})


if __name__ == '__main__':
    unittest.main()
