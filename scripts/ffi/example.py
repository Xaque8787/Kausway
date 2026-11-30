#!/usr/bin/env python3
"""Small integration example using the generated library, not a Python SDK distribution."""
import argparse
import asyncio
import getpass
from pathlib import Path

import kausway_client_ffi as kausway


def proxy_port(value):
    try:
        number = int(value)
        if 0 <= number <= 65535:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('port must be 0..65535')


async def main(args):
    config = kausway.default_client_config(str(args.data_dir.resolve()))
    config.device_name = 'Python integration example'
    if args.relay_url == 'none':
        config.relay = kausway.RelayConfig.DISABLED()
    elif args.relay_url:
        config.relay = kausway.RelayConfig.CUSTOM(url=args.relay_url)
    client = await kausway.Client.initialize(config)
    try:
        await client.notify_network_change()
        if args.pair:
            invitation = getpass.getpass('Invitation URL or short code (hidden): ')
            await client.pair(invitation)
        connection = await client.start_proxy(kausway.ProxyOptions(port=args.port, protect_url=not args.root_url))
        # Intentionally display the connection URL to its owner; do not put it in application logs.
        print(f'Proxy URL: {connection.proxy_url}')
        print('Keep this process running. Press Ctrl+C to stop.')
        await asyncio.Event().wait()
    finally:
        client.cancel_pairing()
        await asyncio.shield(client.shutdown())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, required=True, help='Dedicated private client directory')
    parser.add_argument('--pair', action='store_true', help='Prompt for invitation URL or short code')
    parser.add_argument('--port', type=proxy_port, metavar='0..65535', default=0)
    parser.add_argument('--root-url', action='store_true', help='Explicitly allow other local apps to use the root proxy URL')
    parser.add_argument('--relay-url', help='Custom relay URL, or none for direct-only testing')
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
