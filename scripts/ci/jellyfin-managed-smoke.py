#!/usr/bin/env python3
"""Stock Jellyfin + managed plugin acceptance with only its normal /config persistence.

A native executable fixture is copied under that volume to keep Docker tests offline.
Verified automatic installation is tested separately by the native .NET acceptance tests.
A loopback UDP bridge keeps the fixture address stable across host restarts, without
public relay/DNS dependencies or modifying the paired client's persisted credentials.
"""
import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
GUID = '7c7a2311-48af-55e1-bc29-c41da361c57f'


def docker(*arguments, check=True):
    return subprocess.run(['docker', *map(str, arguments)], check=check, capture_output=True, text=True, timeout=120)


def wait(check, description, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise AssertionError('Timed out: ' + description)


@contextmanager
def bridge():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(('127.0.0.1', 0))
    sock.settimeout(0.2)
    routing = {'target': None, 'port': sock.getsockname()[1]}
    stop = threading.Event()

    def forward():
        client = None
        while not stop.is_set():
            try:
                packet, peer = sock.recvfrom(65535)
            except TimeoutError:
                continue
            target = routing['target']
            if target is None:
                continue
            if peer == target:
                if client:
                    sock.sendto(packet, client)
            else:
                client = peer
                sock.sendto(packet, target)

    worker = threading.Thread(target=forward, daemon=True)
    worker.start()
    try:
        yield routing
    finally:
        stop.set()
        worker.join(timeout=3)
        sock.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plugin', type=Path, required=True, help='Packaged plugin layout directory')
    parser.add_argument('--host', type=Path, required=True)
    parser.add_argument('--client', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--image', help='Defaults to the stock Jellyfin base pinned in the existing Dockerfile')
    args = parser.parse_args()
    args.work = args.work.resolve()
    args.work.mkdir(parents=True, exist_ok=False)
    config = args.work / 'config'
    config.mkdir(mode=0o777)
    config.chmod(0o777)
    plugin = next(args.plugin.glob('JellyfinKausway_*'))
    shutil.copytree(plugin, config / 'plugins' / plugin.name)
    fixtures = config / 'fixtures'
    fixtures.mkdir()
    shutil.copyfile(args.host, fixtures / 'kausway-host')
    (fixtures / 'kausway-host').chmod(0o755)
    network = config / 'config'
    network.mkdir(mode=0o777)
    network.chmod(0o777)
    # Network host mode allows native Iroh UDP traffic without exposing a control port.
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    (network / 'network.xml').write_text(f'<NetworkConfiguration><InternalHttpPort>{port}</InternalHttpPort>'
        f'<PublicHttpPort>{port}</PublicHttpPort><EnableIPv6>false</EnableIPv6></NetworkConfiguration>')
    image = args.image or re.findall(r'^FROM (jellyfin/jellyfin:\S+)', (ROOT / 'deploy/jellyfin/Dockerfile').read_text(), re.M)[0]
    name = 'kausway-managed-' + uuid.uuid4().hex[:12]
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    authorization = 'MediaBrowser Client="Kausway CI", Device="CI", DeviceId="kausway-managed-test", Version="1.0"'
    token = None

    def api(path, method='GET', body=None, expected=200):
        data = json.dumps(body).encode() if body is not None else None
        headers = {'Authorization': authorization, 'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = authorization + ', Token="' + token + '"'
        request = urllib.request.Request(f'http://127.0.0.1:{port}/' + path, method=method, data=data, headers=headers)
        try:
            response = local.open(request, timeout=5)
        except urllib.error.HTTPError as error:
            if error.code == 503 and path == 'System/Info/Public':
                raise OSError('Jellyfin is still starting') from None
            if error.code == expected:
                return None
            raise AssertionError(f'Jellyfin request {method} {path} returned {error.code}') from None
        with response:
            assert response.status == expected, (path, response.status)
            raw = response.read()
            return json.loads(raw) if raw else None

    def launch():
        docker('run', '-d', '--name', name, '--network', 'host',
               '--user', f'{os.getuid()}:{os.getgid()}',
               '--mount', f'type=bind,src={config},dst=/config',
               '-e', 'JELLYFIN_KAUSWAY_CONTROL_URL=', '-e', 'JELLYFIN_KAUSWAY_CONTROL_TOKEN=',
               '-e', 'JELLYFIN_KAUSWAY_CONTROL_TOKEN_FILE=',
               '--entrypoint', '/jellyfin/jellyfin', image,
               '--datadir', '/config', '--configdir', '/config/config', '--cachedir', '/tmp/jellyfin-cache',
               '--logdir', '/config/logs', '--webdir', '/jellyfin/jellyfin-web', '--ffmpeg', '/usr/lib/jellyfin-ffmpeg/ffmpeg')
        def healthy():
            with local.open(f'http://127.0.0.1:{port}/health', timeout=5) as response:
                return response.read().decode() == 'Healthy'
        wait(healthy, 'Jellyfin full startup and migrations', 150)
        wait(lambda: api('System/Info/Public'), 'Jellyfin HTTP startup', 30)

    def management():
        status = api('JellyfinKausway/Management')
        if status['state'] in ('error', 'backoff'):
            raise AssertionError('Managed host startup failed: ' + str(status['error']))
        return status if status['state'] == 'running' else None

    def route(routing):
        status = wait(lambda: api('JellyfinKausway/Status'), 'host API')
        addresses = status['addr']['addrs']
        ipv4 = [entry['Ip'] for entry in addresses if 'Ip' in entry and ':' not in entry['Ip'].rsplit(':', 1)[0]]
        if not ipv4:
            return None
        routing['target'] = ('127.0.0.1', int(ipv4[0].rsplit(':', 1)[1]))
        return status

    def client(*arguments):
        environment = {key: value for key, value in os.environ.items() if not key.startswith('KAUSWAY_')}
        result = subprocess.run([str(args.client.resolve()), '--data-dir', str(args.work / 'client'), '--relay-url', 'none',
                                 *arguments], env=environment, capture_output=True, timeout=40)
        if result.returncode:
            raise AssertionError('Native client operation failed; secret-bearing output omitted')

    try:
        launch()
        assert api('JellyfinKausway/Management', expected=401) is None
        api('Startup/Configuration', 'POST', {'UICulture': 'en-US', 'MetadataCountryCode': 'US', 'PreferredMetadataLanguage': 'en'}, 204)
        api('Startup/User')  # The standard wizard initializes the first user before updating it.
        password = uuid.uuid4().hex
        api('Startup/User', 'POST', {'Name': 'kausway-admin', 'Password': password}, 204)
        api('Startup/RemoteAccess', 'POST', {'EnableRemoteAccess': True, 'EnableAutomaticPortMapping': False}, 204)
        api('Startup/Complete', 'POST', expected=204)
        token = api('Users/AuthenticateByName', 'POST', {'Username': 'kausway-admin', 'Pw': password})['AccessToken']
        settings = api('Plugins/' + GUID + '/Configuration')
        assert settings.get('HostMode', 'external') == 'external'
        settings.update(HostMode='managed', ManagedHostEnabled=True, ManagedHostVersion='0.7.0',
                        ManagedHostExecutable='/config/fixtures/kausway-host', ManagedRelayUrl='none', ManagedOrigin='')
        api('JellyfinKausway/Management/Configuration', 'PUT', settings, 202)
        status = wait(management, 'plugin-owned host startup')
        assert status['storage'].startswith('/config/')
        with bridge() as routing:
            first = wait(lambda: route(routing), 'native host direct address')
            invitation = api('JellyfinKausway/Invitations', 'POST', {'label': 'Managed Jellyfin acceptance'}, 201)
            encoded = invitation['link'].split('/invite/', 1)[1]
            decoded = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
            decoded['addr']['addrs'] = [{'Ip': f'127.0.0.1:{routing["port"]}'}]
            link = 'kausway://invite/' + base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip('=')
            client('pair', link)
            output = args.work / 'jellyfin-public.json'
            client('fetch', '/System/Info/Public', '--output', str(output))
            server_id = json.loads(output.read_text())['Id']
            credentials = (args.work / 'client/host.json').read_bytes()
            devices = api('JellyfinKausway/Devices')
            docker('stop', '-t', '25', name)
            assert int(docker('inspect', '-f', '{{.State.ExitCode}}', name).stdout.strip()) != 137
            docker('rm', name)
            # Recreate, rather than merely restart, with only the same /config persistence.
            launch()
            wait(management, 'managed host after Jellyfin container recreation')
            second = wait(lambda: route(routing), 'restarted host address')
            assert second['endpoint_id'] == first['endpoint_id']
            assert api('JellyfinKausway/Devices') == devices
            client('fetch', '/System/Info/Public', '--output', str(output))
            assert json.loads(output.read_text())['Id'] == server_id
            assert (args.work / 'client/host.json').read_bytes() == credentials
            api('JellyfinKausway/Management/stop', 'POST', {}, 202)
            wait(lambda: api('JellyfinKausway/Management')['state'] == 'stopped', 'dashboard Stop host')
            assert api('System/Info/Public')['Id'] == server_id
            api('JellyfinKausway/Management/start', 'POST', {}, 202)
            wait(management, 'dashboard Start host')
        print('Real Jellyfin managed-host pairing, config-volume recreation, reconnect and lifecycle passed')
    finally:
        logs = docker('logs', name, check=False)
        (args.work / 'jellyfin.log').write_text(logs.stdout + logs.stderr)
        docker('rm', '-f', name, check=False)


if __name__ == '__main__':
    main()
