// swift-tools-version: 6.0
import PackageDescription

// Linux is an internal Swift/UniFFI validation path. Distributable SDK binaries are Apple-only.
#if os(Linux)
let nativeTarget: Target = .systemLibrary(name: "KauswayClientFFI", path: "Generated/Headers")
let appleLinkerSettings: [LinkerSetting] = []
#else
let nativeTarget: Target = .binaryTarget(name: "KauswayClientFFI", path: "Artifacts/KauswayClientFFI.xcframework")
let appleLinkerSettings: [LinkerSetting] = [
    .linkedFramework("Security"), .linkedFramework("CoreFoundation"),
    .linkedFramework("SystemConfiguration"), .linkedFramework("Foundation"),
    .linkedLibrary("resolv"), .linkedLibrary("iconv"), .linkedLibrary("c++"),
]
#endif

let package = Package(
    name: "KauswayClient",
    platforms: [.iOS(.v15), .macOS(.v12)],
    products: [.library(name: "KauswayClient", targets: ["KauswayClient"])],
    targets: [
        nativeTarget,
        .target(name: "KauswayClientNative", dependencies: ["KauswayClientFFI"], path: "Generated/Swift", linkerSettings: appleLinkerSettings),
        .target(name: "KauswayClient", dependencies: ["KauswayClientNative"]),
        .testTarget(name: "KauswayClientTests", dependencies: ["KauswayClient"]),
    ],
    swiftLanguageModes: [.v5]
)
