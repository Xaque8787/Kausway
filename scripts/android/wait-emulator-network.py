"""Wait for stable emulator addresses and, when requested, the active default interface."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import time


def usable_ipv4_addresses(text):
    # Android may restrict RTM_GETLINK/route queries even for the adb shell. Address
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


def wait_for_network(output, interface=None, stable_seconds=3, disable_wifi=False):
    if disable_wifi and interface != 'eth0':
        raise ValueError('--disable-wifi requires --interface eth0')
    started = time.monotonic()
    deadline = started + 30
    attempts, history = [], []
    command = ['ip', '-4', 'address', 'show']
    if interface:
        command += ['dev', interface]
    def query(arguments):
        return subprocess.run(['adb', '-e', 'shell', *arguments], text=True, capture_output=True,
                              timeout=min(3, max(0.1, deadline - time.monotonic())))

    def request_wifi_disable():
        try:
            result = query(['svc', 'wifi', 'disable'])
            attempt = command_status(result)
        except (OSError, subprocess.TimeoutExpired) as error:
            attempt = {'error': type(error).__name__}
        attempt['elapsed_ms'] = round((time.monotonic() - started) * 1000)
        attempts.append(attempt)
        return attempt.get('exit_code') == 0 and not attempt.get('errors')

    if disable_wifi and not request_wifi_disable():
        output.write_text(json.dumps({'ready': False, 'interface': interface,
                                      'wifi_disable_attempts': attempts}, indent=2))
        raise SystemExit('Could not request emulator Wi-Fi disable; see network-readiness.json')
    last_request = time.monotonic()
    previous, stable_since = (), None
    while time.monotonic() < deadline:
        network, wifi_disabled, query_error = None, None, None
        setting, service = None, None
        try:
            result = query(command)
            last = result.stdout + result.stderr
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
            query_error, addresses = type(error).__name__, ()
            last = 'ADB query failed: ' + query_error
        eligible = bool(addresses) and (not interface or (network is not None
                    and network['interface'] == interface and network['ipv4_default_route']))
        eligible = eligible and (not disable_wifi or wifi_disabled is True)
        identity = (addresses, network['id'] if network else None)
        now = time.monotonic()
        if not eligible:
            stable_since = None
        elif identity != previous or stable_since is None:
            stable_since = now
        previous = identity
        elapsed = 0 if stable_since is None else now - stable_since
        ready = eligible and elapsed >= stable_seconds
        if disable_wifi:
            history.append({'elapsed_ms': round((now - started) * 1000), 'default_network': network,
                            'wifi_setting': setting, 'wifi_service': service, 'query_error': query_error})
        request_failed = False
        needs_disable = wifi_disabled is not True or (network is not None and network['interface'] == 'wlan0')
        if disable_wifi and needs_disable and now - last_request >= 5 and now < deadline:
            # Android boot-time initialization can race a successful shell request.
            # This reconciles setup only, before any host/client or pairing test.
            request_failed = not request_wifi_disable()
            last_request = time.monotonic()
        output.write_text(json.dumps({'ready': ready, 'interface': interface,
                                      'default_network': network, 'wifi_disabled': wifi_disabled,
                                      'wifi_disable_attempts': attempts, 'setup_history': history[-60:],
                                      'query_error': query_error, 'stable_seconds': stable_seconds,
                                      'observed_stable_seconds': elapsed, 'addresses': last}, indent=2))
        if request_failed:
            raise SystemExit('Could not request emulator Wi-Fi disable; see network-readiness.json')
        if ready:
            print('Emulator IPv4 address and requested default interface are stable and ready.')
            return
        time.sleep(0.5)
    raise SystemExit('Emulator has no stable usable IPv4/default-network setup; see network-readiness.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--interface', help='Require an address on this emulator interface (CI uses eth0)')
    parser.add_argument('--disable-wifi', action='store_true', help='Disable Wi-Fi and require active eth0 before testing')
    args = parser.parse_args()
    wait_for_network(args.output, args.interface, disable_wifi=args.disable_wifi)


if __name__ == '__main__':
    main()
