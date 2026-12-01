# Client UniFFI bindings

The `rust/crates/kausway-client-ffi` library wraps the existing client engine for
foreign-language consumers. It does not start a host, manager, admin UI, or child
process. Android continues to use its existing JNI/Kotlin SDK. Neither that SDK
nor the client engine is replaced by this crate.

The generated Python interface on Linux proves the language boundary. The
[Apple SDK](../../sdks/apple/README.md) adds a Swift wrapper,
XCFramework packaging and macOS/iOS Simulator CI. Neither is a companion
application; the Python artifact is not a supported public Python package.
Building an application remains separate from developing an SDK.

## Build and validate

Requirements: Linux x86-64/glibc, the repository's pinned Rust toolchain, Python
3.11 or newer, and the normal native build prerequisites. No pip dependencies,
Apple account, Android signing credentials or public DHT/relay services are
required for the local integration test.

From the repository root:

```sh
python3 scripts/ffi/build-python.py --output "$PWD/dist/client-ffi-python"
```

Use a new or empty output directory. The command validates versions, builds the
native library, generates Python with the matching UniFFI generator, builds a real
host, runs the foreign-language integration test, and stages a development
artifact. It honors `CARGO_TARGET_DIR`. It does not publish or bump versions.

The Build Validation workflow runs this command inside its required Rust job and
uploads `client-ffi-python-x86_64-linux-gnu-<sha>-run<id>-attempt<n>` only after it
passes. A failure contributes to the Rust job's failure and therefore to the
existing validation summary. The Python artifact remains outside the Client release
inventory; Apple SDK release packaging uses its separately validated Swift package
and XCFramework artifact.

The artifact contains a generated module and matching `.so`, a runnable example,
checksums, source/run identity and dependency notices. It is a debug-profile
Ubuntu 24.04 validation build. It requires a compatible glibc system and the same
architecture; it is not the existing static musl CLI and cannot be copied into
Alpine or another platform's Python installation.

For a local native check:

```sh
cargo test --manifest-path rust/Cargo.toml --locked -p kausway-client-ffi
cargo check --manifest-path rust/Cargo.toml --locked -p kausway-client-ffi --features bindgen
```

The library uses exactly UniFFI 0.33.0. The optional `bindgen` feature enables the
repository-local `kausway-uniffi-bindgen` executable using that same dependency;
it is a development tool, not a distributed suite executable. Ordinary engine,
host and Android builds do not depend on UniFFI. Keep the generated source and
native library from the same build together; never substitute a globally
installed generator or an unrelated `.so`.

## Initial integration contract

The names below are from the generated Python interface. Swift has its own naming
and an application-facing wrapper in the Apple SDK.

```python
import kausway_client_ffi as kausway

config = kausway.default_client_config("/absolute/app-private/kausway-client")
config.device_name = "My application"
client = await kausway.Client.initialize(config)
try:
    await client.notify_network_change()
    await client.pair(invitation_url_or_short_code)
    connection = await client.start_proxy(None)
    # Make application HTTP requests using the ENTIRE connection.proxy_url.
finally:
    client.cancel_pairing()
    await client.shutdown()
```

`initialize` is an asynchronous named constructor; Python does not use a
synchronous `Client(...)` constructor. UniFFI's Tokio compatibility runtime drives
the Rust engine. The embedding application need not create a Tokio runtime,
install process-wide logging, or let the library handle its terminal signals.

### Configuration and storage

`default_client_config(path)` uses device name `Kausway client`, default Iroh
relays, Mainline DHT enabled, no gateways and a ten-second discovery deadline.
`RelayConfig.DEFAULT()`, `DISABLED()` and `CUSTOM(url=...)` make relay selection
explicit. Rendezvous is a separate configuration: `RendezvousConfig(dht=...,
gateways=[...], timeout_seconds=...)`. Discovery has a 1–30 second deadline;
the engine's host connection deadline is separate. Full invitation URLs bypass
discovery, and saved pairings reconnect without resolving their original code.

Use an absolute path to a dedicated application-private directory. One live
client owns each directory, including across the CLI and bindings. The library
retains the engine's private identity, atomic saved-host writes and directory
locking. Do not ship, log, or cloud-sync `client.key` or `host.json`. Choosing
the correct sandbox directory and backup policy belongs to the application SDK.
The general binding cannot verify that an arbitrary absolute directory is
actually private to an application.

