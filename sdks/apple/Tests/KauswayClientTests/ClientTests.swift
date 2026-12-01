import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import XCTest
import KauswayClient

final class ClientTests: XCTestCase {
    private func directory() -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("kausway-swift-\(UUID().uuidString)", isDirectory: true)
    }

    private func configuration(_ directory: URL, gateway: String? = nil) -> KauswayConfiguration {
        KauswayConfiguration(storageDirectory: directory, relay: .disabled,
            rendezvous: .init(dht: false, gateways: gateway.map { [$0] } ?? [], timeoutSeconds: 10))
    }

    private func fixture(_ path: String) async throws -> [String: Any] {
        guard let base = ProcessInfo.processInfo.environment["KAUSWAY_APPLE_FIXTURE_URL"], let url = URL(string: base + path) else {
            throw XCTSkip("Run scripts/apple/test-sdk.py to supply the real-host fixture")
        }
        let (data, response) = try await http(url)
        XCTAssertEqual(response.statusCode, 200)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    private func http(_ url: URL, range: Bool = false) async throws -> (Data, HTTPURLResponse) {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10)
        if range { request.setValue("bytes=10-19", forHTTPHeaderField: "Range") }
        let (data, response) = try await session.data(for: request)
        return (data, try XCTUnwrap(response as? HTTPURLResponse))
    }

    private func error(_ expected: KauswayErrorCode, _ operation: () async throws -> Void,
                       file: StaticString = #filePath, line: UInt = #line) async {
        do { try await operation(); XCTFail("Expected structured SDK error", file: file, line: line) }
        catch let KauswayError.Failure(code, _, _) { XCTAssertEqual(code, expected, file: file, line: line) }
        catch { XCTFail("Unexpected SDK error type", file: file, line: line) }
    }

    private func waitForStage(_ expected: PairingStage, client: KauswayClient) async throws {
        let deadline = Date().addingTimeInterval(5)
        while client.pairingStage() != expected {
            guard Date() < deadline else { throw configurationErrorForTest() }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
    }

    private func configurationErrorForTest() -> KauswayError {
        .Failure(code: .configuration, message: "pairing did not reach expected stage", serverCode: nil)
    }

    func testVersionStorageAndLifecycle() async throws {
        if let expected = ProcessInfo.processInfo.environment["KAUSWAY_APPLE_EXPECTED_VERSION"] {
            XCTAssertEqual(KauswayClient.version, expected)
        }
        XCTAssertFalse(KauswayClient.version.isEmpty)
        let storage = directory()
        defer { try? FileManager.default.removeItem(at: storage) }
        let config = configuration(storage)
        let client = try await KauswayClient.initialize(configuration: config)
        await error(.storage) { _ = try await KauswayClient.initialize(configuration: config) }
        await error(.invalidInvitation) { _ = try await client.pair("invalid") }
        await error(.notPaired) { _ = try await client.startProxy() }
        let identity = try Data(contentsOf: storage.appendingPathComponent("client.key"))
        // Cleanup remains usable from a cancelled task, unlike relying on GC or UI ownership.
        let cleanup = Task { await client.shutdown() }
        cleanup.cancel()
        await cleanup.value
        await error(.closed) { try await client.notifyNetworkChange() }
        let restored = try await KauswayClient.initialize(configuration: config)
        try await restored.forgetPairing()
        XCTAssertEqual(identity, try Data(contentsOf: storage.appendingPathComponent("client.key")))
        await restored.shutdown()
        await restored.shutdown()
    }

    func testConfigurationValidation() async throws {
        await error(.configuration) {
            _ = try await KauswayClient.initialize(configuration: .init(storageDirectory: URL(string: "https://example.invalid/storage")!))
        }
        XCTAssertThrowsError(try KauswayConfiguration.applicationSupportDirectory(applicationIdentifier: "../other"))
        let storage = directory()
        defer { try? FileManager.default.removeItem(at: storage) }
        var config = configuration(storage)
        config.rendezvous.timeoutSeconds = 0
        await error(.configuration) { _ = try await KauswayClient.initialize(configuration: config) }
    }

    func testProtectedProxyRangeAndExplicitRootOptions() async throws {
        let invite = try await fixture("/invite")
        let link = try XCTUnwrap(invite["link"] as? String)
        let storage = directory()
        defer { try? FileManager.default.removeItem(at: storage) }
        let client = try await KauswayClient.initialize(configuration: configuration(storage))
        do {
            let result = try await client.pair(link)
            XCTAssertFalse(result.hostId.isEmpty)
            let connection = try await client.startProxy()
            XCTAssertEqual(connection.url.host, "127.0.0.1")
            XCTAssertNotEqual(connection.url.path, "/")
            let (data, reply) = try await http(connection.url.appendingPathComponent("file"), range: true)
            XCTAssertEqual(reply.statusCode, 206)
            XCTAssertEqual(reply.value(forHTTPHeaderField: "Content-Range"), "bytes 10-19/100")
            XCTAssertEqual(data, Data(10..<20))
            var root = URLComponents(url: connection.url, resolvingAgainstBaseURL: false)!
            root.path = "/file"
            let (_, rejected) = try await http(try XCTUnwrap(root.url))
            XCTAssertEqual(rejected.statusCode, 403)
            await error(.configuration) { _ = try await client.startProxy(options: .init(protectURL: false)) }
            try await client.stopProxy()
            let portInfo = try await fixture("/available-port")
            let port = try XCTUnwrap(portInfo["port"] as? Int)
            let plain = try await client.startProxy(options: .init(port: UInt16(port), protectURL: false))
            XCTAssertEqual(plain.url.path, "/")
            XCTAssertEqual(plain.url.port, port)
            let (_, forwarded) = try await http(plain.url.appendingPathComponent("file"), range: true)
            XCTAssertEqual(forwarded.statusCode, 206)
            let status = await client.status()
            XCTAssertEqual(status.authorization, "authorized")
            XCTAssertEqual(status.path, "direct")
            await client.shutdown()
        } catch { await client.shutdown(); throw error }
    }

    func testShortCodePairingAndPersistedReconnectWithoutDiscovery() async throws {
        let invite = try await fixture("/invite")
        let gateway = try XCTUnwrap(invite["gateway"] as? String)
        let code = try XCTUnwrap(invite["short_code"] as? String)
        let storage = directory()
        defer { try? FileManager.default.removeItem(at: storage) }
        let client = try await KauswayClient.initialize(configuration: configuration(storage, gateway: gateway))
        do {
            _ = try await client.pair(code)
            let connection = try await client.startProxy()
            let (data, reply) = try await http(connection.url.appendingPathComponent("file"))
            XCTAssertEqual(reply.statusCode, 200)
            XCTAssertEqual(data.count, 100)
            await client.shutdown()
        } catch { await client.shutdown(); throw error }
        let restored = try await KauswayClient.initialize(configuration: configuration(storage))
        do {
            let connection = try await restored.startProxy()
            let (_, reply) = try await http(connection.url.appendingPathComponent("file"), range: true)
            XCTAssertEqual(reply.statusCode, 206)
            try await restored.forgetPairing()
            await error(.notPaired) { _ = try await restored.startProxy() }
            await restored.shutdown()
        } catch { await restored.shutdown(); throw error }
    }

    func testTaskCancellationAndNetworkRefreshDuringPairing() async throws {
        let invite = try await fixture("/pending-invite")
        let link = try XCTUnwrap(invite["link"] as? String)
        let storage = directory()
        defer { try? FileManager.default.removeItem(at: storage) }
        let client = try await KauswayClient.initialize(configuration: configuration(storage))
        do {
            let pending = Task { try await client.pair(link) }
            try await waitForStage(.connecting, client: client)
            try await client.notifyNetworkChange()
            XCTAssertEqual(client.pairingStage(), .connecting)
            pending.cancel()
            do { _ = try await pending.value; XCTFail("Expected Swift task cancellation") }
            catch is CancellationError { }
            // Explicit cancellation remains a structured engine error rather than Task cancellation.
            let again = Task { try await client.pair(link) }
            try await waitForStage(.connecting, client: client)
            client.cancelPairing()
            await error(.cancelled) { _ = try await again.value }
            // The same SDK object can start another operation after a cancelled one.
            func verifyShutdown(_ closingClient: KauswayClient) async throws {
                let final = Task { try await closingClient.pair(link) }
                do {
                    try await waitForStage(.connecting, client: closingClient)
                    await closingClient.shutdown()
                    await error(.closed) { _ = try await final.value }
                    let status = await closingClient.status()
                    XCTAssertEqual(status.state, "closed")
                    await error(.closed) { _ = try await closingClient.pair(link) }
                } catch {
                    await closingClient.shutdown()
                    _ = try? await final.value
                    throw error
                }
            }
            try await verifyShutdown(client)
            // Reopen the same storage and repeat to exercise scheduler ordering
            // and prove each awaited shutdown releases exclusive storage ownership.
            for _ in 0..<8 {
                let reopened = try await KauswayClient.initialize(configuration: configuration(storage))
                try await verifyShutdown(reopened)
            }
        } catch { await client.shutdown(); throw error }
    }

    func testCancellationDuringDiscovery() async throws {
        let info = try await fixture("/settings")
        let gateway = try XCTUnwrap(info["holding_gateway"] as? String)
        let storage = directory()
        defer { try? FileManager.default.removeItem(at: storage) }
        let client = try await KauswayClient.initialize(configuration: configuration(storage, gateway: gateway))
        do {
            let task = Task { try await client.pair("K1-000000-000000-000000") }
            try await waitForStage(.resolving, client: client)
            task.cancel()
            do { _ = try await task.value; XCTFail("Expected discovery cancellation") }
            catch is CancellationError { }
            await client.shutdown()
        } catch { await client.shutdown(); throw error }
    }
}
