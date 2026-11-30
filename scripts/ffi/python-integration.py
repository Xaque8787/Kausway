#!/usr/bin/env python3
"""Exercise generated UniFFI Python bindings against a real host, without public services."""
import argparse
import asyncio
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = runpy.run_path(str(ROOT / 'scripts/ci/short-code-e2e.py'))


def require(condition, message):
    # Avoid assertion introspection printing bearer credentials or protected URLs.
    if not condition:
        raise AssertionError(message)


def request(url, ranged=False):
    headers = {'Range': 'bytes=10-19'} if ranged else {}
    try:
        with build_opener(ProxyHandler({})).open(Request(url, headers=headers), timeout=5) as response:
            return response.status, response.read(), response.headers.get('Content-Range')
    except HTTPError as error:
        return error.code, error.read(), None


@contextmanager
def host_fixture(binary, directory):
    with FIXTURE['server'](FIXTURE['Gateway']) as (_, gateway), FIXTURE['server'](FIXTURE['Origin']) as (_, origin):
        with socket.socket() as reserved:
            reserved.bind(('127.0.0.1', 0))
            port = reserved.getsockname()[1]
        common = ['--config', str(directory / 'config.toml'), '--data-dir', str(directory / 'host')]
        environment = {key: value for key, value in os.environ.items() if not key.startswith('KAUSWAY_')}
        environment['RUST_LOG'] = 'warn'
        with (directory / 'host.log').open('w') as log:
            process = subprocess.Popen([str(binary), 'serve', *common, '--origin', origin,
                                        '--relay-url', 'none', '--control-listen', f'127.0.0.1:{port}',
                                        '--rendezvous-dht', 'false', '--rendezvous-gateway', gateway],
                                       env=environment, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 15
                token_path = directory / 'host/control.token'
                endpoint = directory / 'host/endpoint-addr.json'
                while not token_path.exists() or not endpoint.exists():
                    require(process.poll() is None, 'Host fixture exited before readiness')
                    require(time.monotonic() < deadline, 'Host fixture readiness timed out')
                    time.sleep(0.05)
                token = token_path.read_text().strip()

                def api(path, method='GET'):
                    req = Request(f'http://127.0.0.1:{port}/v1/{path}', method=method,
                                  headers={'Authorization': f'Bearer {token}'})
                    with build_opener(ProxyHandler({})).open(req, timeout=3) as response:
                        return json.load(response)

                def invitation(short=False):
                    result = subprocess.run([str(binary), 'invite', *common, '--label', 'UniFFI test', '--json',
                                             *(['--short-code'] if short else [])],
                                            env=environment, capture_output=True, text=True, timeout=15)
                    require(result.returncode == 0, 'Host fixture could not create invitation')
                    return json.loads(result.stdout)

                yield invitation, api, gateway
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


async def integration(sdk, binary, directory):
    async def expect_error(operation, code):
        try:
            await operation
        except sdk.ClientError.Failure as error:
            require(error.code == code, 'Unexpected structured binding error code')
            return error
        raise AssertionError('Expected structured binding error')

    def config(name, gateway=None):
        value = sdk.default_client_config(str(directory / name))
        value.relay = sdk.RelayConfig.DISABLED()
        if gateway:
            value.rendezvous = sdk.RendezvousConfig(dht=False, gateways=[gateway], timeout_seconds=10)
        return value

    async def stage(client, expected):
        async with asyncio.timeout(5):
            while client.pairing_stage() != expected:
                await asyncio.sleep(0.01)

    with host_fixture(binary, directory) as (invite, api, gateway):
        bad = config('invalid')
        bad.data_dir = 'relative/path'
        await expect_error(sdk.Client.initialize(bad), sdk.ErrorCode.CONFIGURATION)
        bad = config('invalid')
        bad.rendezvous.timeout_seconds = 0
        await expect_error(sdk.Client.initialize(bad), sdk.ErrorCode.CONFIGURATION)

        # The default discovery configuration has no functioning gateway here. Full URLs bypass it.
        client = await sdk.Client.initialize(config('url-client'))
        try:
            await expect_error(sdk.Client.initialize(config('url-client')), sdk.ErrorCode.STORAGE)
            await expect_error(client.pair('invalid'), sdk.ErrorCode.INVALID_INVITATION)
            await expect_error(client.start_proxy(None), sdk.ErrorCode.NOT_PAIRED)
            invitation = invite()
            paired = await client.pair(invitation['link'])
            require(bool(paired.host_id) and paired.transport_policy == 'auto', 'Pairing result mapping failed')
            identity = (directory / 'url-client/client.key').read_bytes()
            other = await sdk.Client.initialize(config('reused-token'))
            try:
                error = await expect_error(other.pair(invitation['link']), sdk.ErrorCode.AUTHORIZATION_DENIED)
                require(error.server_code == 'pairing_token_invalid', 'Server rejection detail was lost')
            finally:
                await other.shutdown()

            connection = await client.start_proxy(None)
            parts = urlsplit(connection.proxy_url)
            require(parts.hostname == '127.0.0.1' and parts.path != '/', 'Protected defaults were lost')
            root = f'http://{parts.netloc}/'
            require((await asyncio.to_thread(request, root + 'file'))[0] == 403, 'Unprotected access was accepted')
            responses = await asyncio.gather(*(asyncio.to_thread(request, connection.proxy_url + 'file', True) for _ in range(4)))
            require(all(status == 206 and body == bytes(range(10, 20)) and content_range == 'bytes 10-19/100'
                        for status, body, content_range in responses), 'Concurrent proxy Range requests failed')
            status = await client.status()
            require(status.authorization == 'authorized' and status.path == 'direct', 'Status mapping failed')
            require((await client.start_proxy(None)).proxy_url == connection.proxy_url, 'Identical options did not reuse proxy')
            await expect_error(client.start_proxy(sdk.ProxyOptions(port=0, protect_url=False)), sdk.ErrorCode.CONFIGURATION)
            await client.notify_network_change()
            await client.stop_proxy()
            with socket.socket() as occupied:
                occupied.bind(('127.0.0.1', 0))
                occupied.listen()
                await expect_error(client.start_proxy(sdk.ProxyOptions(port=occupied.getsockname()[1], protect_url=False)), sdk.ErrorCode.TRANSPORT)
            with socket.socket() as reserved:
                reserved.bind(('127.0.0.1', 0))
                port = reserved.getsockname()[1]
            root_connection = await client.start_proxy(sdk.ProxyOptions(port=port, protect_url=False))
            require(root_connection.proxy_url == f'http://127.0.0.1:{port}/', 'Explicit port/root mode failed')
            require((await asyncio.to_thread(request, root_connection.proxy_url + 'file', True))[0] == 206, 'Root proxy request failed')
        finally:
            await client.shutdown()
        require((await client.status()).state == 'closed', 'Shutdown status failed')
        await expect_error(client.notify_network_change(), sdk.ErrorCode.CLOSED)

        restored = await sdk.Client.initialize(config('url-client'))
        try:
            require((directory / 'url-client/client.key').read_bytes() == identity, 'Identity changed on reopen')
            connection = await restored.start_proxy(None)
            require((await asyncio.to_thread(request, connection.proxy_url + 'file', True))[1] == bytes(range(10, 20)), 'Persisted reconnect failed')
            await restored.forget_pairing()
            require(not (directory / 'url-client/host.json').exists(), 'Forget pairing retained host')
            require((directory / 'url-client/client.key').read_bytes() == identity, 'Forget pairing erased identity')
            await expect_error(restored.start_proxy(None), sdk.ErrorCode.NOT_PAIRED)
        finally:
            await restored.shutdown()

        short = invite(short=True)
        async with asyncio.timeout(10):
            while api('invitations/' + short['id'])['rendezvous']['state'] != 'published':
                await asyncio.sleep(0.05)
        short_client = await sdk.Client.initialize(config('short-client', gateway))
        try:
            await short_client.pair(short['short_code'])
            connection = await short_client.start_proxy(None)
            require((await asyncio.to_thread(request, connection.proxy_url + 'file', True))[0] == 206, 'Short-code proxy failed')
        finally:
            await short_client.shutdown()
        # Reopen with discovery disabled: saved pairing must not require the short code or gateway.
        saved_config = config('short-client')
        saved_config.rendezvous = sdk.RendezvousConfig(dht=False, gateways=[], timeout_seconds=1)
        saved = await sdk.Client.initialize(saved_config)
        try:
            connection = await saved.start_proxy(None)
            require((await asyncio.to_thread(request, connection.proxy_url + 'file'))[0] == 200, 'Short-code persistence required discovery')
        finally:
            await saved.shutdown()

        # A silent UDP sink holds the real Iroh handshake pending. No host token is redeemed.
        sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sink.bind(('127.0.0.1', 0))
        stalled = invite()
        # Rewrite the invite address, preserving its format and using a genuine host invitation.
        import base64
        encoded = stalled['link'].split('/invite/', 1)[1]
        payload = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        payload['addr']['addrs'] = [{'Ip': f'127.0.0.1:{sink.getsockname()[1]}'}]
        pending_link = 'kausway://invite/' + base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip('=')
        pending_client = await sdk.Client.initialize(config('pending-client'))
        try:
            task = asyncio.create_task(pending_client.pair(pending_link))
            await stage(pending_client, sdk.PairingStage.CONNECTING)
            await asyncio.wait_for(pending_client.notify_network_change(), 3)
            require(not task.done(), 'Pairing unexpectedly completed at silent UDP sink')
            pending_client.cancel_pairing()
            await expect_error(asyncio.wait_for(task, 3), sdk.ErrorCode.CANCELLED)

            # Python task cancellation must release the Rust future and its pairing lock too.
            task = asyncio.create_task(pending_client.pair(pending_link))
            await stage(pending_client, sdk.PairingStage.CONNECTING)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            async with asyncio.timeout(3):
                while pending_client.pairing_stage() is not None:
                    await asyncio.sleep(0.01)

            task = asyncio.create_task(pending_client.pair(pending_link))
            await stage(pending_client, sdk.PairingStage.CONNECTING)
            closing = asyncio.create_task(pending_client.shutdown())
            await expect_error(asyncio.wait_for(task, 3), sdk.ErrorCode.CLOSED)
            # Cancellation must be prompt; endpoint shutdown additionally drains QUIC state.
            await asyncio.wait_for(closing, 10)
        finally:
            pending_client.cancel_pairing()
            await pending_client.shutdown()
            sink.close()

        # Hold discovery open to prove cancellation also crosses the Python boundary in RESOLVING.
        release = threading.Event()
        entered = threading.Event()

        class HoldingGateway(FIXTURE['Gateway']):
            def do_GET(self):
                entered.set()
                release.wait(10)
                try:
                    self.send_error(404)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Cancelling discovery closes the HTTP request.

        with FIXTURE['server'](HoldingGateway) as (_, holding_url):
            resolving = await sdk.Client.initialize(config('resolving-client', holding_url))
            try:
                task = asyncio.create_task(resolving.pair('K1-000000-000000-000000'))
                await stage(resolving, sdk.PairingStage.RESOLVING)
                require(await asyncio.to_thread(entered.wait, 3), 'Discovery did not reach the local fixture')
                resolving.cancel_pairing()
                await expect_error(asyncio.wait_for(task, 3), sdk.ErrorCode.CANCELLED)
            finally:
                release.set()
                resolving.cancel_pairing()
                await resolving.shutdown()
    print('Generated Python bindings passed: real host pairing, short code, Range, protection, persistence, errors, cancellation, network refresh and shutdown.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bindings', type=Path, required=True)
    parser.add_argument('--host', type=Path, required=True)
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location('kausway_client_ffi', args.bindings / 'kausway_client_ffi.py')
    sdk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sdk)
    with tempfile.TemporaryDirectory(prefix='kausway-python-ffi-') as temporary:
        asyncio.run(integration(sdk, args.host.resolve(), Path(temporary)))


if __name__ == '__main__':
    main()
