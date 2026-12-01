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


def wait_for_network(output, interface=None, stable_seconds=3, disable_wifi=False):
    if disable_wifi and interface != 'eth0':
        raise ValueError('--disable-wifi requires --interface eth0')
    if disable_wifi:
        try:
            result = subprocess.run(['adb', '-e', 'shell', 'svc', 'wifi', 'disable'],
                                    capture_output=True, text=True, timeout=5)
            setup = {'exit_code': result.returncode}
        except (OSError, subprocess.TimeoutExpired) as error:
            setup = {'error': type(error).__name__}
        output.write_text(json.dumps({'ready': False, 'interface': interface,
                                      'wifi_disable': setup}, indent=2))
        if setup.get('exit_code') != 0:
            raise SystemExit('Could not disable emulator Wi-Fi; see network-readiness.json')
    deadline = time.monotonic() + 30
    command = ['ip', '-4', 'address', 'show']
    if interface:
        command += ['dev', interface]
    def query(arguments):
        return subprocess.run(['adb', '-e', 'shell', *arguments], text=True, capture_output=True,
                              timeout=min(3, max(0.1, deadline - time.monotonic())))

    previous, stable_since = (), None
    while time.monotonic() < deadline:
        network, wifi_disabled, query_error = None, None, None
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
                wifi_disabled = result.returncode == 0 and result.stdout.strip() == '0'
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
        output.write_text(json.dumps({'ready': ready, 'interface': interface,
                                      'default_network': network, 'wifi_disabled': wifi_disabled,
                                      'query_error': query_error, 'stable_seconds': stable_seconds,
                                      'observed_stable_seconds': elapsed, 'addresses': last}, indent=2))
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
