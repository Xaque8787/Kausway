# Jellyfin plugin-managed host

This milestone adds an opt-in **Managed by this plugin** mode to the existing
Kausway Remote Access plugin. Existing configurations default to **External host**.
The plugin GUID and its Suite release association remain unchanged. The plugin
catalog/repository distribution mechanism is separate future work.

The existing `deploy/jellyfin/Dockerfile`, entrypoint and Compose deployment remain
unchanged. They launch their own host and must retain external mode. Managed mode
rejects `JELLYFIN_KAUSWAY_CONTROL_*` environment overrides rather than starting a
competing supervisor. Transferring that image to plugin ownership is a later change.
The standard published Kausway container still contains manager/host/admin, not Jellyfin.

## Install and enable

Until this change is published, download the development plugin artifact from a
successful Build Validation run. Extract the versioned plugin directory into
Jellyfin's plugins directory and restart Jellyfin. Use the Jellyfin/.NET ABI pinned
by `integrations/jellyfin/plugin/Jellyfin.Plugin.Kausway.csproj` and plugin metadata.

In Dashboard → Plugins → Kausway Remote Access:

1. Select **Managed by this plugin** under Host settings.
2. Select a published, compatible **Host Suite version**. The initial default is
   `0.7.0`; installation does not silently follow latest or update the host in background.
3. Leave the origin override empty for Jellyfin's internal loopback HTTP listener.
   Custom internal HTTP ports are discovered from Jellyfin's network configuration.
4. Enable **Start automatically and keep the managed host running**, then save.
5. Wait for running status. Create a full invitation or short code and pair a client.

The plugin detects the OS/architecture in which Jellyfin runs. Supported targets
are Linux x64/ARM64 (static musl), macOS Intel/ARM64 and Windows x64. Linux containers
select Linux binaries even on Windows/macOS Docker hosts. Unsupported combinations
fail clearly; emulation is not selected implicitly.

Automatic installation downloads the host-only archive and adjacent SHA-256 file
from a fixed Kausway GitHub Suite release URL. It checks the checksum, version and
target metadata, rejects unsafe archive paths/links/duplicates and oversized data,
and retains the supplied notices. Extraction is staged and installation is atomic.
Cached executables are hashed before reuse. The native archive's release verification
and any ad hoc macOS signature are established by Suite publication; the plugin does
not require Python, Rust, the Kausway manager or the Kausway admin executable.

An advanced absolute executable-path override supports offline or preinstalled
hosts. This explicitly bypasses release-download verification; the supplied host
must expose ready status, control API v1, dynamic control addressing and authenticated
shutdown. Its reported version is displayed and need not equal the download selection.

## Storage and persistence

All plugin-owned storage is beneath Jellyfin's **ConfigurationDirectoryPath**, not
its versioned plugin installation directory or Kausway's standalone OS defaults:

```text
<Jellyfin configuration directory>/kausway/
  binaries/<suite-version>/<target>/
  config/host.toml
  host-data/
    identity.key
    state.json
    control.token
    control-address.json
  logs/host.log
  logs/host.log.1
  owned-host.json
  supervisor.lock
```

On the standard Docker layout this can resolve to `/config/config/kausway`, which
is still inside the existing `/config` volume. No additional Kausway persistence
volume is needed. Retain Jellyfin's normal configuration volume when recreating a
container. Native installations likewise use Jellyfin's configured paths.

The plugin passes explicit `--config` and `--data-dir` flags on every host launch.
Host identity, paired devices, revocations and saved host state survive process,
plugin and container restarts. Plugin settings persist mode, desired running state,
origin/relay overrides and pinned host version. A plugin update does not erase those
files. Windows files inherit Jellyfin's configuration-directory ACL; that directory
must be private to the hosting account/authorized administrators. Unix plugin-owned
directories are restricted to 0700 and private files to 0600.

The selected location must permit execution. A `noexec` configuration mount needs
an administrator-supplied executable on an executable filesystem; host state can
remain inside the persisted configuration volume. OS launch restrictions such as
Gatekeeper or application-control policy remain effective; the plugin does not
remove quarantine or disable protections. It runs under Jellyfin's existing account.