### Pairing, progress and cancellation

`pair(input)` accepts the current invitation URL or K1 short code and returns
`PairingResult(host_id, transport_policy)`. It uses the existing protocol and
authorization. Failed pairing retains a previously saved host, although pairing
stops an existing proxy before connecting to the new host. If the host accepts
pairing but saving fails, the invitation may be consumed; fix storage and obtain
a fresh invitation.

Poll synchronous `pairing_stage()` while pairing is pending: it returns
`RESOLVING`, `CONNECTING`, or `None`. `cancel_pairing()` is also synchronous and
does not wait behind pairing. Request cancellation once pairing has started;
it does not pre-cancel a future operation. Await the pending operation to observe
its structured cancellation result.

The generated Python asynchronous bridge also releases its Rust future when a
Python task is cancelled; this is tested. Do not assume cancellation rolls back
a host-side authorization or file write that already completed. Prefer explicit
`cancel_pairing()` and await completion when managing an active pairing flow.
Swift task cancellation uses an explicit SDK cancellation bridge and has its own
consumer tests; it is not inferred from this Python test.

### Proxy, status and lifecycle

`start_proxy(None)` means automatic loopback port with capability URL protection.
For explicit options use `ProxyOptions(port=0, protect_url=True)`. Binding is
always on `127.0.0.1`. Setting `protect_url=False` intentionally allows other local
apps to use the root URL; that is a consumer choice, not the embedded default.
A selected occupied port fails. Identical running options reuse the listener;
different options require `stop_proxy()` first.

`status()` reports state, authorization, path, RTT, transport policy/enforcement,
proxy URL and last error. String values preserve the engine's representation;
consumers must tolerate future unknown values. Full status may wait behind a
pending pairing or session connection. Use `pairing_stage()` for pairing progress.

`notify_network_change()` can run during pairing and must not be placed behind
an application lifecycle mutex that pairing holds. The Apple SDK owns its
platform-specific networking integration and separate tests. This binding itself does
not register platform application callbacks.

`forget_pairing()` stops the proxy and deletes the saved host, retains client
identity, and does not revoke the device on the host. Await `shutdown()` to cancel
pairing, close sessions/listeners and release the directory lock. It is safe to
call shutdown repeatedly. Dropping the last binding reference schedules best
effort cleanup; garbage collection or abrupt process termination is not an
awaitable shutdown guarantee. Long-running operations hold their object alive;
explicitly cancel them instead of relying on GC. No new wrapper mutation lock is
added; lifecycle serialization stays in the existing engine.

### Errors and application HTTP integration

Operations raise `ClientError.Failure` with a typed `ErrorCode`, message and
optional `server_code`. Authorization rejections retain their protocol code.
Discovery not-found, timeout, expiry, invalid-record and unavailable errors remain
distinct. Expired, already-used and otherwise invalid host tokens are not
distinguishable under protocol v1; the bindings do not invent that distinction.
Never log invitation inputs, short codes, protected proxy URLs or secret files.

Pairing does not replace application login. The proxy preserves the engine's
HTTP behavior: Range and WebSockets are supported, but redirects, cookies and
media manifests are not rewritten. Applications must retain the protected path
and account for root-relative/absolute resources. See the existing
[Android integration explanation](../android/README.md#url-compatibility-limits)
for these shared HTTP constraints; its Android configuration snippets do not
apply to Apple applications.

## Validation and future SDKs

The Python test loads the generated native library directly and uses a real host
and local HTTP origin. It covers structured errors, single-use invitations,
short-code discovery through a local Pkarr gateway, saved-state reconnect,
protected/root proxies, requested/occupied ports, concurrent Range requests,
identity retention, cancellation during discovery and connection, Python task
cancellation, network refresh during pairing, shutdown and lock release.
Existing native engine tests continue to cover local DHT and broader transport
behavior. Passing this test does not establish Apple platform support or
physical-device networking/background behavior.

The crate belongs to the **Client** version track via
`scripts/releases/components.toml`; `releases.toml` remains the source of version
truth. A version bump is not required just to experiment on a development branch.
Before a new publication, choose the next Client version and synchronize as
usual. The Apple SDK is registered under Client, with separate build/test wiring
and a single verified SDK archive in the Client candidate inventory. It becomes
available in Releases only after an explicit Client publication. No Apple companion
app or published Python package is included.
