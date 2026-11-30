# Build dependencies and release versions

Product versions are declared in `releases.toml`, not maintained in this table.
Suite, client and container are independent tracks; the Jellyfin plugin derives
its version from the suite. See [version synchronization](../development/versioning.md)
and [published releases](https://github.com/Xaque8787/Kausway/releases).
The exact toolchain and dependency pins below support reproducible source builds.

| Component | Version | Where pinned | Why |
|---|---|---|---|
| Iroh | `=1.4.1` | `rust/Cargo.toml` | Current stable 1.x. The APIs used (`presets::Minimal`, `RelayMode`, `RelayMap`, `SecretKey`, `Connection::paths()`, `TransportAddr::is_relay`) were checked against the 1.4.1 source and docs.rs. The exact pin stops a minor update from silently changing behavior. |
| Rust toolchain | `1.99.1` | `rust/rust-toolchain.toml`, CI, Dockerfile | Current stable at time of writing. Builds are reproducible with one compiler. |
| Rust MSRV | `1.91` | `rust-version` in `rust/Cargo.toml`, CI `msrv` job | Iroh 1.4.1 needs edition 2024 and Rust 1.91. The host uses `File::try_lock` (stable since 1.89). |
| Crate graph | exact | `rust/Cargo.lock` (committed) | CI and Docker build with `--locked`. |
| netdev compatibility patch | `0.46.3`, local source | `rust/vendor/netdev-0.46.3`, Cargo `[patch.crates-io]` | Supplies the existing IPv6 ioctl's Darwin layout on iOS, where libc exposes no `in6_ifreq`; macOS keeps its libc type and non-Apple source is unchanged. The upstream license and modification notice are bundled with distributions. Retire when a compatible upstream fix is available. |
| netwatch compatibility backport | `0.19.3`, local source | `rust/vendor/netwatch-0.19.3`, Cargo `[patch.crates-io]` | Backports the Darwin routing constants fix from upstream 0.20.2 while retaining Iroh's existing dependency versions. All constant values are checked against macOS libc during compilation on both Mac architectures. Route discovery/monitoring and non-Apple implementations are retained. |
| UniFFI | `=0.33.0` | `rust/crates/kausway-client-ffi/Cargo.toml` | Library and generator use the same version; Python and Swift bridges are validated separately. |
| Apple SDK tools | Xcode 16+/Swift 6, Swift 5 language mode | `sdks/apple/Package.swift`, Apple SDK workflow | Uses the macos-15 runner's installed Xcode; exact tool versions are recorded in each development artifact. Deployment minimums are iOS 15 and macOS 12. |
| Rust build image | `rust:1.99.1-slim-bookworm@sha256:24707e70…f1d400` | Dockerfile | Same compiler as CI. Bookworm's older glibc keeps the binary compatible with the newer Debian in the Jellyfin image. |
| Suite runtime image | `alpine:3.22@sha256:49340b34…34e898f` | `deploy/standalone/{Dockerfile,runtime.Dockerfile}` | Multi-architecture index; includes the maintained system CA bundle. Suite executables are static musl builds. |
| Jellyfin server image | `jellyfin/jellyfin:12.4.20261026-211555@sha256:fea863d0…1b771` | Dockerfile | Current stable 12.4 release, pinned by tag and multi-arch index digest (amd64 and arm64). |
| Jellyfin plugin SDK | `Jellyfin.Controller` / `Jellyfin.Model` `12.4.0` | `Jellyfin.Plugin.Kausway.csproj` | Must match the server's ABI (`targetAbi` `12.4.0.0` in `meta.json`). The 12.4.0 packages target `net10.0`. |
| .NET SDK | `10.0.403` | `integrations/jellyfin/global.json`, Dockerfile (`mcr.microsoft.com/dotnet/sdk:10.0.403@sha256:de4fe90a…dc02b`) | Latest .NET 10 SDK; Jellyfin 12.4 runs on .NET 10. `global.json` allows newer patch releases only. |
| Plugin test packages | xunit `2.9.3`, xunit.runner.visualstudio `4.0.1`, Microsoft.NET.Test.Sdk `18.11.0` | test `.csproj` | Current stable releases. |

Full base-image digests are in the Dockerfiles.

## Policy

- Build dependency/base images do not use `latest`. The suite deliberately publishes
  a `latest` convenience tag only on a manual stable container release from main;
  quick starts use that tag. Choose a published version or index digest when a
  deployment should stay on a specific release.
- Upgrading Iroh means re-verifying the API, then re-running the transport tests and the real-network checks in `docs/architecture/transport-policies.md`.
- Upgrading Jellyfin means changing the image, the two SDK packages and `targetAbi` together.
- `cargo update` is a deliberate change reviewed in its own commit.
- NuGet packages are pinned to exact versions, but there is no NuGet lock file yet, so transitive packages are resolved at build time. A `packages.lock.json` can be added once it can be generated with the SDK.

## Docker verification

The earlier combined-image runtime audit used host `0.4.0` and plugin `0.4.0.0`.
That pinned Rust Docker stage built successfully; the plugin built with .NET
10.0.403 and all 10 plugin tests passed. With the Dockerfile's pinned Jellyfin base,
the audit passed the smoke test: healthy server,
plugin loaded, installed DLL matches the bundle, stale plugin removed, control
API available, host restart preserves identity, and clean shutdown.

During that audit the complete multi-stage build could not be verified locally:
the .NET registry redirects downloads to `westcentralus.data.mcr.microsoft.com`,
which its network policy blocks. The runtime audit used the already installed
matching .NET SDK to publish the plugin, rather than substituting an unpinned
registry image. No production installation was modified. This is a historical
validation record; current release commits must pass the complete Build Validation
graph, including combined-image and suite-image tests, before manual publication.
