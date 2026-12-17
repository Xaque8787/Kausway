"""Wait for stable emulator addresses and, when requested, the active default interface."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import time


class NetworkSetupError(RuntimeError):
    pass


class NetworkTimeout(NetworkSetupError):
    """Only this setup failure permits the runner to replace the emulator."""


def link_state(text):
    # Unlike ip -4 address, the unfiltered query includes links with no address.
    match = re.search(r'^\d+: eth0: <([^>]*)>.*?\bstate (\w+)', text, re.MULTILINE)
    if not match:
        return None
    flags = match[1].split(',')
    return {'admin_up': 'UP' in flags, 'carrier': 'LOWER_UP' in flags, 'state': match[2]}


def usable_ipv4_addresses(text):
    # Android may restrict RTM_GETLINK/route queries even for the adb shell.
    # Use address enumeration here; default-network metadata is checked separately
    # when an interface is requested, and the app's UDP preflight checks reachability.
    addresses = set()
    for raw in re.findall(r'\binet\s+(\S+)', text):
        try:
            address = ipaddress.ip_interface(raw).ip
        except ValueError:
            continue
        if address.version == 4 and not (address.is_loopback or address.is_unspecified
                                         or address.is_multicast or address.is_link_local):
            addresses.add(str(address))
    return tuple(sorted(addresses))


def usable_ipv4_address(text):
    return bool(usable_ipv4_addresses(text))


def default_network(text):
    # Persist only parsed network metadata, never the full connectivity dump
    # (which can contain SSIDs, subscriber details and application identities).
    active = re.search(r'^Active default network:\s*(\d+)\s*$', text, re.MULTILINE)
    current = re.search(r'^Current Networks:\s*\n(.*?)(?=^\S|\Z)', text, re.MULTILINE | re.DOTALL)
    if not active or not current:
        return None
    for block in re.split(r'(?=^  NetworkAgentInfo\{)', current[1], flags=re.MULTILINE):
        network = re.match(r'  NetworkAgentInfo\{network\{(\d+)\}', block)
        name = re.search(r'\bInterfaceName:\s*([\w.-]+)', block)
        if network and network[1] == active[1] and name:
            return {'id': int(active[1]), 'interface': name[1],
                    'ipv4_default_route': bool(re.search(r'\b0\.0\.0\.0/0\s*->', block))}
    return None


def wifi_service_state(text):
    state = re.search(r'^Wifi is (enabled|disabled)\s*$', text, re.MULTILINE)
    return state[1] if state else None


def command_status(result):
    # Fixed error classifications only: arbitrary command output is not saved.
    text = (result.stdout + result.stderr).lower()
    return {'exit_code': result.returncode, 'errors': [name for name, marker in (
        ('permission_denied', 'permission denied'), ('security_exception', 'securityexception'),
        ('operation_failed', 'operation failed'), ('service_unavailable', "can't find service"),
    ) if marker in text]}


class LinkRecovery:
    """Best-effort activation on a disposable CI emulator. Only observed routes count."""

    def __init__(self, query, output, started):
        self.query = query
        self.output = output
        self.started = started
        self.actions = []
        self.attempted = False
        self.data_enabled = False
        self.has_data = None
        try:
            feature = query(['pm', 'has-feature', 'android.hardware.telephony.data'])
            # pm has-feature reports false with exit code 1 on Android.
            if feature.returncode == 0 and feature.stdout.strip() == 'true':
                self.has_data = True
            elif feature.returncode in (0, 1) and feature.stdout.strip() == 'false':
                self.has_data = False
            link = link_state(query(['ip', 'address', 'show', 'dev', 'eth0']).stdout)
        except (OSError, subprocess.TimeoutExpired):
            link = None
        self.record('initial', telephony_data=self.has_data, link=link)
        self.activate(link, 'prepare')
        self.next_attempt = time.monotonic() + 12

    def record(self, operation, **details):
        self.actions.append({'operation': operation, 'elapsed_ms': round((time.monotonic() - self.started) * 1000),
                             **details})
        self.output.write_text(json.dumps(self.actions, indent=2))

    def action(self, name, arguments):
        try:
            status = command_status(self.query(arguments))
        except (OSError, subprocess.TimeoutExpired) as error:
            status = {'error': type(error).__name__}
        self.record(name, **status)
        return status.get('exit_code') == 0 and not status.get('errors')

    def activate(self, link, phase):
        if self.has_data:
            self.data_enabled = self.action(phase + '_data_enable', ['svc', 'data', 'enable'])
        elif self.has_data is False and link and not link['admin_up']:
            # Some images disallow link administration by shell. Never require root
            # or configure routes ourselves. Android still has to provision the link.
            self.action(phase + '_link_up', ['ip', 'link', 'set', 'dev', 'eth0', 'up'])

    def recover(self, link, now, deadline):
        if (self.has_data is None or self.attempted or not link or link['admin_up']
                or not self.next_attempt <= now < deadline - 6):
            return
        # A phone may advertise telephony before its service is available. Only
        # cycle data after a successful enable request on this boot, at most once.
        self.attempted = True
        if self.data_enabled:
            self.action('recover_data_disable', ['svc', 'data', 'disable'])
        self.activate(link, 'recover')


def wait_for_network(output, interface=None, stable_seconds=3, disable_wifi=False, *, serial=None):
    if disable_wifi and interface != 'eth0':
        raise ValueError('--disable-wifi requires --interface eth0')
    started = time.monotonic()
    # Only the CI launcher owns a disposable AVD and may change its data service.
    recover = serial is not None and disable_wifi
    deadline = started + (60 if recover else 30)
    attempts, history = [], []
    command = ['ip', 'address', 'show'] if recover else ['ip', '-4', 'address', 'show']
    if interface:
        command += ['dev', interface]

    def query(arguments):
        selector = ['-s', serial] if serial else ['-e']
        return subprocess.run(['adb', *selector, 'shell', *arguments], text=True, capture_output=True,
                              timeout=min(3, max(0.1, deadline - time.monotonic())))

    recovery = LinkRecovery(query, output.with_name('network-recovery.json'), started) if recover else None

    def request_wifi_disable():
        try:
            result = query(['svc', 'wifi', 'disable'])
            attempt = command_status(result)
        except (OSError, subprocess.TimeoutExpired) as error:
            attempt = {'error': type(error).__name__}
        attempt['elapsed_ms'] = round((time.monotonic() - started) * 1000)
        attempts.append(attempt)
        # A timeout leaves the outcome unknown. Keep checking both Wi-Fi signals.
        return ((recover and attempt.get('error') == 'TimeoutExpired')
                or (attempt.get('exit_code') == 0 and not attempt.get('errors')))

    if disable_wifi and not request_wifi_disable():
        output.write_text(json.dumps({'ready': False, 'interface': interface,
                                      'wifi_disable_attempts': attempts}, indent=2))
        raise NetworkSetupError('Could not request emulator Wi-Fi disable; see network-readiness.json')
    last_request = time.monotonic()
    previous, stable_since = (), None
    reason = 'no samples'
    while time.monotonic() < deadline:
        network, wifi_disabled, query_error = None, None, None
        link = None
        setting, service = None, None
        try:
            result = query(command)
            last = result.stdout + result.stderr
            if recover and result.returncode == 0:
                link = link_state(result.stdout)
            addresses = usable_ipv4_addresses(result.stdout) if result.returncode == 0 else ()
            if interface:
                result = query(['dumpsys', 'connectivity'])
                if result.returncode == 0:
                    network = default_network(result.stdout)
            if disable_wifi:
                result = query(['settings', 'get', 'global', 'wifi_on'])
                value = result.stdout.strip()
                setting = {**command_status(result), 'value': value if value in ('0', '1', '2', '3', 'null') else 'unrecognized'}
                result = query(['cmd', 'wifi', 'status'])
                state = wifi_service_state(result.stdout) if result.returncode == 0 else None
                service = {**command_status(result), 'state': state}
                wifi_disabled = (state == 'disabled' and setting['exit_code'] == 0
                                 and setting['value'] == '0') if state else None
        except (OSError, subprocess.TimeoutExpired) as error:
            if history and time.monotonic() >= deadline:
                # An incomplete last poll cut short by the deadline shouldn't
                # overwrite the actual blocking condition in the last sample.
                break
            query_error, addresses = type(error).__name__, ()
            last = 'ADB query failed: ' + query_error
        if query_error:
            reason = 'ADB query failed'
        elif disable_wifi and wifi_disabled is not True:
            reason = 'Wi-Fi disable unconfirmed'
        elif link and not link['admin_up']:
            reason = 'eth0 administratively down'
        elif not addresses:
            reason = 'missing usable IPv4 address'
        elif interface and not network:
            reason = 'no recognized default network'
        elif interface and network['interface'] != interface:
            reason = 'wrong default interface'
        elif interface and not network['ipv4_default_route']:
            reason = 'missing default IPv4 route'
        else:
            reason = None
        eligible = reason is None
        identity = (addresses, network['id'] if network else None)
        now = time.monotonic()
        if not eligible:
            stable_since = None
        elif identity != previous or stable_since is None:
            stable_since = now
        previous = identity
        elapsed = 0 if stable_since is None else now - stable_since
        ready = eligible and elapsed >= stable_seconds and now <= deadline
        if disable_wifi:
            history.append({'elapsed_ms': round((now - started) * 1000), 'default_network': network,
                            'link': link, 'ipv4': addresses, 'blocked_by': reason,
                            'wifi_setting': setting, 'wifi_service': service, 'query_error': query_error})
        request_failed = False
        needs_disable = wifi_disabled is not True or (network is not None and network['interface'] == 'wlan0')
        if disable_wifi and needs_disable and not query_error and now - last_request >= 5 and now < deadline:
            # Android boot-time initialization can race a successful shell request.
            # This reconciles setup only, before any host/client or pairing test.
            request_failed = not request_wifi_disable()
            last_request = time.monotonic()
        elif recovery and not needs_disable and not query_error and not addresses:
            recovery.recover(link, now, deadline)
        output.write_text(json.dumps({'ready': ready, 'interface': interface,
                                      'default_network': network, 'wifi_disabled': wifi_disabled,
                                      'wifi_disable_attempts': attempts, 'setup_history': history[-120:],
                                      'blocked_by': None if ready else reason or 'waiting for stability',
                                      'recovery_attempted': bool(recovery and recovery.attempted),
                                      'query_error': query_error, 'stable_seconds': stable_seconds,
                                      'observed_stable_seconds': elapsed, 'addresses': last}, indent=2))
        if request_failed:
            raise NetworkSetupError('Could not request emulator Wi-Fi disable; see network-readiness.json')
        if ready:
            if recovery and (recovery.attempted or len(attempts) > 1):
                print(f'::warning::{serial} network required setup recovery before acceptance.', flush=True)
            print('Emulator IPv4 address and requested default interface are stable and ready.')
            return
        time.sleep(0.5)
    raise NetworkTimeout('Emulator has no stable usable IPv4/default-network setup: '
                         + (reason or 'insufficient stable time') + '. See network-readiness.json.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--interface', help='Require an address on this emulator interface (CI uses eth0)')
    parser.add_argument('--disable-wifi', action='store_true', help='Disable Wi-Fi and require active eth0 before testing')
    args = parser.parse_args()
    try:
        wait_for_network(args.output, args.interface, disable_wifi=args.disable_wifi)
    except NetworkSetupError as error:
        raise SystemExit(str(error)) from error


if __name__ == '__main__':
    main()
