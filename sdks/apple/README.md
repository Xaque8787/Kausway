# Kausway Apple client SDK

Embed the Kausway client in an existing iOS or macOS application. The SDK owns a
Rust client engine through UniFFI and exposes a Swift asynchronous API. It does
not start a host/manager/admin executable or provide a companion app, login screen,
media player, or application UI. Android retains its separate JNI/Kotlin SDK.

The SDK follows the **Client** release track in `releases.toml`. Client releases
produced by the updated publisher include one `kausway-client-apple-<version>.tar.gz`
containing the Swift package, all supported XCFramework slices, matching generated
bindings, consumer tests and notices. Older Client releases may not have this asset;
until a release containing it is published, use a validated CI development artifact.
The Python bindings remain a separate development validation artifact.

## Platforms and requirements

| Platform | Native library | Validation |
| --- | --- | --- |
| iOS 15+ device | ARM64 | Cross-build and independent consumer link without signing; no physical-device execution |
| iOS Simulator | ARM64 and x86-64 | Both consumers built/linked; real-host SDK tests run on the GitHub runner's simulator architecture |
| macOS 12+ | ARM64 and x86-64 | Both consumers built/linked; real-host Swift tests run on the runner's native architecture |

Use Xcode 16+/Swift 6. The package uses Swift 5 language mode with Swift concurrency.
Device and simulator ARM64 are distinct XCFramework slices. Catalyst, tvOS,
watchOS and visionOS are not included. The Linux Swift test path is internal
validation, not a distributed Linux Swift SDK.

Building these libraries and running simulator tests needs no Apple developer
account, team, signing key or provisioning profile. Installing your own app on a
physical Apple device follows that application's normal signing process.

## Download and add to an application

For a published SDK, open [Client releases](https://github.com/Xaque8787/Kausway/releases),
choose the desired **Client** release, and download its Apple SDK `.tar.gz` and
adjacent `.sha256`. Verify that checksum before extracting the archive. Its top-level
directory is `kausway-client-apple-<version>/`; keep that directory intact, including
its sibling licenses and provenance files, when vendoring the SDK.

For development, after the exact commit's **Build Validation** passes, download
`apple-sdk-development-<sha>-run<id>-attempt<n>` from its Actions artifacts and
extract the Actions ZIP. Both download forms have the same package layout below.
From the extracted SDK root, verify the internal inventory:

```sh
shasum -a 256 -c SHA256SUMS
```

The artifact includes:

```text
KauswayClient/
    Package.swift
    Sources/KauswayClient/            # Application-facing Swift SDK
    Generated/Swift/                 # Matching generated UniFFI Swift bindings
    Generated/Headers/               # Generated C interface, not a public C SDK
    Artifacts/KauswayClientFFI.xcframework/
    Tests/KauswayClientTests/
    release-version.properties
Consumer/                            # Independent Xcode SDK acceptance fixture
licenses/
BINDINGS.json
BUILD-INFO.apple-sdk.json
SHA256SUMS
```

In Xcode, choose **Add Package Dependencies → Add Local**, select the extracted
`KauswayClient` directory, and add the `KauswayClient` product to your app target.
An application's own Swift package can instead declare a local `.package(path:
"Vendor/KauswayClient")` dependency and reference its `KauswayClient` product.
The repository's root is not a remote Swift package; do not add the repository
URL expecting SwiftPM to find a package in a subdirectory.

Keep the generated Swift, headers and XCFramework from the same artifact together.
UniFFI checks the native interface at runtime. Do not substitute binaries or
generated files from another build. Retain the supplied project and dependency
notices when redistributing; the native UniFFI dependency uses MPL-2.0.
`BUILD-INFO.apple-sdk.json` identifies the exact source run and hashes the payload.
Release packaging changes classification metadata and checksums while preserving
the compiled libraries, generated bindings, Swift sources and notices. The release's
outer `RELEASE-MANIFEST.json` binds the archive to that validation evidence.

## Initialize, pair and use the proxy

```swift
import KauswayClient

let storage = try KauswayConfiguration.applicationSupportDirectory(
    applicationIdentifier: "com.example.MyApplication"
)
let client = try await KauswayClient.initialize(
    configuration: KauswayConfiguration(storageDirectory: storage)
)
// Keep client in your application model/session owner for the connection's lifetime.

