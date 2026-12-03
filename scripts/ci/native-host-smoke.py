#!/usr/bin/env python3
"""Exercise a standalone host through its public CLI/control API on any desktop OS.

The test client is an acceptance tool only; new desktop releases contain the host alone.
No public relay/DHT service or interactive console is required.
"""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import threading
import time

PAYLOAD = b'0123456789abcdefghijklmnopqrstuvwxyz'


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        data = PAYLOAD
        if self.headers.get('Range') == 'bytes=4-13':
            data = PAYLOAD[4:14]
            self.send_response(206)
            self.send_header('Content-Range', f'bytes 4-13/{len(PAYLOAD)}')
        else:
            self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def wait(check, process=None):
    deadline = time.monotonic() + 30
    last = None
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise AssertionError(f'Host exited before readiness: {process.returncode}')
        try:
            value = check()
            if value:
                return value
        except (OSError, ValueError) as error:
            last = error
        time.sleep(0.05)
    raise AssertionError(f'Native host did not reach expected state: {last}')


def request(address, method, path, token=None, body=None):
    headers = {'Connection': 'close'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    connection = HTTPConnection(address[0], address[1], timeout=5)
    try:
        connection.request(method, '/v1/' + path, body=body, headers=headers)
        response = connection.getresponse()
        content = response.read()
        return response.status, json.loads(content) if content else None
    finally:
        connection.close()


def command(args, env, **kwargs):
    return subprocess.run([str(arg) for arg in args], env=env, capture_output=True,
                          text=True, timeout=30, **kwargs)


@contextmanager
def running(host, config, data, origin, env, work, fixed_port=0):
    address_file = data / 'control-address.json'
    address_file.unlink(missing_ok=True)  # A supervisor must not trust stale runtime metadata.
    with (work / f'host-{time.monotonic_ns()}.log').open('w') as log:
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        process = subprocess.Popen([str(host), 'serve', '--config', str(config), '--data-dir', str(data),
                                    '--origin', origin, '--relay-url', 'none',
                                    '--control-listen', f'127.0.0.1:{fixed_port}'],
                                   env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=flags)
        try:
            def ready():
                raw = json.loads(address_file.read_text())['listen']
                ip, port = raw.rsplit(':', 1)
                assert ip == '127.0.0.1' and int(port) > 0, 'Published control port is not allocated'
                if fixed_port:
                    assert int(port) == fixed_port
                token = (data / 'control.token').read_text().strip()
                code, status = request((ip, int(port)), 'GET', 'status', token)
                if code != 200 or not status['ready']:
                    return None
                assert {'shutdown', 'dynamic_control_address'} <= set(status['capabilities'])
                assert status['control_api'] == 1
                return (ip, int(port)), token, status
            yield process, *wait(ready, process)
        finally:
            if process.poll() is None:
                process.kill()  # Failure cleanup only; the acceptance path must use the API/signal.
            process.wait(timeout=10)


def exercise(host, client, work):
    env = {key: value for key, value in os.environ.items() if not key.startswith('KAUSWAY_')}
    config = work / 'config space ü/config.toml'
    config.parent.mkdir()
    config.write_text('schema_version = 1\n')
    data = work / 'host data ü'
    data.mkdir(mode=0o700)
    origin = ThreadingHTTPServer(('127.0.0.1', 0), Origin)
    worker = threading.Thread(target=origin.serve_forever, daemon=True)
    worker.start()
    try:
        version = command([host, '--version'], env, check=True).stdout.strip().split()[-1]
        command([host, '--help'], env, check=True)
        with running(host, config, data, f'http://127.0.0.1:{origin.server_port}', env, work) as (process, address, token, status):
            assert status['host_version'] == version
            endpoint_id = status['endpoint_id']
            assert request(address, 'GET', 'health')[0] == 200
            for credentials in (None, 'wrong'):
                assert request(address, 'POST', 'shutdown', credentials)[0] == 401
            assert request(address, 'GET', 'shutdown', token)[0] == 405
            assert request(address, 'POST', 'shutdown', token, b'{"unexpected":true}')[0] == 400
            assert process.poll() is None
            duplicate = command([host, 'serve', '--config', work / 'duplicate.toml', '--data-dir', data,
                                 '--origin', f'http://127.0.0.1:{origin.server_port}', '--relay-url', 'none',
                                 '--control-listen', '127.0.0.1:0'], env)
            assert duplicate.returncode != 0 and 'already using' in duplicate.stderr, duplicate.stderr
            wait(lambda: request(address, 'GET', 'status', token)[1]['addr'].get('addrs'), process)
            code, invitation = request(address, 'POST', 'invitations', token,
                                       json.dumps({'label': 'Native acceptance', 'short_code': True}).encode())
            assert code == 201 and invitation['short_code'] and invitation['link']
            client_args = [client, '--data-dir', work / 'client data ü', '--relay-url', 'none']
            command([*client_args, 'pair', invitation['link']], env, check=True)
            # Each fetch is a fresh client process and reconnects using durable credentials.
            for index in range(2):
                output = work / f'range-{index}.bin'
                command([*client_args, 'fetch', '/movie.bin', '--range', 'bytes=4-13', '--output', output], env, check=True)
                assert output.read_bytes() == PAYLOAD[4:14]
            devices = request(address, 'GET', 'devices', token)[1]
            identity = (data / 'identity.key').read_bytes()
            if os.name == 'posix':
                assert data.stat().st_mode & 0o777 == 0o700
                for name in ('identity.key', 'control.token', 'control-address.json'):
                    assert (data / name).stat().st_mode & 0o777 == 0o600
            # An incomplete request on another connection must not hold shutdown open.
            with socket.create_connection(address, timeout=5) as stalled:
                stalled.sendall(b'POST /v1/invitations HTTP/1.1\r\nHost: localhost\r\nContent-Length: 999\r\n\r\n{')
                assert request(address, 'POST', 'shutdown', token) == (202, {'accepted': True, 'state': 'stopping'})
                assert process.wait(timeout=10) == 0
        # The listener must close. Windows can retain accepted sockets in TIME_WAIT
        # after exit; do not enable unsafe SO_REUSEADDR just to satisfy a test.
        with socket.socket() as probe:
            probe.settimeout(2)
            assert probe.connect_ex(address) != 0, 'Control listener survived host exit'
        fixed_port = address[1]
        if os.name == 'nt':
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                fixed_port = reservation.getsockname()[1]
        # Reopen the same durable state/locks and exercise a fixed control listener.
        with running(host, config, data, f'http://127.0.0.1:{origin.server_port}', env, work, fixed_port) as (process, address, new_token, status):
            assert new_token == token and status['endpoint_id'] == endpoint_id
            assert (data / 'identity.key').read_bytes() == identity
            assert request(address, 'GET', 'devices', token)[1] == devices
            if os.name == 'posix':
                process.send_signal(signal.SIGTERM)
                assert process.wait(timeout=10) == 0
            else:
                assert request(address, 'POST', 'shutdown', token)[0] == 202
                assert process.wait(timeout=10) == 0
        assert not list(data.glob('*.tmp')) and not list(data.glob('.*.tmp'))
    finally:
        origin.shutdown()
        origin.server_close()
        worker.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', type=Path, required=True)
    parser.add_argument('--client', type=Path, required=True)
    parser.add_argument('--work', type=Path)
    args = parser.parse_args()
    if args.work:
        args.work.mkdir(parents=True, exist_ok=False)
        exercise(args.host.resolve(), args.client.resolve(), args.work.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix='kausway-native-') as temporary:
            exercise(args.host.resolve(), args.client.resolve(), Path(temporary))
    print('Native host supervision, pairing, range, reconnect, persistence and shutdown passed')


if __name__ == '__main__':
    main()
