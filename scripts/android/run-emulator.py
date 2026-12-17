"""CI-only emulator lifecycle. Recover startup ADB disconnects; run acceptance exactly once."""
import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
ANIMATIONS = ('window_animation_scale', 'transition_animation_scale', 'animator_duration_scale')
OPTIONS = ('-no-window', '-gpu', 'swiftshader_indirect', '-no-snapshot', '-noaudio', '-no-boot-anim')
TRANSPORT_ERRORS = ('device offline', 'device not found', 'no devices/emulators found',
                    'no emulators found', 'adb: closed', 'error: closed', 'connection reset', 'protocol fault',
                    'cannot connect to daemon', 'device still authorizing', 'transport error')


class StartupError(RuntimeError):
    pass


def script_module(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


network = script_module('wait-emulator-network')


def package_revision(directory):
    properties = directory / 'source.properties'
    if properties.is_file():
        for line in properties.read_text().splitlines():
            if line.startswith('Pkg.Revision='):
                return line.partition('=')[2].strip()
    return None


def readable_setting(value):
    if value == 'null':
        return True
    try:
        return math.isfinite(float(value)) and float(value) >= 0
    except ValueError:
        return False


class Runner:
    def __init__(self, port, directory, *, boot_timeout=600, setup_timeout=60, stable_seconds=3):
        self.port, self.serial, self.directory = port, f'emulator-{port}', directory
        self.boot_timeout, self.setup_timeout, self.stable_seconds = boot_timeout, setup_timeout, stable_seconds
        self.started = time.monotonic()
        self.process = None
        self.report = {'serial': self.serial, 'phase': 'preflight', 'test_started': False,
                       'commit': os.environ.get('GITHUB_SHA'), 'run_id': os.environ.get('GITHUB_RUN_ID'),
                       'run_attempt': os.environ.get('GITHUB_RUN_ATTEMPT'), 'events': []}
        directory.mkdir(parents=True, exist_ok=True)

    def record(self, operation, **fields):
        # Startup metadata only. Never capture test command arguments, app logcat or invitations.
        self.report['events'].append({'elapsed_ms': round((time.monotonic() - self.started) * 1000),
                                      'operation': operation, **fields})
        self.report['events'] = self.report['events'][-500:]
        (self.directory / 'startup.json').write_text(json.dumps(self.report, indent=2) + '\n')

    def alive(self):
        if self.process is not None and self.process.poll() is not None:
            raise StartupError(f'Emulator exited during setup (status {self.process.returncode})')

    def adb(self, arguments, deadline):
        self.alive()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise StartupError('Emulator startup/setup deadline expired')
        try:
            result = subprocess.run(['adb', '-s', self.serial, *arguments], text=True, capture_output=True,
                                    timeout=min(5, remaining))
            output = result.stdout.strip()
            message = (result.stdout + result.stderr).lower()
            missing = 'device ' in message and ' not found' in message
            transient = missing or any(marker in message for marker in TRANSPORT_ERRORS)
            # ADB sometimes loses the transport with only status 255 and no diagnostic.
            # Only fixed idempotent startup operations use this bounded recovery path.
            transient = transient or (result.returncode == 255 and not message.strip())
            return result.returncode, output, transient
        except subprocess.TimeoutExpired:
            return None, '', True

    def ready(self, deadline):
        # boot_completed alone is insufficient: require responsive package/settings services too.
        for operation, arguments, accepts in [
            ('device', ['get-state'], lambda value: value == 'device'),
            ('boot', ['shell', 'getprop', 'sys.boot_completed'], lambda value: value == '1'),
            ('package', ['shell', 'pm', 'path', 'android'], lambda value: value.startswith('package:')),
            ('settings', ['shell', 'settings', 'get', 'global', 'animator_duration_scale'],
             readable_setting),
        ]:
            code, output, transient = self.adb(arguments, deadline)
            valid = code == 0 and accepts(output)
            self.record('readiness', probe=operation, exit_code=code, ready=valid, transport_error=transient)
            if not valid:
                return False
        return True

    def wait_ready(self, deadline):
        stable_since = None
        while time.monotonic() < deadline:
            if self.ready(deadline):
                now = time.monotonic()
                if stable_since is None:
                    stable_since = now
                if now - stable_since >= self.stable_seconds:
                    self.record('stable_ready')
                    return
            else:
                stable_since = None
            time.sleep(0.5)
        raise StartupError('Emulator ADB/Android services did not remain ready before the deadline')

    def configure(self):
        self.report['phase'] = 'configure'
        deadline = time.monotonic() + self.setup_timeout
        # These operations are idempotent. No input key events or acceptance tests are replayed.
        commands = [('dismiss_keyguard', ['shell', 'wm', 'dismiss-keyguard'], None)]
        commands += [(name, ['shell', 'settings', 'put', 'global', name, '0.0'], name) for name in ANIMATIONS]
        for operation, arguments, setting in commands:
            while time.monotonic() < deadline:
                code, output, transient = self.adb(arguments, deadline)
                verified = code == 0 and not output
                if verified and setting:
                    code, output, transient = self.adb(['shell', 'settings', 'get', 'global', setting], deadline)
                    verified = code == 0 and output in ('0', '0.0')
                self.record('configure', command=operation, exit_code=code, verified=verified, transport_error=transient)
                if verified:
                    break
                # A lost transport may return 255 without stderr. Check its state before classifying it.
                if not transient and code not in (0, None):
                    state_code, state, state_transient = self.adb(['get-state'], deadline)
                    transient = state_transient or state_code is None or (state_code == 0 and state != 'device')
                if not transient:
                    raise StartupError(f'Emulator setup command failed verification: {operation} (status {code})')
                self.wait_ready(deadline)
            else:
                raise StartupError(f'Emulator setup deadline expired: {operation}')
        # Catch a transport drop during configuration before starting the single test execution.
        self.wait_ready(deadline)
        self.report['phase'] = 'ready'
        self.record('configured')

    def prepare_network(self):
        self.report['phase'] = 'network'
        self.record('network_started')
        interface = os.environ.get('KAUSWAY_EMULATOR_INTERFACE') or None
        network.wait_for_network(self.directory / 'network-readiness.json', interface,
                                 disable_wifi=interface == 'eth0', serial=self.serial)
        self.record('network_ready')

    def test(self, mode):
        self.report.update(phase='acceptance', test_started=True)
        self.record('test_started')
        result = subprocess.run(['bash', str(ROOT / 'scripts/android/emulator-e2e.sh'), mode, '--network-prepared'], cwd=ROOT,
                                env={**os.environ, 'ANDROID_SERIAL': self.serial, 'EMULATOR_PORT': str(self.port)})
        self.report['test_exit_code'] = result.returncode
        self.record('test_finished', exit_code=result.returncode)
        return result.returncode

    def stop(self):
        if self.process is None:
            return
        # Only signal the process group this runner created, even if ADB is unavailable.
        try:
            if self.process.poll() is None:
                try:
                    subprocess.run(['adb', '-s', self.serial, 'emu', 'kill'], capture_output=True, timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self.process.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    continue
            self.process.wait(timeout=5)
        script_module('wait-emulator-exit').wait_for_exit(self.port, 30)
        self.record('cleanup_complete', emulator_exit_code=self.process.returncode)


def require_free(port):
    # Never replace or terminate an emulator owned by another invocation.
    devices = subprocess.run(['adb', 'devices'], text=True, capture_output=True, timeout=10, check=True)
    if any(line.split() and line.split()[0].startswith('emulator-') for line in devices.stdout.splitlines()):
        raise StartupError('An emulator is still registered; wait for the preceding runner to exit')
    for number in (port, port + 1):
        try:
            with socket.create_connection(('127.0.0.1', number), timeout=0.2):
                raise StartupError(f'Emulator port {number} is already in use')
        except ConnectionRefusedError:
            pass


def create_avd(args, avd_home, environment):
    # avdmanager ignores ANDROID_AVD_HOME when that directory does not yet exist,
    # silently falling back to the Android user home. Fresh CI runners hit this.
    avd_home.mkdir(parents=True, exist_ok=True)
    data = avd_home / f'{args.avd_name}.avd'
    image = f'system-images;android-{args.api_level};{args.target};x86_64'
    subprocess.run(['avdmanager', 'create', 'avd', '--force', '--name', args.avd_name,
                    '--path', str(data), '--package', image, '--device', args.profile],
                   input='no\n', text=True, check=True, timeout=60, env=environment)
    config = data / 'config.ini'
    if not config.is_file() or not (avd_home / f'{args.avd_name}.ini').is_file():
        raise StartupError('avdmanager did not create the selected AVD configuration and registration')
    with config.open('a') as output:
        output.write('\nhw.cpu.ncore=2\n')


def run_attempt(args, attempt):
    runner = Runner(args.port, ROOT / f'dist/android-emulator-diagnostics/{args.mode}/attempt-{attempt}',
                    boot_timeout=args.boot_timeout)
    runner.report['boot_attempt'] = attempt
    result = 1
    retry = False
    frozen = False
    with tempfile.TemporaryDirectory(prefix='kausway-emulator-') as temporary:
        log = Path(temporary) / 'emulator.log'
        def freeze_log():
            # Freeze before application tests, so the downloadable raw log covers startup only.
            (runner.directory / 'emulator-startup.log').write_bytes(log.read_bytes() if log.exists() else b'')
        try:
            require_free(args.port)
            sdk = Path(os.environ['ANDROID_HOME'])
            # Each boot owns its registration and userdata, even when reusing the serial.
            avd_home = Path(temporary) / 'avd'
            environment = {**os.environ, 'ANDROID_AVD_HOME': str(avd_home)}
            image = f'system-images;android-{args.api_level};{args.target};x86_64'
            print(f'Creating {args.avd_name} ({image}) on {runner.serial}, boot {attempt}/2', flush=True)
            runner.report.update(emulator_version=package_revision(sdk / 'emulator'),
                                 system_image=image, image_revision=package_revision(sdk.joinpath(*image.split(';'))))
            create_avd(args, avd_home, environment)
            runner.report['phase'] = 'boot'
            runner.record('launch', api_level=args.api_level, target=args.target, profile=args.profile)
            with log.open('wb') as stream:
                runner.process = subprocess.Popen([str(sdk / 'emulator/emulator'), '-port', str(args.port),
                    '-avd', args.avd_name, *OPTIONS], stdout=stream, stderr=subprocess.STDOUT,
                    start_new_session=True, env=environment)
            runner.wait_ready(time.monotonic() + runner.boot_timeout)
            runner.configure()
            print('Android services ready. Preparing emulator networking.', flush=True)
            try:
                runner.prepare_network()
            except network.NetworkTimeout as error:
                runner.record('network_timeout', reason=str(error))
                retry = attempt == 1
                print(f'{error} See {runner.directory}', file=sys.stderr)
            else:
                runner.alive()
                freeze_log()
                frozen = True
                print('Network ready. Starting acceptance once.', flush=True)
                result = runner.test(args.mode)
        except (StartupError, network.NetworkSetupError, OSError, subprocess.SubprocessError) as error:
            runner.record('failure', error_type=type(error).__name__)
            print(f'Emulator runner failed: {error}. See {runner.directory}', file=sys.stderr)
        finally:
            try:
                runner.stop()
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                retry = False
                runner.record('cleanup_failed', error_type=type(error).__name__)
                print(f'Emulator cleanup failed: {type(error).__name__}', file=sys.stderr)
                if result == 0:
                    result = 1
            if not frozen:
                freeze_log()
            runner.report['exit_code'] = result
            runner.record('finished')
    # Only an expired network gate followed by successful cleanup permits recreation.
    return None if retry else result


def execute(args):
    result = run_attempt(args, 1)
    if result is None:
        print(f'::warning::{args.mode} network readiness timed out. Retrying setup with a fresh emulator.', flush=True)
        result = run_attempt(args, 2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-level', type=int, required=True)
    parser.add_argument('--target', choices=('default', 'android-tv'), required=True)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--avd-name', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--mode', choices=('all', 'companion-tv'), required=True)
    parser.add_argument('--boot-timeout', type=float, default=600)
    args = parser.parse_args()
    if args.port < 1024 or args.port > 65534 or args.port % 2 or args.boot_timeout <= 0:
        parser.error('Use an even emulator port between 1024 and 65534 and a positive boot timeout')
    raise SystemExit(execute(args))


if __name__ == '__main__':
    main()
