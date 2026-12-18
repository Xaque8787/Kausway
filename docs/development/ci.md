# Branch-independent CI and development artifacts

Push to any source branch or open/update a pull request. Pushes to the generated
`gh-pages` branch are excluded. **Build Validation** runs the
required tests and development builds, including on main. A branch need not be
named `work`. GitHub normally validates the final commit of a push, not every
intermediate commit pushed together.

There are initially no path-based exclusions: even documentation-only pushes run
the complete graph. Development runs can cancel superseded runs on the same ref;
active main runs are not canceled by newer pushes. GitHub concurrency is not a FIFO
queue, so pending main runs can still be superseded. Missing/canceled evidence
never qualifies a commit for publication.

## Required graph and summary

`scripts/ci/validation-policy.json` explicitly lists:

- Rust formatting, lint, tests, suite integration and generated Python client-binding integration.
- Minimum supported Rust compiler check.
- Jellyfin plugin build/tests and development packaging.
- Combined Jellyfin image build/smoke test.
- Linux AMD64/ARM64 and Android ARM64/ARMv7 binaries, plus native macOS ARM64/Intel and Windows x64 host builds, extracted-package acceptance and checksums.
- Managed Jellyfin acceptance on all five native host targets. The Linux x64 job
  consumes the same ZIP uploaded by the plugin job. A local HTTP catalog exercises
  checksum rejection, incompatible ABI filtering, fresh installation, dashboard
  access, pairing, an upgrade across assembly versions and reconnection after
  recreating Jellyfin with its existing `/config` volume. Standalone runs of
  Development binaries build the ZIP locally using the same packager.
- Android SDK, independent consumer and real-host emulator checks.
- Apple SDK device/simulator/macOS libraries, Swift consumers and real-host simulator checks.
- AMD64/ARM64 suite containers and Alpine/Ubuntu embedding tests.
- Complete suite/client release candidate inventories and payload validation.

The parent workflow calls reusable binary, Android and container workflows. The
container job reuses the verified Linux binary archives from the same run instead
of compiling the suite again. A failed-jobs rerun can use a successful binary
artifact from an earlier attempt of that same run/source; attempts remain separate
and the newest verified available attempt is selected explicitly.

The stable **Validation summary** job runs with `if: always()` after all required
jobs. Every required result must be `success`: failure, cancellation, skip or a
missing result fails the summary. There are no inferred skip exceptions. Changes
to required jobs must update both the workflow graph and policy; contract tests
check that they agree.

The summary artifact is named:

```text
validation-summary-<full-sha>-run<id>-attempt<number>
```

Its JSON records workflow identity, exact SHA/ref/event/run/attempt, all required
outcomes and overall success. Failed summaries also upload evidence when possible.
An absent report is not success. If the entire run is canceled, an earlier green
job or saved report does not make that run successful.

The manual publisher queries the expected trusted main workflow run for the
candidate SHA and its applicable completed attempt, verify overall run success,
and inspect this policy/evidence. It must not trust a similarly named check from
another workflow or merely accept an artifact filename. PR checks use GitHub's
synthetic merge SHA; they do not replace validation of the resulting main commit.
The summary check is the intended stable branch-protection entry once configured;
this change does not edit repository protection settings.

## Android emulator networking

Each disposable CI emulator has a 60-second network setup window. The launcher
targets its ADB serial and checks which service can bring up `eth0`. On images
advertising telephony data it requests `svc data enable` before disabling Wi-Fi.
On images without that feature it requests `ip link set dev eth0 up` if the
interface is down. This request can be denied. The launcher never requests root,
sets a static IP or injects a default route.

Setup runs `svc wifi disable` and checks both the Wi-Fi service and the saved
`wifi_on` setting. It can repeat the request at five-second intervals if Wi-Fi
stays enabled or returns. If Wi-Fi is off and `eth0` is still down without an
address after 12 seconds, setup makes one recovery attempt. It cycles cellular
data only if the initial enable request succeeded. Otherwise it repeats the
activation request where supported. Before starting a fixture, `eth0`
must retain a usable IPv4 address and be Android's active default interface with
an IPv4 default route for three seconds. An address on `eth0` alone is insufficient:
Android can still select `wlan0` while both interfaces have addresses. The emulator
`-feature -Wifi` option did not reliably prevent that selection, so setup uses
Android's Wi-Fi control explicitly.

