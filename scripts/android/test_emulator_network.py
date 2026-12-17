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


def connectivity_dump(network=101, interface='eth0', route=True):
    # Also include a historical Wi-Fi record: it must never satisfy readiness.
    default = '0.0.0.0/0 -> 10.0.2.2 ' + interface if route else '10.0.2.0/24 -> 0.0.0.0 ' + interface
    return (f'Active default network: {network}\n\nCurrent Networks:\n'
            f'  NetworkAgentInfo{{network{{{network}}} handle{{123}} lp{{{{InterfaceName: {interface} '
            f'LinkAddresses: [ 10.0.2.15/24 ] Routes: [ {default} ]}}}} nc{{CELLULAR}}}}\n'
            'Network Requests:\n  SECRET-SSID SECRET-SUBSCRIBER\n'
            'Network history:\n  NetworkAgentInfo{network{999} lp{{InterfaceName: wlan0}}}\n')


class EmulatorNetworkTests(unittest.TestCase):
    def run_readiness(self, responses, interface='eth0', networks=None, wifi=None, disable_wifi=False,
                      setup_code=0, setup_text='', services=None, reconcile_after=None, serial=None,
                      telephony=True, link_result=0, service_delayed=False):
        self.clock = 0.0
        self.observations = []
        pending = iter(responses)
        last = ''
        pending_networks = iter(networks or [connectivity_dump()])
        last_network = connectivity_dump()
        pending_wifi = iter(wifi or ['0'])
        last_wifi = '0'
        pending_services = iter(services if services is not None else
                                [('Wifi is disabled' if value == '0' else 'Wifi is enabled') for value in (wifi or ['0'])])
        last_service = 'Wifi is disabled'
        self.commands = []

        def query(command, **kwargs):
            nonlocal last, last_network, last_wifi, last_service
            self.commands.append(command)
            if serial:
                self.assertEqual(command[:4], ['adb', '-s', serial, 'shell'])
                if command[4:6] == ['pm', 'has-feature']:
                    return subprocess.CompletedProcess(command, int(not telephony), str(telephony).lower(), '')
                if command[4:6] == ['svc', 'data']:
                    self.assertTrue(telephony)
                    if service_delayed and self.commands.count(command) == 1:
                        return subprocess.CompletedProcess(command, 20, '', "cmd: Can't find service: phone")
                    return subprocess.CompletedProcess(command, 0, '', '')
                if command[4:7] == ['ip', 'link', 'set']:
                    return subprocess.CompletedProcess(command, link_result, '',
                        'Permission denied SECRET' if link_result else '')
            if command[-3:] == ['svc', 'wifi', 'disable']:
                return subprocess.CompletedProcess(command, setup_code, setup_text, '')
            if command[-2:] == ['dumpsys', 'connectivity']:
                last_network = next(pending_networks, last_network)
                response = last_network
                if reconcile_after is not None:
                    count = sum(cmd[-3:] == ['svc', 'wifi', 'disable'] for cmd in self.commands)
                    response = connectivity_dump(interface='eth0' if count >= reconcile_after else 'wlan0')
            elif command[-4:] == ['settings', 'get', 'global', 'wifi_on']:
                last_wifi = next(pending_wifi, last_wifi)
                response = last_wifi
            elif command[-3:] == ['cmd', 'wifi', 'status']:
                last_service = next(pending_services, last_service)
                response = last_service
                if reconcile_after is not None:
                    count = sum(cmd[-3:] == ['svc', 'wifi', 'disable'] for cmd in self.commands)
                    response = 'Wifi is disabled' if count >= reconcile_after else 'Wifi is enabled'
            else:
                if interface:
                    self.assertEqual(command[-2:], ['dev', interface])
                last = next(pending, last)
                self.observations.append(self.clock)
                response = last
            if isinstance(response, Exception):
                raise response
            if isinstance(response, subprocess.CompletedProcess):
                return response
            return subprocess.CompletedProcess(command, 0, response, '')

        def sleep(seconds):
            self.clock += seconds

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'network.json'
            with patch.object(module.time, 'monotonic', side_effect=lambda: self.clock), \
                 patch.object(module.time, 'sleep', side_effect=sleep), \
                 patch.object(module.subprocess, 'run', side_effect=query), \
                 patch('builtins.print'):
                try:
                    module.wait_for_network(output, interface, disable_wifi=disable_wifi, serial=serial)
                    error = None
                except module.NetworkSetupError as caught:
                    error = caught
            if serial:
                self.actions = json.loads((output.parent / 'network-recovery.json').read_text())
            return json.loads(output.read_text()), error

    # Reduced phone snapshots from run 49379287218, attempts 3 and 4.
    down = '15: eth0: <BROADCAST,MULTICAST> mtu 1500 qdisc noop state DOWN group default qlen 1000'
    up = ('15: eth0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP group default\n'
          '    inet 10.0.2.15/24 brd 10.0.2.255 scope global eth0')
    wifi_default = connectivity_dump(100, 'wlan0')

    def test_ci_handoff_to_ethernet_is_stable_without_recovery(self):
        state, error = self.run_readiness([self.down, self.down, self.up], serial='emulator-5554',
            disable_wifi=True, networks=[self.wifi_default, connectivity_dump(101)])
        self.assertIsNone(error)
        self.assertFalse(state['recovery_attempted'])
        self.assertEqual(state['setup_history'][0]['default_network']['interface'], 'wlan0')
        self.assertEqual(state['setup_history'][-1]['ipv4'], ['10.0.2.15'])
        self.assertTrue(state['setup_history'][-1]['link']['carrier'])
        self.assertEqual(state['observed_stable_seconds'], 3)
        commands = [c[4:] for c in self.commands if c[4] == 'svc']
        self.assertEqual(commands, [['svc', 'data', 'enable'], ['svc', 'wifi', 'disable']])

    def test_ci_no_default_after_wifi_disabled_has_one_recovery_and_a_hard_deadline(self):
        state, error = self.run_readiness([self.down], serial='emulator-5554', disable_wifi=True,
                                         networks=[self.wifi_default, 'Active default network: none'])
        self.assertIsInstance(error, module.NetworkTimeout)
        self.assertEqual(self.clock, 60)
        self.assertEqual(state['blocked_by'], 'eth0 administratively down')
        self.assertEqual(len(state['wifi_disable_attempts']), 1)
        self.assertFalse(state['ready'])
        self.assertEqual([a['operation'] for a in self.actions],
                         ['initial', 'prepare_data_enable', 'recover_data_disable', 'recover_data_enable'])

    def test_ci_late_data_recovery_must_still_pass_stability_check(self):
        state, error = self.run_readiness([self.down] * 71 + [self.up], serial='emulator-5554',
            disable_wifi=True, service_delayed=True, networks=[''] * 70 + [connectivity_dump()])
        self.assertIsNone(error)
        self.assertTrue(state['recovery_attempted'])
        self.assertEqual(self.clock, 38)
        self.assertEqual(self.actions[1]['errors'], ['service_unavailable'])
        self.assertEqual([a['operation'] for a in self.actions],
                         ['initial', 'prepare_data_enable', 'recover_data_enable'])

    def test_tv_link_request_is_optional_but_readiness_is_mandatory(self):
        for link_result, last in [(0, self.down), (1, self.up)]:
            with self.subTest(link_result=link_result):
                state, error = self.run_readiness([self.down, last], serial='emulator-5556',
                    disable_wifi=True, telephony=False, link_result=link_result)
                self.assertEqual(state['ready'], last == self.up)
                self.assertEqual(error is None, state['ready'])
                self.assertEqual(self.actions[1]['operation'], 'prepare_link_up')
                self.assertEqual(self.actions[1]['exit_code'], link_result)
                self.assertNotIn('SECRET', str(self.actions))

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

    def test_requires_active_interface_not_merely_an_address_on_eth0(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], networks=[connectivity_dump(interface='wlan0')])
        self.assertIsNotNone(error)
        self.assertFalse(state['ready'])
        self.assertEqual(state['default_network']['interface'], 'wlan0')
        self.assertNotIn('SECRET', json.dumps(state))

    def test_requires_default_route_and_recovers_after_network_switch(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], networks=[
            connectivity_dump(route=False), connectivity_dump(interface='wlan0'), connectivity_dump()])
        self.assertIsNone(error)
        self.assertEqual(self.clock, 4)
        self.assertTrue(state['default_network']['ipv4_default_route'])

    def test_network_identity_change_restarts_stability_period(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], networks=[
            connectivity_dump(), connectivity_dump(network=102)])
        self.assertIsNone(error)
        self.assertEqual(self.clock, 3.5)
        self.assertEqual(state['default_network']['id'], 102)

    def test_disables_wifi_and_waits_for_disabled_state(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], wifi=['1', '0'], disable_wifi=True)
        self.assertIsNone(error)
        self.assertTrue(state['wifi_disabled'])
        self.assertEqual(self.clock, 3.5)
        self.assertEqual(self.commands[0], ['adb', '-e', 'shell', 'svc', 'wifi', 'disable'])

    def test_failed_wifi_command_or_wifi_still_enabled_cannot_pass(self):
        for options in [dict(setup_code=1), dict(wifi=['1'])]:
            state, error = self.run_readiness(['inet 10.0.2.15/24'], disable_wifi=True, **options)
            self.assertIsNotNone(error)
            self.assertFalse(state['ready'])

    def test_missing_failed_or_unparseable_connectivity_cannot_pass(self):
        for response in ['', 'Active default network: none', 'Permission denied',
                         connectivity_dump().replace('network{101}', 'network{102}'),
                         subprocess.CompletedProcess([], 1, connectivity_dump(), ''),
                         subprocess.TimeoutExpired('adb', 3)]:
            state, error = self.run_readiness(['inet 10.0.2.15/24'], networks=[response])
            self.assertIsNotNone(error)
            self.assertFalse(state['ready'])

    def test_local_default_does_not_change_wifi_or_require_connectivity_dump(self):
        state, error = self.run_readiness(['inet 10.0.2.16/24'], interface=None)
        self.assertIsNone(error)
        self.assertTrue(state['ready'])
        self.assertTrue(all('dumpsys' not in cmd and 'svc' not in cmd for cmd in self.commands))

    def test_connectivity_parser_does_not_use_history_or_unrelated_interfaces(self):
        self.assertIsNone(module.default_network('Active default network: 999\n' + connectivity_dump().split('\n', 1)[1]))
        self.assertIsNone(module.default_network('Active default network: 101\nNetwork history:\n' +
                                                '  NetworkAgentInfo{network{101} lp{{InterfaceName: eth0}}}'))

    def test_successful_shell_exit_does_not_mean_wifi_disabled_and_setup_is_reconciled(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], disable_wifi=True, reconcile_after=2)
        self.assertIsNone(error)
        self.assertTrue(state['ready'])
        self.assertEqual(len(state['wifi_disable_attempts']), 2)
        self.assertGreaterEqual(state['wifi_disable_attempts'][1]['elapsed_ms'], 5000)
        self.assertEqual(state['setup_history'][0]['wifi_service']['state'], 'enabled')
        self.assertEqual(state['setup_history'][-1]['wifi_service']['state'], 'disabled')
        self.assertEqual(state['default_network']['interface'], 'eth0')

    def test_persistent_enabled_state_fails_with_command_and_state_history(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], disable_wifi=True,
                                          networks=[connectivity_dump(interface='wlan0')], wifi=['1'])
        self.assertIsNotNone(error)
        self.assertFalse(state['ready'])
        self.assertLessEqual(self.clock, 30)
        self.assertEqual(len(state['wifi_disable_attempts']), 6)
        self.assertTrue(all(a['exit_code'] == 0 for a in state['wifi_disable_attempts']))
        self.assertEqual(state['setup_history'][-1]['wifi_setting']['value'], '1')
        self.assertEqual(state['setup_history'][-1]['wifi_service']['state'], 'enabled')
        self.assertLessEqual(len(state['setup_history']), 60)

    def test_wifi_service_and_persisted_state_must_both_confirm_disabled(self):
        for setting, service, expected in [('0', 'Wifi is enabled', False),
                                           ('1', 'Wifi is disabled', False),
                                           ('0', 'Wifi is disabled', True),
                                           ('0', 'service unavailable', False)]:
            state, error = self.run_readiness(['inet 10.0.2.15/24'], disable_wifi=True,
                                              wifi=[setting], services=[service])
            self.assertEqual(state['ready'], expected)
            self.assertEqual(error is None, expected)

    def test_wifi_details_are_not_saved_and_zero_exit_error_is_not_accepted(self):
        state, error = self.run_readiness(['inet 10.0.2.15/24'], disable_wifi=True,
                                          services=['Wifi is disabled\nSECRET_SSID SECRET_PASSWORD'])
        self.assertIsNone(error)
        self.assertNotIn('SECRET', json.dumps(state))
        state, error = self.run_readiness(['inet 10.0.2.15/24'], disable_wifi=True,
                                          setup_text='SecurityException: Permission denied SECRET')
        self.assertIsNotNone(error)
        self.assertFalse(state['ready'])
        self.assertEqual(state['wifi_disable_attempts'][0]['exit_code'], 0)
        self.assertEqual(state['wifi_disable_attempts'][0]['errors'], ['permission_denied', 'security_exception'])
        self.assertNotIn('SECRET', json.dumps(state))
