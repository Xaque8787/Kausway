# Native standalone hosts and application supervision

The native-host milestone adds three **Suite** host-only targets:

| Machine | Target | Download | Executable |
| --- | --- | --- | --- |
| macOS Apple Silicon | `aarch64-apple-darwin` | `kausway-host-<suite-version>-aarch64-apple-darwin.tar.gz` | `kausway-host` |
| macOS Intel | `x86_64-apple-darwin` | `kausway-host-<suite-version>-x86_64-apple-darwin.tar.gz` | `kausway-host` |
| Windows x64 | `x86_64-pc-windows-msvc` | `kausway-host-<suite-version>-x86_64-pc-windows-msvc.zip` | `kausway-host.exe` |

Until the next Suite publication, use the matching `development-kausway-...` Actions
artifact. Development filenames include `-dev.g<commit>`. Each download includes
notices, instructions, a manifest and adjacent SHA-256 checksum. These targets ship
only the host; manager/admin and combined suite bundles remain Linux-only. Windows
ARM64 and iOS hosts are outside this milestone. The Apple client SDK remains on the
separate **Client** release track.

macOS builds target macOS 12+ and Windows builds target Windows 10+ with the MSVC
CRT statically linked. CI executes the extracted hosts on macOS 15 (each native
architecture) and Windows Server 2022 x64; this does not prove execution on every
older supported OS version. Pure-Python publisher checks verify Mach-O/PE architecture,
system-library dependencies and archive integrity without executing foreign code.

## Signing and trust

macOS binaries are ad hoc signed after compilation. CI verifies the final signature
before packaging and again after extraction; the publisher verifies the embedded
SHA-256 code-page hashes. They are not Developer ID signed or notarized and carry
no Apple publisher identity. Windows executables are unsigned; no Authenticode
certificate or signing secret is required.

A future supervising plugin can launch these executables, but launching a child
process does not bypass Gatekeeper, quarantine, Defender or enterprise application
policies. Downloaded hosts may need operator approval before unattended use. Verify
the release checksum and surface any OS launch refusal clearly. Do not silently
remove quarantine or disable security controls.

## Run a host

Extract the archive into an application/binaries directory and keep persistent data
outside it. On macOS or Linux:

```sh
./kausway-host serve --config "$HOME/kausway/config.toml" \
  --data-dir "$HOME/kausway/host" --origin http://127.0.0.1:8096 \
  --control-listen 127.0.0.1:0
```

In Windows PowerShell:

```powershell
.\kausway-host.exe serve --config "$env:LOCALAPPDATA\Kausway\config.toml" `
  --data-dir "$env:LOCALAPPDATA\Kausway\host" --origin http://127.0.0.1:8096 `
  --control-listen 127.0.0.1:0
```

Windows files inherit their directory ACL. Use a directory readable/writable only
by the hosting account and authorized administrators; configure that ACL before
launching, especially for a service account or custom shared path. Unix directories
and secret files are restricted to 0700/0600. Kausway does not create a Windows
service or configure firewall rules. Iroh connections need the application's normal
outbound network access; direct connectivity can also depend on host firewall policy.

## Supervisor contract

1. Select the OS and **process-compatible architecture** and a pinned Suite version.
   Verify the selected asset and extract it; never combine binaries from unrelated
   releases. Pass arguments as a list (for example .NET `ArgumentList`), not a shell
   command assembled from user input.
2. Set explicit absolute `--config` and `--data-dir` paths. Only one host may own a
   config/data directory. Redirect logs and manage them; never log control tokens or
   invitation URLs/codes. A Windows child may run without an interactive console.
3. Start with loopback `--control-listen 127.0.0.1:0`. Read the actual bound address
   from `<data-dir>/control-address.json` (`{"listen":"127.0.0.1:<port>"}`). Port `0`
   remains the saved launch choice; the runtime file reports the allocated port.
   The file can remain after exit: treat it as a hint, not proof the child is ready.
4. Read `<data-dir>/control.token` under the same account (or supply
   `KAUSWAY_CONTROL_TOKEN` through the child environment). Poll authenticated
   `GET /v1/status`, while monitoring child exit. Check `host_version`, `control_api`,
   `ready` and `capabilities`. Readiness means the local endpoint/control service
   started; it does not promise origin health or Internet/relay reachability.
5. Use the existing invitation, short-code, device and status endpoints. Current
   clients and their pairing/transport protocol need no changes. Keep the same
   identity/state directory across host upgrades and restarts.
6. To stop, send authenticated `POST /v1/shutdown` with an empty body or `{}`.
   Expect `202 {"accepted":true,"state":"stopping"}`, then wait for the child to
   exit. The response is flushed before host cancellation; if the caller stops
   reading, shutdown still proceeds after a bounded flush period. All HTTP
   connections and host background tasks are drained with bounded shutdown periods.
   Clean exit is `0`; startup/configuration/lock errors are nonzero and written to
   stderr. If the child never exits, a supervisor may terminate its own child after
   a documented deadline (allow at least 15 seconds), reporting that fallback.

Unix SIGTERM/Ctrl-C and Windows console Ctrl-C use the same cancellation path.
Existing manager/admin lifecycle ownership remains unchanged: admin asks manager,
which stops its child. This API also permits a future plugin to supervise the host
directly, but that plugin is a separate deliverable.

## Acceptance coverage

Native CI builds an internal test client only for acceptance; it is excluded from
these host downloads. Tests exercise CLI/version, Unicode/space-containing paths,
private runtime metadata, duplicate-host locks, port `0`, authentication and request
validation, URL/short-code invitation creation, URL pairing, range forwarding,
persisted client reconnect, acknowledgement-before-exit, listener release, fixed ports, Unix listener release and durable host
identity/device state after restart. Unix runners also verify SIGTERM shutdown.
Public DHT resolution, relay interoperability and client SDK acceptance remain
covered by their existing validation jobs. Native acceptance requires no public
relay or DHT response. Physical devices and Gatekeeper/SmartScreen download approval
remain manual checks.