A missing interface, default-network change, address change or failed ADB query
resets that readiness period. An unrecognized connectivity report fails closed.
The SDK instrumentation also checks the app's active default interface, usable
IPv4 address and default route before native initialization. Android may label
the emulator's `eth0` network as cellular; the gate checks the interface and route,
not the transport label. It does not require public internet access.

The tests still use real UDP/Iroh connections, check 1200-byte UDP reachability,
and exercise SDK network-refresh and pairing-cancellation calls. They do not
automatically retry failed pairing or extend its deadline. Physical Wi-Fi/mobile
handover remains a separate device acceptance test.
The fixture selects the runner's IPv4 source/interface with a kernel route lookup
(no packet is sent by that lookup). Both SDK and companion test invitations retain
only that real address and its advertised UDP listener port. The host identity,
token and other invitation fields are preserved. An absent or ambiguous advertised
listener fails setup; it does not fall back to another address.

This isolates the emulator's UDP return mapping from simultaneous probes through
the special `10.0.2.2` alias, runner address and Docker bridge. The 1200-byte UDP
preflight must succeed through the same selected runner address. This is a
fixture-only experiment: it does not change normal invitation generation or
production client address selection. It does not by itself prove the cause of
the intermittent handshake timeout.

For a manually started emulator, `scripts/android/emulator-e2e.sh` accepts any
usable IPv4 interface by default with a 30-second deadline. Set
`KAUSWAY_EMULATOR_INTERFACE=eth0` to require the same network checks as CI,
including disabling virtual Wi-Fi. Direct shell runs never cycle data or
replace the emulator. A different requested
interface must also be the active default interface, but does not change Wi-Fi.
Failure diagnostics in `network-readiness.json` include the requested interface,
parsed default network/interface/IPv4-route status, Wi-Fi disabled status,
observed stability duration and last address-query output. `wifi_disable_attempts`
retains command exit codes, fixed error classifications and timing. The bounded
`setup_history` retains the observed Wi-Fi service state, legacy `wifi_on` setting
and active default network, so a rejected request and a later state change can
be investigated. Full Wi-Fi status/SSID information and connectivity dumps are
not saved.

### Android emulator startup

The Android workflow installs the phone/TV images and uses the CI-only
`scripts/android/run-emulator.py` launcher for each emulator. The launcher creates
an isolated temporary AVD home per boot and verifies the AVD configuration/registration at an explicit
data path before launching. This prevents `avdmanager`
silently falling back to another home on a fresh runner. It then waits for
the selected ADB transport, boot completion and responsive package/settings
services to remain ready for at least three seconds. The boot deadline is ten
minutes. Setup then has a separate one-minute deadline to dismiss the keyguard,
disable all three animation settings, read those settings back and confirm
readiness again.

Only fixed idempotent setup operations recover from transient ADB disconnects or
timeouts. An unexplained empty ADB status 255 is also treated as a bounded startup
transport failure. Permission errors, other command errors and incorrect settings
readback fail setup. Only a network readiness timeout allows a second boot.
After confirmed cleanup the launcher creates a fresh AVD with the same profile,
image and port. A second timeout fails the job. GitHub warnings flag recovery
and recreation. Once network readiness passes, the launcher executes the
acceptance script once and preserves its failure status even if cleanup also
fails. Pairing, Range, lifecycle and companion failures cannot initiate a retry.

The launcher owns a separate emulator process group and cleans it up even when ADB
is unavailable, then waits for the serial and console/ADB ports to disappear.
An already registered emulator or occupied selected port prevents a new launch.
The existing phone-to-TV ADB reset remains in place.

Download the usual Android test-results artifact and inspect
`android-emulator-diagnostics/all/` for phone or `companion-tv/` for TV.
Each `attempt-1/` or `attempt-2/` directory refers to a boot within one GitHub
run attempt. `startup.json` records emulator and image revisions, readiness
probes, setup verification, whether acceptance started, exit status and cleanup.
`network-readiness.json` includes link flags, IPv4 addresses, default network
transitions and the blocking condition. `network-recovery.json` records the
activation method, timing and command results. The raw
`emulator-startup.log` is frozen before application tests start; no application
logcat or invitation arguments are added to startup diagnostics. These files are
retained even if startup fails before the usual network/test fixture can run.
The API levels, CPU architectures, hardware profiles, GPU options and application
tests are unchanged.

