package io.github.xaque8787.kausway

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.channels.Channel
import org.junit.Assert.*
import org.junit.Test
import org.junit.Before
import org.junit.runner.RunWith
import android.util.Log
import android.util.Base64
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL

@RunWith(AndroidJUnit4::class)
class ClientLifecycleTest {
    private fun diagnosticsEnabled() = InstrumentationRegistry.getArguments().getString("kauswayDiagnostics") == "true"

    @Before fun enableDiagnosticsWhenRequested() {
        if (diagnosticsEnabled()) {
            val reply = JSONObject(NativeBridge.invoke(0, "enableTestDiagnostics", ""))
            check(reply.getBoolean("ok") && reply.getJSONObject("value").getBoolean("enabled")) {
                "Requested native diagnostics could not be enabled"
            }
            logNetwork("before_test")
        }
        InstrumentationRegistry.getArguments().getString("kauswayExpectedInterface")?.let { expected ->
            val context = InstrumentationRegistry.getInstrumentation().targetContext
            val connectivity = context.getSystemService(ConnectivityManager::class.java)
            val active = connectivity.activeNetwork
            val links = active?.let { connectivity.getLinkProperties(it) }
            assertNotNull("Emulator must have an active default network before native initialization", active)
            assertEquals("Emulator active default interface changed after readiness", expected, links?.interfaceName)
            assertTrue("Emulator default network must have a usable IPv4 address", links?.linkAddresses?.any {
                it.address is java.net.Inet4Address && !it.address.isLoopbackAddress &&
                    !it.address.isLinkLocalAddress && !it.address.isAnyLocalAddress && !it.address.isMulticastAddress
            } == true)
            assertTrue("Emulator default network must have an IPv4 default route", links?.routes?.any {
                it.isDefaultRoute && it.destination.address is java.net.Inet4Address
            } == true)
        }
    }

