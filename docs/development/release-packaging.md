# Release packaging

Packaging creates no Git tags, GitHub Releases or GHCR publications. The separate
[manual publisher](publishing.md) verifies state and promotes validated candidates.

## Product and asset boundaries

`scripts/releases/layout.py` declares the exact expected inventory; versions come
from `releases.toml`. Packaging does not bump or synchronize versions implicitly.

| Track | Required payloads |
| --- | --- |
| Suite | Linux AMD64/ARM64 suite + individual manager/host/admin archives; Android ARM64/ARMv7 host archives; macOS ARM64/Intel and Windows x64 host-only archives; stable-only Jellyfin ZIP |
| Client | CLI archives for the four Linux/Android targets; Android AAR, POM, sources JAR, notices archive and README; universal companion APK and usage guide; one Apple SDK archive containing the Swift package and XCFramework |
| Container | Image descriptor recording index/platform digests, tags, selected suite and source identities; produced by the manual publisher |

Combined Linux Suite archives/images contain only `kausway`, `kausway-host`, and `kausway-admin`.
The CLI is separate. Android has individual host/client downloads, not a combined
bundle. Corresponding combined/individual binaries must have identical hashes.
Native tests combine suite/client binaries only in a disposable test directory.

Stable suite candidates require the Jellyfin package; prereleases omit it while
still building/testing the plugin. Its development ZIP remains available for tests.
Plugin packages include project licenses. SDK sources are deduplicated/deterministic;
SDK notices cover the project and JNI dependencies for all three ABIs. Direct AAR
consumers must supply POM dependencies explicitly, as the SDK README explains.

SDK sources use the dedicated `kauswayReleaseSourcesJar` task with unique Java/Kotlin
source directories. AGP's automatic source collection previously emitted overlapping
ZIP records. The normalizer rejects overlaps on every Python build; it does not
suppress ZIP integrity checks. Distinct records are deduplicated only when identical.

Native desktop target/component mappings require only the host. macOS downloads
are tarballs, Windows downloads ZIPs. Native CI signs macOS hosts ad hoc before
hashing/packaging, verifies signatures after extraction, and tests the actual shipped
host. The Linux publisher verifies Mach-O architecture/system libraries/code-page
hashes and PE architecture/system DLL imports. Windows builds use a static MSVC CRT;
third-party runtime DLL dependencies are rejected. No native manager/admin or new
release track is introduced. See [native hosts](../operations/native-hosts.md).

New Suite manifests use `layout_version: 3`. The plugin ZIP contains
`Jellyfin.Plugin.Kausway.dll`, `meta.json`, `LICENSE-MIT` and `LICENSE-APACHE`
at its root. Jellyfin creates the versioned installation directory. The combined
Docker build keeps its own versioned directory for the entrypoint copy.

Container staging accepts previously published layout 1 (also the default for a
missing layout field) with Linux/Android archives and layout 2 with additional
desktop hosts. Both require the original nested plugin ZIP for stable releases.
Neither is indexed in the Jellyfin catalog. New Suite candidates must use layout
3. Client and Container inventory formats remain unchanged.

## Candidate assembly

Build Validation calls **Release candidate packages** after binary/plugin/Android
and Apple validation. Its success is required by the final summary. Uploaded artifacts are
`release-candidate-suite-<sha>-run<id>-attempt<n>` and the corresponding client name.
Inputs must match the source and validation run. Earlier successful attempts of
that run can be reused. Ambiguous inputs, dirty CI sources, wrong targets/versions,
incomplete SDK/plugin payloads and checksum mismatches fail assembly.

Client assembly also consumes `apple-sdk-development-<sha>-run<id>-attempt<n>`.
It requires matching Client version and source/run identities, selects one unambiguous
latest available attempt, verifies the complete internal file/checksum inventories,
and rejects missing notices, mismatched generated headers, unsupported or incomplete
XCFramework slices and wrong Mach-O architectures/platforms. Device ARM64 and simulator
ARM64 are checked separately. Verification runs on Linux without executing native code.