### Android connection diagnostics

CI sets `KAUSWAY_ANDROID_DIAGNOSTICS=1` for the emulator fixture. This enables an
internal JNI diagnostic hook from the SDK's instrumentation tests. Normal SDK
initialization leaves it disabled; the public Kotlin API and pairing timeout are
unchanged. There are no new dependency versions or automatic test retries.

Download `android-sdk-test-results-<sha>-run<id>-attempt<n>` and inspect
`android-emulator-diagnostics/all/acceptance/` for the phone or
`companion-tv/acceptance/` for TV:

- `native-events.log` and `native-events-final.log`: native Iroh/QUIC event
  locations, classified socket errors, socket addresses, native operation
  boundaries and SDK test stages. Android network callbacks also record the
  active network, interface, addresses and routes at the time of the event.
- `host.log`: host-side connection/handshake diagnostics from the fixture.
- `invitation-route.json`: selected runner interface and IPv4 address; compare
  with the original advertised addresses in `host-routes.json`. Invitations and
  authorization tokens are not copied into these files.
- `host-udp-metadata.jsonl`: source/destination IPs and ports, timestamps and UDP
  lengths for the host's advertised listener ports. Compare this with the echo
  probe: it observes traffic at the actual Iroh ports.
- `environment.json`: commit/run identity, runner image, emulator/Android/ADB
  versions and host/JNI library hashes for comparisons between runs.
- `observer-status.json` and `*-status.log`: collection failures, missing tools
  or permissions, and observer exit status. A missing capture is not evidence
  that no packets arrived.

The native logger drops raw messages, application payloads, URLs, error text and
span fields. It records allowlisted network fields and fixed error categories,
with event source locations for looking up the corresponding upstream code.
Packet capture is restricted to the host UDP ports and persists only parsed
headers/lengths, not payloads or pcap files. Native output is capped at 10,000
events; packet capture is capped at 5,000 packets or ten minutes. Existing test
failures retain their original exit status even if collection is unavailable.

For a local emulator, enable the same collection with:

```sh
KAUSWAY_ANDROID_DIAGNOSTICS=1 bash scripts/android/emulator-e2e.sh
```

Companion acceptance uses framework IPC from the separate test application's
consumer activity to report HTTP status, byte count, UID/process and window
focus. It still checks that another application owns the foreground window,
the companion service stays foreground, and saved pairing reconnects. The
consumer has its own task and acknowledges teardown before the companion
activity closes, including after assertion failures; a separate test exercises
that failure path. D-pad checks wait for the companion window and a hidden
keyboard, then verify each individual focus transition.

For UI failures, inspect `KauswayFixture` events in `emulator-fixture.log` or
the companion test's logcat report. `companion_ui`, `consumer_callback` and
`companion_test_evidence` record lifecycle, focus, control availability and
service phase, without form contents, invitation extras or raw UI hierarchies.
Evidence is captured before activity/task cleanup as well as on test failure.
`home_input` records the input API's return value; acceptance requires the
observed background lifecycle and loss of focus, even if that value is false.

The packet observer uses `tcpdump`, with noninteractive `sudo` where needed.
CI installs it if missing. Local collection reports unavailable capture tools or
permissions in its status files while retaining the test's own result.

## Download artifacts

Open **Actions → Build Validation → desired commit → Artifacts**. Artifact names
include commit and run/attempt identity. Binary groups additionally identify suite
development version and target; manifests include each binary's actual track version.

| Artifact prefix | Contents |
| --- | --- |
| `development-kausway-...-<target>-run...-attempt...` | Suite/component `.tar.gz` archives (Windows host: `.zip`), notices, manifests and checksums |
| `client-ffi-python-x86_64-linux-gnu-...` | Generated Python module, matching native library, example, checksums and provenance; uploaded after real-host binding tests |
| `apple-sdk-development-...` | Swift package, universal macOS/simulator and ARM64 device XCFramework, independent Xcode consumer, notices and provenance; uploaded after Apple acceptance |
| `android-sdk-development-...` | AAR/POM, native libraries, sample APK and provenance; uploaded before emulator testing |
| `android-companion-development-...` | Phone/TV companion debug APK, checksums, notices and provenance; uploaded before emulator testing |
| `android-sdk-test-results-...` | Phone/TV test reports and `android-emulator-diagnostics/<mode>/`, retained even when tests fail |
| `kausway-android-sdk-...` | SDK files, unsigned release companion APK and usage guide, uploaded only after phone/TV emulator success |
| `development-jellyfin-plugin-...` | Plugin ZIP, checksum inventory and provenance |
| `jellyfin-managed-native-<target>-...` | Native managed-plugin TRX results and filtered host logs; no token, identity or pairing files |
| `jellyfin-managed-test-results-...` | Real Jellyfin managed-host integration log, retained after Linux x64 acceptance |
| `development-suite-image-amd64-...` / `arm64-...` | Tested Docker image archive, checksum and provenance |
| `validation-summary-...` | Aggregate validation evidence |
| `release-candidate-suite-...` / `release-candidate-client-...` | Complete verified release-layout candidates; not published releases |

