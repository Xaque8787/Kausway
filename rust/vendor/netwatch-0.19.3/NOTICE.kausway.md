# Kausway compatibility backport: netwatch 0.19.3

This is the published netwatch 0.19.3 source, with an iOS compatibility fix
backported from netwatch 0.20.2. Cargo cache markers and the unused upstream
Cargo.lock are omitted. This dependency is not a Kausway workspace member or
independently versioned release component.

Original source: https://github.com/n0-computer/net-tools/tree/0030e57fc70981895bb86212ff0f059cc41c8a4e/netwatch
Original crate SHA-256: 39da9cad5f23aa43401f09497d3b280e51b5feba115d9ffbf38ca35d6ff95e96
Backport source: https://github.com/n0-computer/net-tools/tree/334793cfdaf3487db0c721b9312179a8ae3b0dcb/netwatch

The crate omits its workspace's license files. LICENSE-MIT and LICENSE-APACHE
are copied from the original source revision's repository root. The upstream
MIT OR Apache-2.0 license is retained; this notice records local modifications.

Modified files:

- `src/interfaces/bsd/macos.rs`: use the upstream Darwin routing constants and
  their upstream comparison test. Kausway also checks all 32 values against
  macOS libc at compile time on both Mac architectures.
- `src/interfaces/bsd.rs`: import/re-export those constants for Darwin and use
  them for interface-scope filtering and parser tests.
- `src/netmon/bsd.rs`: use the routing stack's constants, following upstream.

libc 0.2.191 exposes these routing constants on macOS but not iOS. The underlying
Darwin kernel routing interface is shared. This backport preserves route parsing,
default-route discovery, socket monitoring, filtering, and error handling.
No networking behavior is disabled to make the build pass. Linux, Android and
Windows implementations are unchanged. Iroh/netwatch/libc versions are unchanged.

Retire this override when the project's pinned Iroh dependency can use an
upstream netwatch release containing the fix. Revalidate all five Apple targets
and the existing native/Android integration before removing it.
