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
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/releases'))
from jellyfin_repository import PUBLIC_URL, catalog, package
from packages import PLUGIN_GUID as GUID, PLUGIN_NAME
from versions import load_release, managed_host_default, plugin_version

OLD_SUITE = '0.6.1'
OLD = OLD_SUITE + '.0'
DLL = 'Jellyfin.Plugin.Kausway.dll'


@contextmanager
def repository(args):
    """Use a real earlier assembly, a broken checksum and an incompatible newer entry."""
    if args.public_sha256:
        def deployed():
            with urllib.request.urlopen(PUBLIC_URL, timeout=15) as response:
                return hashlib.sha256(response.read()).hexdigest() == args.public_sha256
        wait(deployed, 'public Pages manifest matching the verified site', 600, interval=10)
        yield PUBLIC_URL, None
        return

    # Simulate an upgrade where the saved selection equals the old compiled default.
    source = ROOT / 'integrations/jellyfin'
    project = args.work / 'previous'
    shutil.copytree(source / 'plugin', project / 'plugin', ignore=shutil.ignore_patterns('bin', 'obj'))
    shutil.copyfile(source / 'global.json', project / 'global.json')
    config = project / 'plugin/Configuration/PluginConfiguration.cs'
    config.write_text(managed_host_default(config.read_text(), OLD_SUITE))
    base = args.work / 'old'
    subprocess.run(['dotnet', 'publish', 'plugin/Jellyfin.Plugin.Kausway.csproj', '-c', 'Release',
                    '-p:Version=' + OLD_SUITE, '-p:AssemblyVersion=' + OLD, '-p:FileVersion=' + OLD,
                    '-o', str(base)], cwd=project, check=True)
    old = args.work / 'old.zip'
    with zipfile.ZipFile(args.plugin) as current, zipfile.ZipFile(old, 'w') as archive:
        meta = json.loads(current.read('meta.json'))
        assert meta['version'] == plugin_version(load_release())
        assert (base / DLL).read_bytes() != current.read(DLL)
        archive.write(base / DLL, DLL)
        archive.writestr('meta.json', json.dumps(dict(meta, version=OLD)))
        for name in ['LICENSE-MIT', 'LICENSE-APACHE']:
            archive.writestr(name, current.read(name))

    files = {'/old.zip': old.read_bytes(), '/new.zip': args.plugin.read_bytes()}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path not in files:
                self.send_error(404)
                return
            data = files[self.path]
            self.send_response(200)
            self.send_header('Content-Type', 'application/json' if self.path.endswith('.json') else 'application/zip')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}'
        timestamp = '2026-01-01T00:00:00Z'
        earlier = package(dict(meta, version=OLD), old, url + '/old.zip', timestamp)
        newer = package(meta, args.plugin, url + '/new.zip', timestamp)
        future = package(dict(meta, version='65535.0.0.0', targetAbi='65535.0.0.0'),
                         args.plugin, url + '/incompatible.zip', timestamp)
        bad = catalog([earlier])
        files['/good.json'] = json.dumps(catalog([earlier, newer, future])).encode()
        files['/old.json'] = json.dumps(catalog([earlier, future])).encode()
        bad[0]['versions'][0]['checksum'] = '0' * 32
        files['/bad.json'] = json.dumps(bad).encode()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield url, requests
            assert '/incompatible.zip' not in requests
            assert '/new.zip' in requests and requests.count('/old.zip') >= 2
        finally:
            server.shutdown()
            thread.join()


def docker(*arguments, check=True):
    return subprocess.run(['docker', *map(str, arguments)], check=check, capture_output=True, text=True, timeout=120)


