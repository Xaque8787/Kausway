"""Wait for a usable emulator IPv4 address before initializing the SDK endpoint."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import time


def usable_ipv4_addresses(text):
    # Android may restrict RTM_GETLINK/route queries even for the adb shell. Address
    # enumeration is sufficient for this gate; the app's UDP preflight checks routing.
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


def wait_for_network(output, interface=None, stable_seconds=3):
    deadline = time.monotonic() + 30
    command = ['adb', '-e', 'shell', 'ip', '-4', 'address', 'show']
    if interface:
        command += ['dev', interface]
    previous, stable_since = (), None
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(command, text=True, capture_output=True,
                                    timeout=min(3, max(0.1, deadline - time.monotonic())))
            last = result.stdout + result.stderr
            addresses = usable_ipv4_addresses(result.stdout) if result.returncode == 0 else ()
        except subprocess.TimeoutExpired:
            last, addresses = 'ADB address query timed out', ()
        now = time.monotonic()
        if not addresses:
            stable_since = None
        elif addresses != previous or stable_since is None:
            stable_since = now
        previous = addresses
        elapsed = 0 if stable_since is None else now - stable_since
        ready = bool(addresses) and elapsed >= stable_seconds
        output.write_text(json.dumps({'ready': ready, 'interface': interface,
                                      'stable_seconds': stable_seconds,
                                      'observed_stable_seconds': elapsed, 'addresses': last}, indent=2))
        if ready:
            print('Emulator IPv4 address is stable and ready.')
            return
        time.sleep(0.5)
    raise SystemExit('Emulator has no stable usable IPv4 address; see network-readiness.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--interface', help='Require an address on this emulator interface (CI uses eth0)')
    args = parser.parse_args()
    wait_for_network(args.output, args.interface)


if __name__ == '__main__':
    main()
