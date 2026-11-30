# Apple SDK consumer test

This is an independent Xcode consumer of the local `KauswayClient` Swift package.
It contains an XCTest target and shared scheme, not a companion application or
product UI. The SDK package owns the reusable Swift API; these tests exercise it
through that public API. The same test source also runs through SwiftPM on macOS.

After building the development SDK, `scripts/apple/test-ios.py` builds this target
and runs it in a simulator with a real local host. No developer account, team,
provisioning profile or signing secret is used for simulator tests. The script
also configures loopback HTTP for the generated test runner; this is test-only
and is not a production app transport policy.

See `sdks/apple/README.md` for application integration. Developers embed that SDK
in their own apps and supply their own UI, login, media player and lifecycle.
