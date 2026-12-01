"""Use one advertised runner IPv4 route in emulator-only test invitations."""
import argparse
import base64
import ipaddress
import json
from pathlib import Path
import subprocess
import sys

PREFIX = 'kausway://invite/'


def runner_ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        raise ValueError('Fixture requires a real runner IPv4 address') from None
    if (address.is_loopback or address.is_unspecified or address.is_multicast
            or address.is_link_local or str(address) == '10.0.2.2'):
        raise ValueError('Fixture requires a real runner IPv4 address, not an emulator alias')
    return str(address)


def select_runner_route():
    # Kernel route lookup only: no packet is sent to this documentation address.
    result = subprocess.run(['ip', '-j', '-4', 'route', 'get', '192.0.2.1'],
                            text=True, capture_output=True, check=True, timeout=5)
    routes = json.loads(result.stdout)
    if len(routes) != 1 or not routes[0].get('dev'):
        raise ValueError('Could not select one runner IPv4 interface')
    return {'interface': routes[0]['dev'], 'address': runner_ipv4(routes[0].get('prefsrc', ''))}


def emulator_invitation(link, runner_ip):
    selected = runner_ipv4(runner_ip)
    link = link.strip()
    if not link.startswith(PREFIX):
        raise ValueError('Not a Kausway invitation')
    payload = link[len(PREFIX):]
    doc = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
    addresses = doc['addr']['addrs']
    # Isolate suspected emulator UDP return-mapping interference from mixed
    # alias/real destinations. Keep one real advertised address and port;
    # do not fabricate a listener, replace the token, or alter the host's file.
    ports = set()
    for address in addresses:
        socket = address.get('Ip')
        if socket is None:
            continue
        host, port = socket.rsplit(':', 1)
        if host == selected:
            try:
                number = int(port)
            except ValueError:
                raise ValueError('Selected runner route has an invalid advertised UDP port') from None
            if not 1 <= number <= 65535:
                raise ValueError('Selected runner route has an invalid advertised UDP port')
            ports.add(number)
    if len(ports) != 1:
        raise ValueError('Fixture requires exactly one advertised UDP port for the selected runner IPv4 address')
    doc['addr']['addrs'] = [{'Ip': f'{selected}:{ports.pop()}'}]
    return PREFIX + base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip('=')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--select-runner-route', type=Path, metavar='JSON', help='Save selected route metadata and print its IPv4 address')
    mode.add_argument('--runner-ip', help='Retain only this advertised runner IPv4 address in the input invitation')
    args = parser.parse_args()
    if args.select_runner_route:
        route = select_runner_route()
        args.select_runner_route.write_text(json.dumps(route, indent=2))
        print(route['address'])
    else:
        print(emulator_invitation(sys.stdin.read(), args.runner_ip))
