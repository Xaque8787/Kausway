# Jellyfin integration

## Install from the stable repository

Use the Jellyfin catalog for normal installations. The repository becomes available
after the first stable Suite with a repository-compatible package has been published
and [Pages deployment](../development/publishing.md#jellyfin-repository-publication) succeeds.

1. Sign in as a Jellyfin administrator. Open **Dashboard → Plugins → Repositories**.
2. Add a repository named **Kausway** with this manifest URL and save it.

   ```text
   https://xaque8787.github.io/Kausway/jellyfin/manifest.json
   ```

3. Open **Catalog**, select **Kausway Remote Access**, install a compatible
   version and restart Jellyfin. Open the plugin's settings in **My Plugins**.
4. Choose how to run the host. The default is **External host**. To have Jellyfin
   run the host, follow [managed setup](jellyfin-managed-host.md). Once it is
   running, [pair a client](../getting-started/local-testing.md).

The current test target is Jellyfin **12.4.0** (.NET 10). Jellyfin selects the
newest plugin whose `targetAbi` is at most the server version. The current package
requires `12.4.0.0`. This minimum is a selection rule, not a guarantee for future
server releases. The catalog retains older compatible packages as requirements change.

The URL stays the same across stable Suite releases. Use Jellyfin's update controls
and restart after installing an update. Packages default to automatic updates off.
Plugin upgrades preserve the saved host selection. Change **Host Suite version**
explicitly to upgrade a managed host. Update an external host through its owner.

## Test a development artifact or install a ZIP manually

Use a separate test instance for `work` artifacts. Development and stable builds
can share the same four-part version. Do not install both copies in one server.

1. Download `development-jellyfin-plugin-…` from a successful **Build Validation**
   run and unpack the outer Actions archive. For a stable manual install use
   `JellyfinKausway_<version>.zip` and its adjacent `.sha256` from the
   [Suite release](https://github.com/Xaque8787/Kausway/releases/latest).
2. Check the inner ZIP against `SHA256SUMS` (development) or the adjacent
   checksum (stable). On Linux run `sha256sum --check SHA256SUMS` from the
   unpacked artifact directory.
3. Stop Jellyfin. For a flat ZIP create a directory such as
   `plugins/Kausway Remote Access_<version>/` under the server data directory.
   Extract the DLL, `meta.json` and both licenses directly there. Older Suite
   ZIPs through 0.7.0 already contain a versioned directory. Extract those into
   `plugins/` directly. Keep only one manually installed copy and preserve the
   plugin configuration and host data.
4. Restart Jellyfin and open the plugin settings. During the interval between a
   Suite bump and publication, select an already published compatible host or
   supply a local executable. A saved selection remains pinned after publication.

## Host ownership

In **External host** mode, the plugin is a dashboard adapter for a separately running
`kausway-host`. In **Managed by this plugin** mode, it installs and supervises a native
host with persistent storage inside Jellyfin's configuration directory. The plugin
package does not bundle the host or a client. See [managed-host setup and limitations](jellyfin-managed-host.md).
External connection settings can be overridden by `JELLYFIN_KAUSWAY_CONTROL_URL`,
`JELLYFIN_KAUSWAY_CONTROL_TOKEN_FILE` and `JELLYFIN_KAUSWAY_CONTROL_TOKEN`.
Keep the control token private. The standard sidecar's control API binds to its own
loopback interface, so installing this ZIP into a different container does not
make that private API reachable automatically. Use the sidecar's admin UI, or an
integration with a deliberately arranged private shared network namespace.

## Optional combined Jellyfin + host + plugin image

Use this deployment for demonstrations and external-mode testing. Use its bundled
plugin in external mode and obtain plugin updates by rebuilding the image. Leave
Jellyfin updates for this plugin disabled. Installing another copy from the
repository would give both the image and Jellyfin control of the installation.
Keep both **/config** (Jellyfin and plugin configuration) and **/kausway-data**
(host configuration, identity and paired devices) when replacing containers.
The standard published Suite image contains manager, host and admin only.

This is built from the repository's source, not published as the standard GHCR
suite image. Clone the repository to use its Dockerfile/Compose deployment.
Keep this deployment in **External host** mode. Its entrypoint already owns the
host process; managed mode is not a drop-in switch for this image.
The entrypoint supervises Jellyfin and the host directly; it does not run the
Kausway manager or admin UI.

Requires only Docker with Compose. Everything is compiled inside the build from this repository's sources.

```bash
git clone https://github.com/Xaque8787/Kausway.git
cd Kausway
docker compose -f deploy/jellyfin/compose.yaml up -d --build
docker compose -f deploy/jellyfin/compose.yaml logs -f        # wait for Jellyfin and "control API v1 listening"
```

Open http://localhost:8096, finish Jellyfin's setup wizard, then go to Dashboard > Plugins > Kausway Remote Access. From there you can create invitation links, see connected devices with their path (direct or relay) and round-trip time, revoke devices, and change the transport policy.

How the image works:

- At every start, the entrypoint copies the bundled plugin into `./config/plugins/JellyfinKausway_<version>/` (replacing older versions of this plugin only), then launches Jellyfin.
- `kausway-host` runs as a separate process under the entrypoint's supervisor, which restarts it with backoff if it exits. Jellyfin does not start or stop it.
- The plugin talks to `kausway-host` only through control API v1 on `127.0.0.1:47950` inside the container. That port is not published. The token is read from `deploy/jellyfin/kausway-data/control.token`.
- Folders next to `compose.yaml`: `deploy/jellyfin/config`, `deploy/jellyfin/cache`, `deploy/jellyfin/media` (mounted read-only at `/media`; add it as a library), `./kausway-data`.

The image sets `KAUSWAY_CONFIG=/kausway-data/config.toml` and
`KAUSWAY_DATA_DIR=/kausway-data`. The existing `./kausway-data:/kausway-data`
bind mount therefore persists the shared Kausway configuration as well as host
identity, pairings and state. These defaults also apply with `docker run` when
that directory is mounted. Compose can override them for a custom layout.

Earlier combined images used the host's platform default for its shared config,
normally `/root/.config/kausway/config.toml`. An existing file is not automatically
moved. Before replacing an old container, stop the processes and copy that file
to the persisted location if you need its saved settings, preserving private
permissions and checking for an existing destination. Alternatively, explicitly
select and persist a custom config path. Existing `/kausway-data` identity and
pairing files remain at the same locations.

To update an existing installation after pulling repository changes:

```sh
docker compose -f deploy/jellyfin/compose.yaml build --pull
docker compose -f deploy/jellyfin/compose.yaml up -d --force-recreate
# Confirm the bundled host reports the source checkout's suite version:
docker compose -f deploy/jellyfin/compose.yaml exec jellyfin kausway-host --version
```

The image builds the host and plugin from the checked-out source, not GitHub
release downloads. Build-time version checks require the host, plugin assembly
and plugin metadata versions to agree. Recreating the container installs the
bundled plugin over the persistent copy and removes older Kausway plugin versions;
Jellyfin configuration, media and Iroh identity remain in the existing mounts.
The Android AAR is a client dependency and is not needed in the server image.
The pinned Jellyfin server and its plugin SDK/ABI are updated together; `--pull`
does not move the image to a different Jellyfin version.

To pair a device, use the [client walkthrough](../getting-started/local-testing.md) or the [Android terminal guide](../android/storage.md#termux-client-test).

## Troubleshooting

- **Plugin missing from Catalog**. Check that the server can fetch the manifest
  URL and reach GitHub release downloads. Confirm that a listed ABI fits the
  server. A prerelease Suite never adds a repository version.
- **Checksum or extraction error**. Retry with the original ZIP, check free space
  and permissions, then inspect the Jellyfin log. Never bypass a checksum failure.
- **Missing settings page**. Restart Jellyfin. Check for duplicate or nested
  plugin folders, and look for the loaded Kausway plugin in the server log.
- **Host unavailable**. Confirm the selected mode. For an external host check the
  private control address and token file. For a managed host check the selected
  release, platform, executable permissions and [lifecycle diagnostics](jellyfin-managed-host.md#lifecycle-and-failures).

## Client access

Pair a client and start its local proxy, then open the proxy URL in the browser
or point a compatible player at it. Sign into Jellyfin with the normal Jellyfin
account. Pairing only grants access through Kausway; it is not a Jellyfin login.
See [the client walkthrough](../getting-started/local-testing.md).
