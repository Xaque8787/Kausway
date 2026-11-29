"""Wait for a previous CI emulator to release its ADB transport and TCP ports."""
import argparse
import socket
import subprocess
import time


def port_released(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.2):
            return False
    except ConnectionRefusedError:
        return True
    except OSError:
        # An inconclusive probe must not allow the next emulator to start.
        return False


def wait_for_exit(port, timeout):
    serial = f'emulator-{port}'
    deadline = time.monotonic() + timeout
    last = 'ADB has not been queried'
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(['adb', 'devices'], text=True, capture_output=True,
                                    timeout=min(3, max(0.1, deadline - time.monotonic())))
            devices = {fields[0] for line in result.stdout.splitlines()
                       if len(fields := line.split()) >= 2 and fields[0].startswith('emulator-')}
            console_free = port_released(port)
            adb_free = port_released(port + 1)
            last = (f'ADB exit={result.returncode}; registered={serial in devices}; '
                    f'console released={console_free}; ADB port released={adb_free}')
            if result.returncode == 0 and serial not in devices and console_free and adb_free:
                print(f'{serial} exited; console and ADB ports released.')
                return
        except subprocess.TimeoutExpired:
            last = 'ADB device query timed out'
        time.sleep(0.5)
    raise RuntimeError(f'{serial} did not finish shutting down: {last}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=5554)
    parser.add_argument('--timeout', type=float, default=60)
    args = parser.parse_args()
    if not 1 <= args.port < 65535 or args.timeout <= 0:
        parser.error('port must be 1..65534 and timeout must be positive')
    try:
        wait_for_exit(args.port, args.timeout)
    except RuntimeError as error:
        raise SystemExit(str(error)) from error


if __name__ == '__main__':
    main()
