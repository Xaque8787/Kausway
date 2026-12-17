#!/usr/bin/env python3
"""Observe a local emulator fixture; persist versions, filtered logcat and UDP headers only."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import re
import threading
import time

ROOT = Path(__file__).resolve().parents[2]


def endpoint_ports(path):
    ports = {int(item['Ip'].rsplit(':', 1)[1])
             for item in json.loads(path.read_text()).get('addrs', []) if 'Ip' in item}
    if not ports or any(port < 1 or port > 65535 for port in ports):
        raise ValueError('Expected advertised UDP ports')
    return sorted(ports)


def packet_command(ports):
    if not ports or any(type(port) is not int or not 1 <= port <= 65535 for port in ports):
        raise ValueError('Expected UDP port numbers')
    # -q prevents application-protocol decoding. No -A/-X/-w: never emit or save
    # payloads/pcap files. Limit the capture to the actual Iroh listener's UDP ports.
    expression = 'udp and (' + ' or '.join(f'port {port}' for port in sorted(set(ports))) + ')'
    return ['tcpdump', '-i', 'any', '-nn', '-q', '-l', '-tttt', '-c', '5000', expression]


def logcat_command():
    # Native diagnostics already allowlist fields; never collect full application logcat.
    return ['adb', '-e', 'logcat', '-b', 'main', '-v', 'threadtime', '-T', '1',
            '-s', 'KauswayNative:I', 'KauswayFixture:I', '*:S']


def packet_record(line):
    # Even tcpdump's textual output is not persisted verbatim. Parse only IPs,
    # numeric ports/length and its timestamp, dropping any protocol annotations.
    match = re.search(r'\bIP(?:6)?\s+(\S+)\s+>\s+(\S+):\s+UDP,\s+length\s+(\d+)', line)
    if not match:
        return None
    try:
        source, source_port = match[1].rsplit('.', 1)
        destination, destination_port = match[2].rsplit('.', 1)
        source, destination = str(ipaddress.ip_address(source)), str(ipaddress.ip_address(destination))
        source_port, destination_port, length = int(source_port), int(destination_port), int(match[3])
        if not (0 < source_port <= 65535 and 0 < destination_port <= 65535 and 0 <= length <= 65535):
            return None
    except ValueError:
        return None
    record = {'source_ip': source, 'source_port': source_port,
              'destination_ip': destination, 'destination_port': destination_port,
              'udp_payload_bytes': length}
    timestamp = re.match(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{1,9})\s', line)
    if timestamp:
        record['time'] = timestamp[1]
    return record


def command_result(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=4)
        return {'exit_code': result.returncode, 'output': (result.stdout + result.stderr)[:8000]}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'unavailable': type(error).__name__}


def environment(host):
    # Explicit allowlist: never dump the environment, process arguments, Gradle
    # command lines, invitations, application configuration or identity files.
    keys = ['GITHUB_SHA', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'RUNNER_OS', 'RUNNER_ARCH',
            'ImageOS', 'ImageVersion']
    commands = {
        'kernel': ['uname', '-a'], 'adb': ['adb', 'version'],
        'android_build': ['adb', '-e', 'shell', 'getprop', 'ro.build.fingerprint'],
        'android_api': ['adb', '-e', 'shell', 'getprop', 'ro.build.version.sdk'],
        'host': [str(host), '--version'], 'tcpdump': ['tcpdump', '--version'],
    }
    if os.environ.get('ANDROID_HOME'):
        commands['emulator'] = [str(Path(os.environ['ANDROID_HOME']) / 'emulator/emulator'), '-version']
    files = {'host': host, 'jni_x86_64': ROOT / 'sdks/android/kausway-client/src/main/jniLibs/x86_64/libkausway_client.so'}
    hashes = {}
    for name, path in files.items():
        if path.is_file():
            with path.open('rb') as source:
                hashes[name] = hashlib.file_digest(source, 'sha256').hexdigest()
    return {'schema_version': 1, 'ci': {key: os.environ[key] for key in keys if key in os.environ},
            'versions': {name: command_result(command) for name, command in commands.items()},
            'sha256': hashes}


def stop_child(process, privileged):
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except PermissionError:
        if privileged:
            subprocess.run(['sudo', '-n', 'kill', '-TERM', '--', str(process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=False)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if privileged:
            subprocess.run(['sudo', '-n', 'kill', '-KILL', '--', str(process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=False)
        else:
            process.kill()
        process.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--endpoint', type=Path, required=True)
    parser.add_argument('--host', type=Path, required=True)
    parser.add_argument('--ready', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    args.directory.mkdir(parents=True, exist_ok=True)
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    children, streams, readers = [], [], []
    status = {'schema_version': 1, 'started_unix_ms': int(time.time() * 1000)}

    def start(name, command, privileged=False):
        packets = name == 'host-udp-metadata'
        output = (args.directory / f'{name}{".jsonl" if packets else ".log"}').open('w')
        errors = (args.directory / f'{name}-status.log').open('w')
        streams.extend([output, errors])
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE if packets else output, stderr=errors,
                                       stdin=subprocess.DEVNULL, start_new_session=True, text=True)
            children.append((name, process, privileged))
            status[name] = {'started': True}
            if packets:
                def read_packets():
                    with process.stdout as packets_in:
                        while line := packets_in.readline(4096):
                            record = packet_record(line)
                            if record:
                                output.write(json.dumps(record) + '\n')
                                output.flush()
                reader = threading.Thread(target=read_packets, daemon=True)
                reader.start()
                readers.append(reader)
        except OSError as error:
            status[name] = {'unavailable': type(error).__name__}

    try:
        start('native-events', logcat_command())
        ports = endpoint_ports(args.endpoint)
        status['udp_ports'] = ports
        if shutil.which('tcpdump'):
            command = packet_command(ports)
            privileged = os.geteuid() != 0 and bool(shutil.which('sudo'))
            if privileged:
                command = ['sudo', '-n', 'timeout', '600', *command]
            start('host-udp-metadata', command, privileged)
        else:
            status['host-udp-metadata'] = {'unavailable': 'tcpdump not installed'}
        args.ready.write_text(json.dumps(status))
        (args.directory / 'environment.json').write_text(json.dumps(environment(args.host), indent=2) + '\n')
        until = time.monotonic() + 600
        while not stopped and time.monotonic() < until:
            time.sleep(0.25)
    finally:
        for name, process, privileged in children:
            try:
                stop_child(process, privileged)
                status[name]['exit_code'] = process.returncode
            except (OSError, subprocess.TimeoutExpired) as error:
                status[name]['cleanup_error'] = type(error).__name__
        for reader in readers:
            reader.join(timeout=2)
        for stream in streams:
            stream.close()
        status['finished_unix_ms'] = int(time.time() * 1000)
        (args.directory / 'observer-status.json').write_text(json.dumps(status, indent=2) + '\n')


if __name__ == '__main__':
    main()
