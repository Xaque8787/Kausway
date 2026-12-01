import Foundation
import KauswayClientNative
#if canImport(Network)
import Network
#endif

/// One live client per storage directory. Await shutdown() when its application owner is done.
/// Immutable native ownership plus short state locks; no lock is held across an async operation.
public final class KauswayClient: @unchecked Sendable {
    private let native: KauswayClientNative.Client
    private let stateLock = NSLock()
    private var pairing = false
    private var closed = false
    #if canImport(Network)
    private var networkMonitor: NWPathMonitor?
    #endif

    public static var version: String { KauswayClientNative.clientVersion() }

    private init(native: KauswayClientNative.Client) { self.native = native }

    public static func initialize(configuration: KauswayConfiguration) async throws -> KauswayClient {
        try Task.checkCancellation()
        let config = try configuration.nativeConfiguration()
        // UniFFI 0.33 does not implement Swift task cancellation. Keep native work independent
        // of caller cancellation, then explicitly clean up a cancelled initialization.
        let native = try await Task.detached { try await KauswayClientNative.Client.initialize(config: config) }.value
        let client = KauswayClient(native: native)
        do {
            try Task.checkCancellation()
            if configuration.monitorNetworkChanges { client.startNetworkMonitoring() }
            try await client.notifyNetworkChange()
            try Task.checkCancellation()
            return client
        } catch {
            await client.shutdown()
            throw error
        }
    }

    public func pair(_ invitationURLOrShortCode: String) async throws -> PairingResult {
        try Task.checkCancellation()
        try beginPairing()
        defer { stateLock.withLock { pairing = false } }
        let cancellation = PairingCancellation(native: native)
        let operation = Task.detached { [native] in
            defer { cancellation.finish() }
            return try await native.pair(input: invitationURLOrShortCode)
        }
        return try await withTaskCancellationHandler {
            do {
                let result = try await operation.value
                try Task.checkCancellation()
                return result
            } catch {
                if Task.isCancelled { throw CancellationError() }
                throw error
            }
        } onCancel: { cancellation.request() }
    }

    public func pairingStage() -> PairingStage? { native.pairingStage() }
    public func cancelPairing() { native.cancelPairing() }

    /// Embedded default: automatic loopback port and protected URL. Root mode is explicit.
    public func startProxy(options: ProxyOptions = .init()) async throws -> ProxyConnection {
        let settings = KauswayClientNative.ProxyOptions(port: options.port, protectUrl: options.protectURL)
        let connection = try await Task.detached { [native] in try await native.startProxy(options: settings) }.value
        guard let url = URL(string: connection.proxyUrl), url.scheme == "http", url.host == "127.0.0.1" else {
            throw configurationError("native client returned an invalid loopback URL")
        }
        return ProxyConnection(url: url)
    }

    public func stopProxy() async throws {
        try await Task.detached { [native] in try await native.stopProxy() }.value
    }

    /// May wait behind pairing; use pairingStage() to observe an active pairing operation.
    public func status() async -> ConnectionStatus {
        await Task.detached { [native] in await native.status() }.value
    }

    public func notifyNetworkChange() async throws {
        try await Task.detached { [native] in try await native.notifyNetworkChange() }.value
    }

    public func forgetPairing() async throws {
        native.cancelPairing()
        try await Task.detached { [native] in try await native.forgetPairing() }.value
    }

    public func shutdown() async {
        stopNetworkMonitoring()
        // Native shutdown marks the engine closed before cancelling pairing.
        // A separate cancelPairing() here races that ordering and can expose
        // .cancelled instead of .closed for an operation interrupted by shutdown.
        // A cancelled UI task must still be able to release sockets and the storage lock.
        await Task.detached { [native] in await native.shutdown() }.value
    }

    private func beginPairing() throws {
        try stateLock.withLock {
            guard !closed else { throw KauswayError.Failure(code: .closed, message: "client is shut down", serverCode: nil) }
            guard !pairing else { throw configurationError("a pairing operation is already in progress") }
            pairing = true
        }
    }

    private func startNetworkMonitoring() {
        #if canImport(Network)
        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] _ in
            guard let self, !self.stateLock.withLock({ self.closed }) else { return }
            Task { try? await self.notifyNetworkChange() }
        }
        stateLock.withLock { networkMonitor = monitor }
        monitor.start(queue: DispatchQueue(label: "io.kausway.client.network"))
        #endif
    }

    private func stopNetworkMonitoring() {
        stateLock.withLock {
            closed = true
            #if canImport(Network)
            networkMonitor?.cancel()
            networkMonitor = nil
            #endif
        }
    }

    deinit { stopNetworkMonitoring() }
}

/// Reapply cancellation until the native operation exits, covering cancellation before the
/// engine creates its pairing token. finish() and cancelPairing() share this short lock so an
/// old cancellation worker can never cancel the next pairing operation.
private final class PairingCancellation: @unchecked Sendable {
    private let native: KauswayClientNative.Client
    private let lock = NSLock()
    private var finished = false
    init(native: KauswayClientNative.Client) { self.native = native }
    func finish() { lock.withLock { finished = true } }
    func request() {
        Task.detached { [self] in
            while lock.withLock({
                if finished { return false }
                native.cancelPairing()
                return true
            }) {
                try? await Task.sleep(nanoseconds: 10_000_000)
            }
        }
    }
}