The resulting `kausway-client-apple-<version>.tar.gz` contains a self-contained Swift
package, native XCFramework, matching generated bindings, consumer tests and notices.
Assembly changes only development/candidate metadata and checksums; compiled libraries,
Swift code, generated headers/bindings and notices remain byte-identical to the tested
artifact. Its manifest records the original Apple input manifest hash, also recorded
in the outer release inventory. Publisher verification checks their agreement.

Each candidate contains exactly its required payloads, adjacent `.sha256` files,
`RELEASE-MANIFEST.json` (track/version/source/provenance/hashes/sizes), and
`SHA256SUMS` covering payloads, sidecars and manifest. Verification checks payload
structure and static linkage as well as integrity. Source identity relies on trusted
CI/release retrieval. The companion APK additionally receives an Android signature
during manual publication; other archives retain their existing checksum policy.

Release filenames omit the development suffix. `release_candidate` and manifest
`state: candidate` describe preparation, not remote publication status. The same
bytes can be promoted unchanged except for the Client APK signing transformation.
CI candidates contain an unsigned release APK. Publication aligns/signs that exact
APK, verifies identical ZIP-entry contents and a pinned certificate, and records the
candidate/unsigned APK hashes alongside final signed checksums. The verifier checks
package ID, versionName/versionCode, release flags, three ABIs and byte-for-byte
equality with the AAR native libraries. The APK embeds project/dependency notices.
A published release page establishes publication.

For local assembly, extract all seven binary artifact ZIPs plus the validated Android
SDK, Apple SDK and plugin artifacts into separate subdirectories of one input folder.
Client assembly requires both SDK artifacts; Suite assembly uses the plugin:

```sh
python3 scripts/releases/package-candidate.py --track suite \
  --inputs /path/to/inputs --output /tmp/suite-candidate --commit <full-sha> \
  --validation-run-id <id> --validation-attempt <number>
python3 scripts/releases/package-candidate.py --track client \
  --inputs /path/to/inputs --output /tmp/client-candidate --commit <full-sha> \
  --validation-run-id <id> --validation-attempt <number>
python3 scripts/releases/package-candidate.py --verify-only --track suite \
  --output /tmp/suite-candidate --commit <full-sha>
```

Use the matching source checkout and new output directories. Do not flatten retry
artifacts onto one another. Explicit local `--allow-dirty` testing retains dirty
provenance and is forbidden in Actions. Local inputs without Actions identity can
omit the run/attempt pair; Actions assembly must specify both.

## Selected-suite container staging

Download the complete selected suite release into a directory, then:

```sh
python3 scripts/packaging/stage-container-release.py \
  --release /path/to/suite-release --target x86_64-unknown-linux-musl \
  --commit <container-source-sha> --output /tmp/container-context
docker build -f deploy/standalone/runtime.Dockerfile \
  --build-arg VCS_REF=<container-source-sha> -t kausway-suite:local /tmp/container-context
```

The helper reads `container.suite_version`, verifies its full inventory, and copies
the selected binaries/notices without rebuilding. Suite and container commits are
recorded separately alongside source asset/manifest digests. An older selected
suite is permitted; current workspace binaries are not substituted.

Legacy `v0.4.0` assets are not the new suite layout. The first new-layout release
must publish its selected suite before container publication. Update
`container.suite_version` explicitly during release preparation.

Container descriptor verification requires AMD64/ARM64 digests and one index for
version/commit tags, plus `latest` for stable releases only. Registry inspection,
publication, retries and rollback are described in the [release guide](publishing.md).

## Tests

Run the release and CI Python unittest suites. Packaging tests use non-executed
ELF/Mach-O/PE/SDK fixtures for full-inventory and failure cases; native runtime and Android
CI use actual compiled artifacts. Phone login/streaming remains manual acceptance.
