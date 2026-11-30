import Foundation
import KauswayClientNative

public typealias RelayConfiguration = KauswayClientNative.RelayConfig
public typealias RendezvousConfiguration = KauswayClientNative.RendezvousConfig
public typealias ConnectionStatus = KauswayClientNative.ConnectionStatus
public typealias PairingStage = KauswayClientNative.PairingStage
public typealias PairingResult = KauswayClientNative.PairingResult
public typealias KauswayError = KauswayClientNative.ClientError
public typealias KauswayErrorCode = KauswayClientNative.ErrorCode

public struct KauswayConfiguration: Sendable {
    public var storageDirectory: URL
    public var deviceName: String
    public var relay: RelayConfiguration
    public var rendezvous: RendezvousConfiguration
    public var monitorNetworkChanges: Bool

    public init(storageDirectory: URL, deviceName: String = "Apple client",
                relay: RelayConfiguration = .default,
                rendezvous: RendezvousConfiguration = .init(dht: true, gateways: [], timeoutSeconds: 10),
                monitorNetworkChanges: Bool = true) {
        self.storageDirectory = storageDirectory
        self.deviceName = deviceName
        self.relay = relay
        self.rendezvous = rendezvous
        self.monitorNetworkChanges = monitorNetworkChanges
    }

    /// Choose a distinct identifier for each embedding app, including unsandboxed macOS apps.
    public static func applicationSupportDirectory(applicationIdentifier: String) throws -> URL {
        guard !applicationIdentifier.isEmpty, applicationIdentifier != ".", applicationIdentifier != "..",
              !applicationIdentifier.contains("/"), !applicationIdentifier.contains("\\") else {
            throw configurationError("applicationIdentifier must be a single nonempty directory name")
        }
        let base = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                              appropriateFor: nil, create: true)
        return base.appendingPathComponent(applicationIdentifier, isDirectory: true)
            .appendingPathComponent("KauswayClient", isDirectory: true)
    }

    func nativeConfiguration() throws -> KauswayClientNative.ClientConfig {
        guard storageDirectory.isFileURL, storageDirectory.path.hasPrefix("/") else {
            throw configurationError("storageDirectory must be an absolute application-private file URL")
        }
        var directory = storageDirectory.standardizedFileURL.resolvingSymlinksInPath()
        // The application chooses the sandbox location. Never store pairing state in caches/tmp.
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            #if canImport(Darwin)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try directory.setResourceValues(values)
            #endif
        } catch {
            throw KauswayError.Failure(code: .storage, message: "could not prepare private client storage", serverCode: nil)
        }
        return KauswayClientNative.ClientConfig(dataDir: directory.path, deviceName: deviceName,
                                                relay: relay, rendezvous: rendezvous)
    }
}

public struct ProxyOptions: Sendable {
    public var port: UInt16
    public var protectURL: Bool
    public init(port: UInt16 = 0, protectURL: Bool = true) {
        self.port = port
        self.protectURL = protectURL
    }
}

public struct ProxyConnection: Sendable {
    /// Includes the protected capability path. Treat it as a credential, not a log field.
    public let url: URL
}

func configurationError(_ message: String) -> KauswayError {
    .Failure(code: .configuration, message: message, serverCode: nil)
}
