#!/usr/bin/env bash
# Run with an already-booted Android emulator. No external relay or media server required.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
mode=${1:-all}
case "$mode" in all|companion|companion-tv) ;; *) echo "Expected all, companion or companion-tv" >&2; exit 2 ;; esac
work=$(mktemp -d)
pids=()
observer_pid=
diagnostic_args=()
diagnostics="$root/dist/android-emulator-diagnostics/$mode"
if [ "${2:-}" = --network-prepared ]; then
  diagnostics="$diagnostics/acceptance"
fi
mkdir -p "$diagnostics"
cleanup() {
  result=$?
  trap - EXIT
  for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done
  for pid in "${pids[@]}"; do wait "$pid" 2>/dev/null || true; done
  if [ -n "$observer_pid" ]; then
    kill "$observer_pid" 2>/dev/null || true
    wait "$observer_pid" 2>/dev/null || true
  fi
  # Only network metadata and our explicit fixture log tag; never full logcat/runner arguments.
  python3 - "$diagnostics" "$work/host/endpoint-addr.json" <<'PYDIAG'
import json, subprocess, sys
from pathlib import Path
out = Path(sys.argv[1])
try:
    doc = json.loads(Path(sys.argv[2]).read_text())
    (out / 'host-routes-final.json').write_text(json.dumps({'addrs': doc.get('addrs', [])}, indent=2))
except (OSError, ValueError):
    pass
commands = {
    'runner-addresses.json': ['ip', '-j', 'address', 'show'],
    'runner-routes.json': ['ip', '-j', 'route', 'show'],
    'emulator-addresses.txt': ['adb', '-e', 'shell', 'ip', 'address', 'show'],
    'emulator-routes.txt': ['adb', '-e', 'shell', 'ip', 'route', 'show'],
    'emulator-fixture.log': ['adb', '-e', 'logcat', '-d', '-s', 'KauswayFixture:I', '*:S'],
    'native-events-final.log': ['adb', '-e', 'logcat', '-d', '-s', 'KauswayNative:I', 'KauswayFixture:I', '*:S'],
}
for name, command in commands.items():
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=5)
        (out / name).write_text(result.stdout + result.stderr)
    except (OSError, subprocess.TimeoutExpired) as error:
        (out / name).write_text(type(error).__name__)
PYDIAG
  # Host logs never contain invite tokens, but generated links are deliberately not printed.
  for log in host origin udp; do
    [ ! -f "$work/$log.log" ] || cp "$work/$log.log" "$diagnostics/$log.log"
  done
  if [ -f "$work/host.log" ]; then tail -n 100 "$work/host.log" || true; fi
  rm -rf "$work"
  exit "$result"
}
trap cleanup EXIT
readiness=(python3 "$root/scripts/android/wait-emulator-network.py" --output "$diagnostics/network-readiness.json")
if [ -n "${KAUSWAY_EMULATOR_INTERFACE:-}" ]; then
  readiness+=(--interface "$KAUSWAY_EMULATOR_INTERFACE")
  diagnostic_args+=("-Pandroid.testInstrumentationRunnerArguments.kauswayExpectedInterface=$KAUSWAY_EMULATOR_INTERFACE")
  if [ "$KAUSWAY_EMULATOR_INTERFACE" = eth0 ]; then
    readiness+=(--disable-wifi)
  fi
fi
# CI has already verified this boot. Direct invocations still prepare their own network.
if [ "${2:-}" != --network-prepared ]; then
  "${readiness[@]}"
fi
# Select the real runner route once for both invitations and the echo preflight.
runner_ip=$(python3 "$root/scripts/android/rewrite-emulator-invite.py" \
  --select-runner-route "$diagnostics/invitation-route.json")
mkdir -p "$work/www"
head -c 1048576 /dev/urandom > "$work/www/movie.bin"
python3 "$root/scripts/ci/range-origin.py" 18096 "$work/www" > "$work/origin.log" 2>&1 &
pids+=($!)
# Isolate the fixture from configuration left by earlier validation steps.
export KAUSWAY_CONFIG="$work/config.toml"
export KAUSWAY_RELAY_URL=none
if [ "${KAUSWAY_ANDROID_DIAGNOSTICS:-0}" = 1 ]; then
  diagnostic_args+=("-Pandroid.testInstrumentationRunnerArguments.kauswayDiagnostics=true")
  export RUST_LOG='kausway_host=debug,kausway_transport=debug,iroh::endpoint=debug,iroh::socket=debug,netwatch=debug,noq_udp=debug'
fi
bin="${CARGO_TARGET_DIR:-$root/rust/target}/debug/kausway-host"
"$bin" serve --data-dir "$work/host" --origin http://127.0.0.1:18096 --control-listen off > "$work/host.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 100); do
  [ -s "$work/host/endpoint-addr.json" ] && break
  sleep 0.1
done
test -s "$work/host/endpoint-addr.json"
# Record reachable-address hints without copying the invitation or token.
python3 - "$work/host/endpoint-addr.json" <<'PYADDR' > "$diagnostics/host-routes.json"
import json, sys
with open(sys.argv[1]) as source:
    address = json.load(source)
print(json.dumps({"addrs": address.get("addrs", [])}, indent=2))
PYADDR
if [ "${KAUSWAY_ANDROID_DIAGNOSTICS:-0}" = 1 ]; then
  python3 "$root/scripts/android/emulator-diagnostics.py" --directory "$diagnostics" \
    --endpoint "$work/host/endpoint-addr.json" --host "$bin" --ready "$work/observer-ready.json" \
    > "$diagnostics/observer-launch.log" 2>&1 &
  observer_pid=$!
  for _ in $(seq 1 50); do
    [ -s "$work/observer-ready.json" ] && break
    kill -0 "$observer_pid" 2>/dev/null || break
    sleep 0.1
  done
fi
# Check bidirectional, QUIC-sized UDP separately from authentication and proxying.
python3 "$root/scripts/android/emulator-udp-probe.py" \
  --ready "$work/udp-ready.json" --stats "$diagnostics/udp-probe.json" > "$work/udp.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 100); do
  [ -s "$work/udp-ready.json" ] && break
  sleep 0.1
done
test -s "$work/udp-ready.json"
probe_routes=$(python3 - "$work/udp-ready.json" "$runner_ip" <<'PYPROBE'
import json, sys
from pathlib import Path
port = json.loads(Path(sys.argv[1]).read_text())['port']
print(f'{sys.argv[2]}:{port}')
PYPROBE
)
# Translate address hints in the invitation; do not race the host's address-file writer.
cd "$root/sdks/android"
# Phone and TV both verify app-side UDP reachability and the native SDK before
# testing the companion service. "companion" remains an isolated local rerun.
if [ "$mode" != companion ]; then
  invite=$("$bin" invite --data-dir "$work/host" --label 'Android SDK integration' | python3 "$root/scripts/android/rewrite-emulator-invite.py" --runner-ip "$runner_ip")
  ./gradlew :kausway-client:connectedDebugAndroidTest "-Pandroid.testInstrumentationRunnerArguments.kauswayInvite=$invite" \
    "-Pandroid.testInstrumentationRunnerArguments.kauswayUdpProbe=$probe_routes" "${diagnostic_args[@]}"
fi
# A separate invitation: the SDK test has already consumed its single-use token.
invite=$("$bin" invite --data-dir "$work/host" --label 'Android companion integration' | python3 "$root/scripts/android/rewrite-emulator-invite.py" --runner-ip "$runner_ip")
./gradlew :companion:connectedDebugAndroidTest "-Pandroid.testInstrumentationRunnerArguments.kauswayInvite=$invite"