def wait(check, description, seconds=90, interval=0.2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except (OSError, ValueError):
            pass
        time.sleep(interval)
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--plugin', type=Path, help='Actual distribution ZIP for upgrade testing')
    mode.add_argument('--public-sha256', help='Install from the live Pages manifest after checking its digest')
    parser.add_argument('--host', type=Path)
    parser.add_argument('--client', type=Path)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--image', help='Defaults to the stock Jellyfin base pinned in the existing Dockerfile')
    args = parser.parse_args()
    args.work = args.work.resolve()
    args.work.mkdir(parents=True, exist_ok=False)
    if args.plugin and not (args.host and args.client):
        parser.error('Local acceptance requires --host and --client')
    with repository(args) as (url, requests):
        exercise(args, url, requests)


def exercise(args, url, requests):
    config = args.work / 'config'
    config.mkdir(mode=0o777)
    config.chmod(0o777)
    if args.plugin:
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
            if path.startswith('web/'):
                return raw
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
            if docker('inspect', '-f', '{{.State.Running}}', name).stdout.strip() != 'true':
                raise AssertionError('Jellyfin exited during startup. Check jellyfin.log')
            with local.open(f'http://127.0.0.1:{port}/health', timeout=5) as response:
                return response.read().decode() == 'Healthy'
        wait(healthy, 'Jellyfin full startup and migrations', 150)
        wait(lambda: api('System/Info/Public'), 'Jellyfin HTTP startup', 30)

    def install(manifest, version, expected=204):
        api('Repositories', 'POST', [{'Name': 'Kausway', 'Url': manifest, 'Enabled': True}], 204)
        path = 'Packages/Installed/' + urllib.parse.quote(PLUGIN_NAME) + '?assemblyGuid=' + GUID
        if args.public_sha256:
            path += '&version=' + version
        api(path, 'POST', expected=expected)
        target = config / 'plugins' / f'{PLUGIN_NAME}_{version}'
        if expected != 204:
            assert not target.exists()
            return
        assert (target / DLL).is_file()
        metadata = json.loads((target / 'meta.json').read_text())
        assert metadata['version'] == version and metadata['autoUpdate'] is False
        if args.plugin:
            with zipfile.ZipFile(args.work / 'old.zip' if version == OLD else args.plugin) as archive:
                assert (target / DLL).read_bytes() == archive.read(DLL)

    def recreate(version):
        docker('stop', '-t', '25', name)
        assert int(docker('inspect', '-f', '{{.State.ExitCode}}', name).stdout.strip()) != 137
        docker('rm', '-v', name)
        launch()
        assert any(p['Id'].replace('-', '').lower() == GUID.replace('-', '') and p['Version'] == version
                   and p['Status'] == 'Active' for p in api('Plugins'))
        page = api('web/ConfigurationPage?name=' + urllib.parse.quote(PLUGIN_NAME))
        assert b'KauswayConfigPage' in page and b'kauswayManagedVersion' in page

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
        api('Startup/Configuration', 'POST', {'UICulture': 'en-US', 'MetadataCountryCode': 'US', 'PreferredMetadataLanguage': 'en'}, 204)
        api('Startup/User')  # The standard wizard initializes the first user before updating it.
        password = uuid.uuid4().hex
        api('Startup/User', 'POST', {'Name': 'kausway-admin', 'Password': password}, 204)
        api('Startup/RemoteAccess', 'POST', {'EnableRemoteAccess': True, 'EnableAutomaticPortMapping': False}, 204)
        api('Startup/Complete', 'POST', expected=204)
        token = api('Users/AuthenticateByName', 'POST', {'Username': 'kausway-admin', 'Pw': password})['AccessToken']
        version = plugin_version(load_release())
        if args.public_sha256:
            install(url, version)
            recreate(version)
            settings = api('Plugins/' + GUID + '/Configuration')
            assert settings['ManagedHostVersion'] == load_release()['suite']['version']
            assert settings['HostMode'] == 'external'
            print('Public repository installation and configuration page passed')
            return
        install(url + '/bad.json', OLD, 500)
        assert '/old.zip' in requests
        install(url + '/old.json', OLD)
        recreate(OLD)
        saved_token, token = token, None
        assert api('JellyfinKausway/Management', expected=401) is None
        token = saved_token
        settings = api('Plugins/' + GUID + '/Configuration')
        assert settings.get('HostMode', 'external') == 'external'
        assert settings['ManagedHostVersion'] == OLD_SUITE
        settings.update(HostMode='managed', ManagedHostEnabled=True,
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
            install(url + '/good.json', version)
            recreate(version)
            retained = api('Plugins/' + GUID + '/Configuration')
            for key in ('HostMode', 'ManagedHostEnabled', 'ManagedHostVersion', 'ManagedHostExecutable', 'ManagedRelayUrl'):
                assert retained[key] == settings[key], key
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
        print('Jellyfin repository install, upgrade, pairing, recreation, reconnect and lifecycle passed')
    finally:
        logs = docker('logs', name, check=False)
        (args.work / 'jellyfin.log').write_text(logs.stdout + logs.stderr)
        docker('rm', '-fv', name, check=False)


if __name__ == '__main__':
    main()
