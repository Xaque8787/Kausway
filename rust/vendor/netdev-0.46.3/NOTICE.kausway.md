# Kausway compatibility patch: netdev 0.46.3

This directory contains the published netdev 0.46.3 crate, with its upstream MIT
license retained. Cargo cache markers and the unused upstream Cargo.lock are
omitted. It is a third-party dependency, not a Kausway workspace member/release.

Upstream repository: https://github.com/shellrow/netdev
Upstream revision: 4505d238696975a97b029c1b8607487453c0f86e
Published crate SHA-256: c3c52c2584961c68f5a6e3356797344061f818c93b8acc9cd6d7e284795e563e

Modified upstream file:

- `src/os/darwin/ipv6_addr_flags.rs`: select a local ioctl request layout on iOS
  and retain the original `libc::in6_ifreq` on macOS.

Added implementation file:

- `src/os/darwin/ipv6_addr_flags/in6_ifreq.rs`: represent the existing Darwin
  ioctl's complete 288-byte request, with compile-time size/alignment/offset
  checks and comparison against macOS libc on both Mac architectures.

The kernel layout is documented in Apple's published XNU headers:
https://github.com/apple-oss-distributions/xnu/blob/xnu-11417.101.15/bsd/netinet6/in6_var.h
Only the name/address/flags fields are accessed; reserved union space preserves
the full kernel buffer size. This is an interoperability layout definition, not
a copied implementation. IPv6 flag querying and its existing error fallback are
retained. Linux, Android and Windows source files are unchanged. No Iroh/libc
version is upgraded or downgraded for this fix.

Remove the Cargo patch/vendor directory when an upstream release compatible
with the pinned Iroh/netwatch graph fixes this iOS compilation issue. Revalidate
all five Apple targets and the normal native/Android regressions before removal.