    private fun logNetwork(reason: String, network: Network? = null, properties: LinkProperties? = null) {
        if (!diagnosticsEnabled()) return
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val connectivity = context.getSystemService(ConnectivityManager::class.java)
        val active = connectivity.activeNetwork
        val selected = network ?: active
        val links = properties ?: selected?.let { connectivity.getLinkProperties(it) }
        val capabilities = selected?.let { connectivity.getNetworkCapabilities(it) }
        val record = JSONObject().put("event", "android_network").put("reason", reason)
            .put("elapsed_ms", android.os.SystemClock.elapsedRealtime())
            .put("network", selected?.networkHandle ?: JSONObject.NULL)
            .put("active_network", active?.networkHandle ?: JSONObject.NULL)
            .put("interface", links?.interfaceName ?: JSONObject.NULL)
            .put("addresses", JSONArray(links?.linkAddresses?.map { it.toString() } ?: emptyList<String>()))
            .put("routes", JSONArray(links?.routes?.map { route -> JSONObject()
                .put("destination", route.destination.toString())
                .put("gateway", route.gateway?.hostAddress ?: JSONObject.NULL) } ?: emptyList<JSONObject>()))
            .put("validated", capabilities?.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_VALIDATED) ?: false)
        Log.i("KauswayFixture", record.toString())
    }

    private fun logStage(name: String, outcome: String) {
        if (diagnosticsEnabled()) Log.i("KauswayFixture", JSONObject().put("event", "sdk_stage")
            .put("stage", name).put("outcome", outcome)
            .put("elapsed_ms", android.os.SystemClock.elapsedRealtime()).toString())
    }

    private suspend fun <T> stage(name: String, action: suspend () -> T): T = try {
        logStage(name, "begin")
        action().also { logStage(name, "ok") }
    } catch (error: Exception) {
        logStage(name, if (error is KauswayException) error.code.name else error.javaClass.simpleName)
        logNetwork("stage_failed")
        val detail = if (error is KauswayException) "${error.code}: ${error.message}"
            else "${error.javaClass.simpleName}: ${error.message}"
        throw AssertionError("Android SDK stage failed: $name ($detail)", error)
    }

    private fun verifyRunnerUdp(routes: String) {
        var reachable = false
        val failures = mutableListOf<String>()
        // 1200 bytes is the QUIC Initial minimum, unlike a small ping or TCP/ADB check.
        val marker = "kausway-emulator-udp-v1:${java.util.UUID.randomUUID()}".toByteArray()
        val payload = ByteArray(1200).also { marker.copyInto(it) }
        for (route in routes.split(',').take(8)) {
            try {
                val host = route.substringBeforeLast(':')
                val port = route.substringAfterLast(':').toInt()
                DatagramSocket().use { socket ->
                    socket.soTimeout = 1500
                    socket.connect(InetAddress.getByName(host), port)
                    for (attempt in 1..3) {
                        socket.send(DatagramPacket(payload, payload.size))
                        val reply = DatagramPacket(ByteArray(1201), 1201)
                        try {
                            socket.receive(reply)
                        } catch (error: SocketTimeoutException) {
                            if (attempt == 3) throw error
                            continue
                        }
                        check(reply.length == payload.size && reply.data.copyOf(reply.length).contentEquals(payload)) {
                            "UDP probe returned unexpected bytes"
                        }
                        break
                    }
                }
                reachable = true
                Log.i("KauswayFixture", "1200-byte UDP round trip succeeded: $route")
            } catch (error: Exception) {
                val failure = "$route: ${error.javaClass.simpleName}"
                failures.add(failure)
                Log.i("KauswayFixture", "UDP route failed: $failure")
            }
        }
        check(reachable) { "No bidirectional 1200-byte UDP route from emulator to runner: ${failures.joinToString()}" }
    }

    @Test fun nativeLifecycleAndStorage() = runBlocking {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val storage = File(context.noBackupFilesDir, "test-${System.nanoTime()}")
        val client = KauswayClient.initialize(context, KauswayConfig(storage, relayUrl = "none"))
        try {
            assertEquals(ConnectionState.IDLE, client.getStatus().state)
            try { client.pair("invalid"); fail("Expected invalid invitation") }
            catch (e: KauswayException) { assertEquals(KauswayErrorCode.INVALID_INVITATION, e.code) }
            try { client.startProxy(); fail("Expected not paired") }
            catch (e: KauswayException) { assertEquals(KauswayErrorCode.NOT_PAIRED, e.code) }
            client.notifyNetworkChange()
            client.stopProxy(); client.stopProxy(); client.forgetPairing()
            assertTrue(File(storage, "client.key").isFile)
        } finally { client.shutdown(); client.shutdown(); storage.deleteRecursively() }
    }
    @Test fun networkChangeReachesNativeWhilePairingIsPending() = runBlocking {
        val invitation = InstrumentationRegistry.getArguments().getString("kauswayInvite")
        org.junit.Assume.assumeTrue("No real host fixture supplied", invitation != null)
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val storage = File(context.noBackupFilesDir, "network-${System.nanoTime()}")
        val client = KauswayClient.initialize(context, KauswayConfig(storage, relayUrl = "none"))
        try {
            // Keep QUIC pending on a silent local socket; the real host token is never redeemed.
            DatagramSocket(0, InetAddress.getByName("127.0.0.1")).use { sink ->
                val prefix = "kausway://invite/"
                require(requireNotNull(invitation).startsWith(prefix))
                val doc = JSONObject(String(Base64.decode(invitation.removePrefix(prefix), Base64.URL_SAFE), Charsets.UTF_8))
                doc.getJSONObject("addr").put("addrs", JSONArray().put(JSONObject().put("Ip", "127.0.0.1:${sink.localPort}")))
                val pendingInvite = prefix + Base64.encodeToString(doc.toString().toByteArray(Charsets.UTF_8),
                    Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
                val pairing = async {
                    try { client.pair(pendingInvite); null } catch (error: KauswayException) { error }
                }
                var notification: kotlinx.coroutines.Deferred<Unit>? = null
                var outcome: KauswayException? = null
                try {
                    withTimeout(5000) {
                        while (client.getPairingProgress() != PairingStage.CONNECTING) delay(20)
                    }
                    val refresh = async { client.notifyNetworkChange() }
                    notification = refresh
                    val refreshed = withTimeoutOrNull(5000) { refresh.await(); true } ?: false
                    assertTrue("Network refresh must not wait for the pairing deadline", refreshed)
                    assertEquals(PairingStage.CONNECTING, client.getPairingProgress())
                } finally {
                    client.cancelPairing()
                    outcome = pairing.await()
                    notification?.await()
                }
                assertEquals(KauswayErrorCode.CANCELLED, outcome?.code)
            }
        } finally { client.shutdown(); storage.deleteRecursively() }
    }
    /** Optional real host fixture provided by scripts/android/emulator-e2e.sh. */
    @Test fun realHostRangeAndReconnect() = runBlocking {
        val invite = InstrumentationRegistry.getArguments().getString("kauswayInvite")
        org.junit.Assume.assumeTrue("No real host fixture supplied", invite != null)
        InstrumentationRegistry.getArguments().getString("kauswayUdpProbe")?.let { routes ->
            stage("runner UDP preflight") { verifyRunnerUdp(routes) }
        }
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val storage = File(context.noBackupFilesDir, "pair-${System.nanoTime()}")
        val client = KauswayClient.initialize(context, KauswayConfig(storage, relayUrl = "none"))
        // Android cannot supply native route-change events to Iroh automatically.
        // Exercise the same caller-owned callback contract used by the companion/sample.
        val connectivity = context.getSystemService(ConnectivityManager::class.java)
        val changes = Channel<Unit>(Channel.CONFLATED)
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { logNetwork("available", network); changes.trySend(Unit) }
            override fun onLost(network: Network) { logNetwork("lost", network); changes.trySend(Unit) }
            override fun onLinkPropertiesChanged(network: Network, properties: LinkProperties) {
                logNetwork("link_properties", network, properties); changes.trySend(Unit)
            }
        }
        val monitor = launch { for (change in changes) stage("network refresh") { client.notifyNetworkChange() } }
        var registered = false
        try {
            connectivity.registerDefaultNetworkCallback(callback)
            registered = true
            stage("initial network refresh") { client.notifyNetworkChange() }
            stage("pair invitation") { client.pair(requireNotNull(invite)) }
            val connection = stage("start proxy after pairing") { client.startProxy() }
            assertEquals(connection, stage("reuse running proxy") { client.startProxy() })
            val root = URL(connection.proxyUrl).let { "http://${it.host}:${it.port}/" }
            val forbidden = URL(root + "movie.bin").openConnection() as HttpURLConnection
            forbidden.connectTimeout = 15000; forbidden.readTimeout = 15000
            try { assertEquals(403, forbidden.responseCode) } finally { forbidden.disconnect() }
            try { client.startProxy(ProxyOptions(protectUrl = false)); fail("Expected proxy options conflict") }
            catch (e: KauswayException) { assertEquals(KauswayErrorCode.CONFIGURATION, e.code) }
            val http = URL(connection.proxyUrl + "movie.bin").openConnection() as HttpURLConnection
            http.setRequestProperty("Range", "bytes=10-19")
            http.connectTimeout = 15000; http.readTimeout = 15000
            try {
                assertEquals(206, http.responseCode)
                assertEquals(10, http.inputStream.use { it.readBytes().size })
            } finally { http.disconnect() }
            assertEquals(AuthorizationStatus.AUTHORIZED, client.getStatus().authorization)
            client.notifyNetworkChange()
            client.stopProxy()
            assertNotEquals(connection.proxyUrl, stage("restart proxy after stop") { client.startProxy() }.proxyUrl)
            client.stopProxy()
            val port = java.net.ServerSocket(0).use { it.localPort }
            val options = ProxyOptions(port = port, protectUrl = false)
            val plain = stage("companion root proxy") { client.startProxy(options) }
            assertEquals("http://127.0.0.1:$port/", plain.proxyUrl)
            assertEquals(plain, client.startProxy(options))
            val range = URL(plain.proxyUrl + "movie.bin").openConnection() as HttpURLConnection
            range.setRequestProperty("Range", "bytes=10-19")
            range.connectTimeout = 15000; range.readTimeout = 15000
            try {
                assertEquals(206, range.responseCode)
                assertEquals(10, range.inputStream.use { it.readBytes().size })
            } finally { range.disconnect() }
            try { client.startProxy(); fail("Expected legacy call to reject root proxy") }
            catch (e: KauswayException) { assertEquals(KauswayErrorCode.CONFIGURATION, e.code) }
            client.forgetPairing()
        } finally {
            if (registered) connectivity.unregisterNetworkCallback(callback)
            changes.close()
            monitor.cancelAndJoin()
            client.shutdown()
            storage.deleteRecursively()
        }
    }
}