## Lifecycle and failures

Start, Stop and Restart are administrator-only plugin operations. Start/Stop update
the saved desired running state, so a deliberate stop remains stopped after Jellyfin
restarts. Restart serializes shutdown and startup. Concurrent operations reconcile
to the latest saved configuration. Downloads and process startup occur in background
work and do not block Jellyfin's startup or make download failures fatal to Jellyfin.

The child starts without a shell or interactive console. Unrelated `KAUSWAY_*`
environment overrides are removed from the child environment; settings come from
its explicit arguments and private host configuration. The control listener binds
`127.0.0.1:0`. The plugin reads the allocated address and control token privately and
verifies authenticated status, version/identity and required capabilities before
reporting running. The token and invitation secrets are not returned in management
status. Host logs are bounded to two approximately 1 MiB files and secret-bearing
invitation/bearer lines are omitted.

Shutdown uses authenticated `/v1/shutdown`, waits up to 15 seconds and terminates
only the proven-owned process if needed. Jellyfin's own shutdown deadline also
triggers that owned-process fallback. The supervisor reaps exited children and
releases listeners/file locks through the host's existing shutdown behavior.

Unexpected exits restart with bounded exponential backoff. Two minutes of stable
running reset the failure count. Five failed attempts
require an administrator's Start/Restart or settings change (or a new Jellyfin
lifetime) before retrying again. Disabling while installation is pending cancels
that operation and cannot launch a late child.

An ownership record contains process ID, exact start time, executable path and
host endpoint ID. A new Jellyfin lifetime can identify and stop a surviving host
from this installation before replacing it. A reused/unrelated PID is never killed;
a mismatched ownership record produces an actionable error. The private supervisor
lease prevents simultaneous owners of the same plugin storage.

Selecting another version stages/verifies its executable before stopping the
running host. A failed preparation keeps the current host running and reports the
failed change. Successful switches preserve host data. There is no automatic state
rollback or downgrade: before selecting an older host, back up the data directory
and verify state-format compatibility. Old executable caches are retained.

## Origin limitations

Kausway currently requires a plain HTTP origin without a base path. Automatic
selection rejects a nonempty Jellyfin base URL; use an explicitly configured root
HTTP proxy origin for such deployments. HTTPS-only/non-loopback-only configurations
may also need an explicit reachable HTTP origin. Readiness confirms the host's
control/transport endpoint is started, not that every origin route or relay is healthy.
Kausway pairing and Jellyfin application login remain separate.

## Validation

The plugin unit tests cover platform selection, verified ZIP/tar installation,
cache reuse, corrupted downloads, archive traversal, external overrides, cancellation,
nonfatal installation failure, and reused-PID rejection. Shipped dashboard handlers
are exercised for mode settings, start/stop/restart and polling without overwriting
unsaved input, alongside the existing invitation UI tests.

Development binaries CI runs .NET native acceptance with the actual built host and
client on both Linux architectures, both macOS architectures and Windows x64. It
uses a local HTTP download fixture containing the real compiled host, then verifies
pairing, range forwarding, explicit restart, crash recovery, a rejected update that
retains the working host, and a new supervisor lifetime retaining client credentials.

Linux x64 CI also starts the pinned **stock Jellyfin image**, loads the packaged
plugin, enables managed mode via the administrator API and pairs a real client. It
recreates the Jellyfin container with only the same `/config` persistence, confirms
identity and client credentials, and exercises dashboard lifecycle endpoints while
Jellyfin remains usable. A supplied executable fixture under `/config` keeps this
container test offline; automatic verified installation is covered by the native
.NET acceptance. A loopback UDP bridge supplies a stable address during restart
tests without relying on public relay/DNS services or rewriting stored credentials.

Public release downloads, macOS/Windows launch approvals and Jellyfin dashboard
appearance still warrant manual acceptance on real installations. The current
externally supervised Docker deployment retains its existing validation.