The existence of a build artifact is not proof the whole validation passed. Check
the summary, especially for early SDK artifacts. Diagnostics/corrected-lock/format
artifacts are labeled separately and identify their run too. Typical build artifacts
are retained for 14 days; summaries for 30 days, subject to repository settings.

Release-candidate assembly waits for Apple SDK validation as well as binary, plugin
and Android validation. The Client candidate includes `kausway-client-apple-<version>.tar.gz`,
assembled from the matching tested Apple development artifact. Only metadata and
checksums change; the native libraries, Swift/generated code and notices are retained.
Python bindings remain development-only. See [release packaging](release-packaging.md).

Binary `BUILD-INFO.json` includes `ci`; SDK/plugin/image payloads include a
`BUILD-INFO.<kind>.json` with CI identity, versions, target, dirty-source flag and
per-file hashes. Actions archive digests and the payload's checksums serve different
layers. Use the payload checksum files after extracting the downloaded Actions ZIP.

For the Linux Python binding artifact, see the
[client bindings guide](client-bindings.md). It is a development library for
foreign-language validation, not an Apple SDK or a published Python package.

## Test an image locally

Download the image matching your CPU, extract the Actions ZIP, then:

```sh
sha256sum -c kausway-suite-amd64.docker.tar.gz.sha256
docker load -i kausway-suite-amd64.docker.tar.gz
```

The loaded name is `kausway-suite:test`. A Compose service can use:

```yaml
image: kausway-suite:test
pull_policy: never
```

These are single-platform Docker archives, not pullable registry tags. Load the
archive separately on each Docker engine. No development image is pushed to GHCR.

To build locally from a downloaded **8.2-or-newer binary artifact**, extract its
ZIP into a directory, use the matching source checkout and full SHA, then:

```sh
python3 scripts/packaging/stage-container-artifact.py \
  --artifacts /path/to/extracted-binary-artifact \
  --target x86_64-unknown-linux-musl --commit <full-source-sha> \
  --output /tmp/kausway-image-context
docker build -f deploy/standalone/runtime.Dockerfile \
  --build-arg VCS_REF=<full-source-sha> \
  -t kausway-suite:local /tmp/kausway-image-context
```

The helper verifies checksums, payload inventory, source, versions, architecture,
static linkage and notices before staging. In Actions it additionally requires the
same repository/ref/event/run and a valid current-or-earlier attempt. Dirty-source
artifacts are rejected by default. `--allow-dirty` exists for explicit local testing
of uncommitted builds and is prohibited in Actions.

Source builds remain available through `deploy/standalone/Dockerfile`; see the
[Docker guide](../integrations/docker-suite.md). Neither local path publishes images.

## Manual development builds

**Development binaries**, **Android SDK**, **Apple SDK**, and **Development containers** also have
manual dispatch. Select the branch/tag to build. A standalone manual container run
builds from repository source; calls from Build Validation use the same-run binary
artifacts. Component-only runs do not replace the parent validation summary.

GitHub generally requires a workflow to exist on the default branch before showing
its Run workflow button. Automatic parent calls work on development branches before
that merge. Use the automatic Build Validation artifacts in the meantime.

## Publication boundary

These development workflows have read-only repository permissions and no registry
login/push or GitHub Release steps. **Publish release** is the only publisher:
manual dispatch on main, with selected tracks and successful exact-commit main
validation. The legacy Binaries and container publishers are removed. Main pushes
and tag pushes produce no final publication. See [publication and recovery](publishing.md).

Real-phone/media-server acceptance testing remains a documented manual exercise,
not an additional approval or checklist gate in this CI graph.