let pairing = try await client.pair(invitationURLOrShortCode)
let connection = try await client.startProxy()
let requestURL = connection.url.appendingPathComponent("System/Info/Public")
// Use requestURL with your application's HTTP client/player and existing authentication.
```

Call `pair` only for a new invitation or code. On later launches initialize with
the same storage directory and call `startProxy()` to reconnect. Full invitation
URLs bypass discovery; short codes resolve/decrypt the existing invitation and
use the same pairing authorization. Saved pairing does not require its old code.
Application login remains separate from Kausway pairing.

For example, a later application session reconnects without retaining an invitation:

```swift
let client = try await KauswayClient.initialize(
    configuration: KauswayConfiguration(storageDirectory: storage)
)
do {
    let connection = try await client.startProxy()
    // Retain client and use connection.url while this application session is active.
    // Await your application's HTTP/player work here.
    await client.shutdown()
} catch {
    await client.shutdown()
    throw error
}
```

Use the newly returned URL each time the proxy starts. Automatic ports and protected
paths can change; persist the pairing directory rather than an old loopback URL.
If no saved pairing exists, `startProxy()` reports `.notPaired`; present your app's
pairing flow. A failed attempt to pair a new host retains the previous saved host,
but stops the active proxy. Cancellation cannot undo pairing already accepted by
the host, and a storage failure after acceptance can consume a one-use invitation.

The default proxy uses an available port on `127.0.0.1` and a random protected URL
path. Preserve the **entire** returned URL and keep it out of logs. It is a local
credential, not just a host/port. Appending a resource with a leading slash or
using an origin-root URL can drop that path and return 403.

For explicitly unprotected compatibility with a root URL:

```swift
let connection = try await client.startProxy(
    options: ProxyOptions(port: 8097, protectURL: false)
)
```

This intentionally lets other local applications use that paired connection.
Binding remains loopback-only. An occupied port fails; it does not silently pick
another port. Stop the current proxy before changing port/protection settings.
HTTP headers, Range requests, responses and WebSocket upgrades use the existing
engine. Redirects, cookie scopes, HLS/DASH manifests and absolute/root-relative
media URLs are not rewritten. Adapt those in your application/server integration;
see the shared [HTTP compatibility constraints](https://github.com/Xaque8787/Kausway/blob/main/docs/android/README.md#url-compatibility-limits).
Actual player, browser and media-server behavior still needs application testing.

## Storage, networking and application configuration

Use a dedicated application-owned **Application Support** directory, not a cache
or temporary directory. The helper adds the explicit application identifier so
unsandboxed macOS apps do not accidentally share one global SDK directory. The
SDK creates that directory, excludes it from backup on Apple platforms, and the
engine retains private file permissions, atomic writes and exclusive ownership.
Do not copy identity/pairing into cloud sync or share one live directory with a
CLI instance. The library cannot prove that an arbitrary supplied URL is private
to your application; you choose its sandbox/container location.

Default configuration uses Iroh's default relays and Mainline DHT discovery with
a ten-second deadline. You can select `.disabled` or `.custom(url: ...)` relays
and set `RendezvousConfiguration(dht:gateways:timeoutSeconds:)` separately. The
discovery deadline is 1–30 seconds; host connection has its own engine deadline.
HTTP discovery gateways are accepted only for explicit loopback fixtures;
production gateways use HTTPS. Your relay selection does not select a discovery
gateway. Invitations and protected proxy URLs must never be logged.

Initialization always performs an initial network refresh. By default the SDK also
owns an `NWPathMonitor` and notifies the engine on path updates. Set
`monitorNetworkChanges: false` to disable that automatic monitor if your application
owns subsequent network-change notifications, and call
`try await client.notifyNetworkChange()` on changes. A refresh remains callable
during pairing. On application resume it is also reasonable to refresh explicitly.
Do not put refresh or cancellation behind a lock held by an awaiting pairing call.

Your application controls its Info.plist and entitlements:

- Permit the loopback HTTP requests made by your HTTP client/player. The SDK
  consumer fixture uses `NSAppTransportSecurity → NSAllowsLocalNetworking = YES`.
  Merge and test the appropriate policy for URLSession, WebKit and your player;
  the SDK does not globally enable arbitrary insecure loads.
- Include a meaningful `NSLocalNetworkUsageDescription` when accessing LAN peers
  directly. Handle any resulting permission interaction in your application.
- A sandboxed macOS app needs outbound network access and permission to accept
  incoming network connections for its loopback listener. Configure its App Sandbox
  `com.apple.security.network.client` and `.network.server` entitlements.

These settings do not change the host's configured HTTP origin or the encryption
and authentication of the Iroh connection.

## Progress, errors and cancellation

`pairingStage()` is synchronous and independent of pending lifecycle work. It
returns `.resolving`, `.connecting`, or nil. `status()` returns a snapshot with
state, authorization, path, RTT, transport policy/enforcement, proxy URL and last
error; it may wait behind pairing/session connection. Tolerate future unknown
string status values. One SDK client accepts one active pairing operation;
overlapping pairing calls fail with a configuration error.

Explicit `client.cancelPairing()` interrupts the active operation, which reports
`KauswayError.Failure` with `.cancelled`. Cancelling the Swift task awaiting `pair`
also requests engine cancellation and reports `CancellationError`. The SDK covers
the startup race where cancellation arrives before the engine creates its token.
Await the operation after requesting cancellation. Cancellation cannot undo a
host authorization or storage write that already completed.

The generated UniFFI 0.33 Swift bridge does not itself implement task cancellation.
Use the application-facing SDK rather than calling its generated native module
directly. Initialization cleans up if its caller was cancelled; other lifecycle
mutations/cleanup finish independently of caller cancellation. For example,
cancelling a task awaiting `startProxy()` is not a substitute for `stopProxy()`.
This keeps cleanup usable even from a cancelled UI task.

SDK errors preserve the typed `KauswayErrorCode`, message and optional host
`serverCode`. Discovery not-found/timeout/expired/invalid-record/unavailable remain
distinct. Protocol v1 does not distinguish expired host tokens from used or
otherwise invalid tokens. Do not infer a more specific cause from a generic 502
proxy response; inspect the host/origin and connection status as appropriate.

## Lifecycle and iOS limits

```swift
try await client.stopProxy()       // Keep identity and saved host.
try await client.forgetPairing()   // Stop proxy and forget host; retain identity.
await client.shutdown()           // Cancel pairing, stop proxy, close sessions, release storage.
```

Await `shutdown()` when the owner is finished; it is safe to repeat. It remains
usable from cancelled tasks. Pairing interrupted by shutdown reports `.closed`;
explicit `cancelPairing()` reports `.cancelled`, and Swift task cancellation
reports `CancellationError`. Forgetting locally does not revoke the device on
the host. Keep the client alive while using the proxy. Deinitialization stops
network monitoring and the binding schedules best effort cleanup, but garbage
collection/process termination does not guarantee an awaited shutdown.
Shutdown is terminal for that client object. Create a new client with the same
storage directory to reconnect afterward; only one live client may own the directory.

The SDK does not register background execution modes, create a VPN, or promise
an indefinitely running iOS proxy. iOS can suspend the embedding app; design
foreground/resume behavior accordingly and follow the rules of your app's actual
background capability. A future companion application would be a separate
project with its own lifecycle and UX decisions.

## Build and validate from source

Dependency notices can be checked before compilation, including on Linux:

```sh
python3 scripts/apple/build-sdk.py check-notices --output /tmp/kausway-apple-notices
```

Use a new output directory. This checks the locked dependency notices for all
five Apple targets without compiling or running the SDK. CI runs it before the
Xcode build; finalization bundles the same notices into the tested artifact.

On a Mac with Xcode and the pinned Rust toolchain, install the five targets listed
in `.github/workflows/apple-sdk.yml`, then from the repository root:

```sh
python3 scripts/apple/build-sdk.py build --output /tmp/kausway-apple-sdk
```

This produces an independent package and consumer in that output directory; it
does not commit generated source or change the working SDK directory's binaries.
Use the workflow's native Swift and simulator test commands before running:

```sh
python3 scripts/apple/build-sdk.py finalize --output /tmp/kausway-apple-sdk
```

Finalization makes `/tmp/kausway-apple-sdk-artifact`, excluding build caches and
test results. CI uploads it only after macOS acceptance, simulator acceptance,
both simulator and macOS consumer architectures compile/link, and an unsigned
iOS-device consumer build succeeds. Simulator execution builds the consumer and
its Swift package dependencies for the selected device with `ONLY_ACTIVE_ARCH=YES`.
A separate generic simulator build uses `ONLY_ACTIVE_ARCH=NO` for both architectures.
Tests use a real local host, genuine single-use tokens, encrypted short-code
records, loopback routing and a local gateway; no public DHT/relay is required.
Result verifiers reject skips or missing tests. SDK/XCTest artifacts require no
signing secrets and cannot be installed as a companion app.

Client release-candidate assembly waits for Apple validation, verifies this artifact's
commit/run/attempt, Client version, full file inventory, headers and native platform
slices, then creates the release archive. The manual publisher verifies that archive
again and promotes it without an Apple rebuild or Apple signing credentials. Android
APK signing leaves the Apple archive unchanged. Version bumps and publication remain
explicit release-preparation steps; creating an artifact publishes nothing.

The Linux Swift check proves the generated language bridge and wrapper contract,
not Apple deployment. Actual Apple validation comes from GitHub's macOS/Xcode
job. Even a green job does not prove physical-device LAN permissions, Wi-Fi/mobile
transitions, public DHT/relay reachability, suspension, or real media-player
compatibility. Those remain developer/device acceptance tasks. `BINDINGS.json`
records the exact Xcode, Swift, Rust, UniFFI and target identities for each build.
