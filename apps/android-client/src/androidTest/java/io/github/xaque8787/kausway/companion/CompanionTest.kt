package io.github.xaque8787.kausway.companion

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.WindowInsets
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.uiautomator.UiDevice
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TestWatcher
import org.junit.runner.Description
import org.junit.runner.RunWith
import java.io.Closeable
import java.io.File
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

@RunWith(AndroidJUnit4::class)
class CompanionTest {
    private val instrumentation get() = InstrumentationRegistry.getInstrumentation()
    private val context get() = instrumentation.targetContext
    private val device get() = UiDevice.getInstance(instrumentation)
    @Volatile private var activity: MainActivity? = null
    @Volatile private var consumer: ExternalConsumerSession? = null
    private val lastUi = AtomicReference("{}")
    private var servicePhase: (() -> Phase?)? = null

    @get:Rule val failures = object : TestWatcher() {
        override fun failed(error: Throwable, description: Description) { evidence("failed:${description.methodName}", error) }
    }

    @Before fun prepareUiAutomation() {
        // Initialize its accessibility connection before either application's window transition.
        device.waitForIdle()
    }

    private fun viewName(id: Int): String = try { context.resources.getResourceEntryName(id) }
        catch (_: android.content.res.Resources.NotFoundException) { id.toString() }

    private fun keyboardVisible(value: MainActivity): Boolean = Build.VERSION.SDK_INT >= 30 &&
        value.window.decorView.rootWindowInsets?.isVisible(WindowInsets.Type.ime()) == true

    /** Metadata only: never form text, invitation extras, proxy URLs, or a raw hierarchy. */
    private fun recordUi(value: MainActivity, stage: String) {
        val snapshot = JSONObject().put("component", value.componentName.flattenToShortString())
            .put("lifecycle", ActivityLifecycleMonitorRegistry.getInstance().getLifecycleStageOf(value).name)
            .put("window_focus", value.hasWindowFocus()).put("destroyed", value.isDestroyed)
            .put("finishing", value.isFinishing).put("keyboard_visible", keyboardVisible(value))
            .put("focused_view", value.currentFocus?.id?.let { viewName(it) } ?: JSONObject.NULL)
        for (id in listOf(R.id.port, R.id.relay, R.id.connect)) {
            snapshot.put("${viewName(id)}_enabled", value.findViewById<android.view.View>(id)?.isEnabled)
        }
        val text = snapshot.toString()
        if (lastUi.getAndSet(text) != text) Log.i("KauswayFixture", JSONObject()
            .put("event", "companion_ui").put("stage", stage).put("state", snapshot).toString())
    }

    private fun evidence(stage: String, error: Throwable? = null) {
        val capture = FutureTask { activity?.let { recordUi(it, stage) } }
        val handler = Handler(Looper.getMainLooper())
        handler.post(capture)
        val captured = try { capture.get(2, TimeUnit.SECONDS); true } catch (_: Exception) {
            capture.cancel(false); handler.removeCallbacks(capture); false
        }
        Log.e("KauswayFixture", JSONObject().put("event", "companion_test_evidence").put("stage", stage)
            .put("capture_completed", captured).put("error_type", error?.javaClass?.simpleName ?: JSONObject.NULL)
            .put("main", JSONObject(lastUi.get())).put("consumer", consumer?.state?.json() ?: JSONObject.NULL)
            .put("service_phase", servicePhase?.invoke()?.name ?: JSONObject.NULL).toString())
    }

    private fun awaitCondition(message: String, timeout: Long = 45000, condition: () -> Boolean) {
        val end = SystemClock.elapsedRealtime() + timeout
        while (SystemClock.elapsedRealtime() < end) {
            if (condition()) return
            Thread.sleep(100)
        }
        evidence("timeout")
        fail(message)
    }

    private fun mainCondition(value: ActivityScenario<MainActivity>, stage: String, condition: (MainActivity) -> Boolean): Boolean {
        if (value.state != Lifecycle.State.RESUMED) return false
        var matches = false
        value.onActivity {
            activity = it
            recordUi(it, stage)
            matches = it.hasWindowFocus() && condition(it)
        }
        return matches
    }

    private fun awaitMainWindow(value: ActivityScenario<MainActivity>) {
        awaitCondition("Companion activity did not acquire window focus", 15000) {
            mainCondition(value, "await_window") { !it.isFinishing && it.window.decorView.isShown }
        }
    }

    private fun withMainActivity(block: (ActivityScenario<MainActivity>) -> Unit) {
        ActivityScenario.launch(MainActivity::class.java).use { value ->
            try {
                value.onActivity { activity = it; recordUi(it, "launched") }
                awaitMainWindow(value)
                block(value)
            } catch (error: Throwable) {
                evidence("before_activity_cleanup", error)
                throw error
            } finally { activity = null }
        }
    }

    private fun withConsumer(block: (ExternalConsumerSession) -> Unit) {
        ExternalConsumerSession(instrumentation).use { value ->
            consumer = value
            try { block(value) } catch (error: Throwable) {
                evidence("before_consumer_cleanup", error)
                throw error
            }
        }
    }

    @Test fun remoteFocusReachesConnectWithoutTouch() {
        withMainActivity { value ->
            instrumentation.setInTouchMode(false)
            value.onActivity {
                val port = it.findViewById<EditText>(R.id.port)
                assertTrue("Port field must accept initial focus", port.requestFocus())
                it.getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(port.windowToken, 0)
            }
            awaitCondition("Port field/window not ready for D-pad navigation or keyboard remained visible", 5000) {
                mainCondition(value, "port_focus") { it.findViewById<EditText>(R.id.port).hasFocus() && !keyboardVisible(it) }
            }
            for ((id, transition) in listOf(R.id.relay to "port -> relay", R.id.connect to "relay -> Connect")) {
                assertTrue("D-pad Down input injection failed: $transition", device.pressDPadDown())
                awaitCondition("D-pad focus transition failed: $transition; last UI=${lastUi.get()}", 5000) {
                    mainCondition(value, transition) { it.findViewById<android.view.View>(id).hasFocus() }
                }
            }
        }
    }

    @Test fun externalConsumerCleanupSurvivesAssertionFailure() {
        withMainActivity {
            val value = ExternalConsumerSession(instrumentation)
            consumer = value
            val unusedPort = ServerSocket(0).use { it.localPort }
            val failure = assertThrows(AssertionError::class.java) {
                value.use {
                    it.launch("http://127.0.0.1:$unusedPort/movie.bin")
                    awaitCondition("Consumer did not report its failed HTTP request", 30000) { it.state.complete }
                    assertNotNull("A failed request must not be reported as successful", it.state.error)
                    assertEquals(instrumentation.context.applicationInfo.uid, it.state.uid)
                    assertNotEquals(context.applicationInfo.uid, it.state.uid)
                    throw AssertionError("intentional consumer cleanup check")
                }
            }
            assertEquals("intentional consumer cleanup check", failure.message)
            assertTrue("Cleanup failure must not be hidden as a suppressed exception", failure.suppressed.isEmpty())
            assertTrue("External activity/task must be destroyed even after an assertion fails", value.state.destroyed)
            value.close() // Repeated teardown must be harmless.
        }
    }

    @Suppress("DEPRECATION") // Android still exposes this process's own running services.
    @Test fun anotherApplicationUsesForegroundProxyAndPairingSurvivesReconnect() {
        val invite = InstrumentationRegistry.getArguments().getString("kauswayInvite")
        assumeTrue("Real host fixture not supplied", invite != null)
        context.getSharedPreferences(ClientService.SETTINGS, Context.MODE_PRIVATE).edit()
            .putString(ClientService.RELAY, "none").commit()
        if (Build.VERSION.SDK_INT >= 33) {
            instrumentation.uiAutomation.grantRuntimePermission(context.packageName, android.Manifest.permission.POST_NOTIFICATIONS)
        }
        val ready = CountDownLatch(1)
        val binder = AtomicReference<ClientService.LocalBinder?>()
        val connection = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, service: IBinder) {
                binder.set(service as ClientService.LocalBinder); ready.countDown()
            }
            override fun onServiceDisconnected(name: ComponentName) { binder.set(null) }
        }
        assertTrue("Could not bind companion service", context.bindService(Intent(context, ClientService::class.java), connection, Context.BIND_AUTO_CREATE))
        val binding = object : Closeable {
            override fun close() {
                try {
                    if (binder.get() != null) {
                        instrumentation.runOnMainSync { binder.get()?.stop() }
                        awaitCondition("Service cleanup did not finish") { binder.get()?.state?.value?.phase == Phase.STOPPED }
                    }
                } finally { context.unbindService(connection) }
            }
        }
        // use() retains the original test failure if either consumer or service cleanup also fails.
        binding.use {
            assertTrue("Companion service binding timed out", ready.await(15, TimeUnit.SECONDS))
            val client = requireNotNull(binder.get())
            servicePhase = { client.state.value.phase }
            val port = ServerSocket(0).use { it.localPort }
            withMainActivity { value ->
                value.onActivity {
                    it.findViewById<EditText>(R.id.invitation).setText(requireNotNull(invite))
                    it.findViewById<EditText>(R.id.port).setText(port.toString())
                    it.findViewById<Button>(R.id.connect).performClick()
                }
                awaitCondition("Companion did not start the proxy") {
                    assertNotEquals("Service failed: ${client.state.value.message}", Phase.ERROR, client.state.value.phase)
                    client.state.value.phase == Phase.RUNNING
                }
                val url = "http://127.0.0.1:$port/"
                assertEquals(url, client.state.value.proxyUrl)
                val identity = File(context.noBackupFilesDir, "kausway-client/client.key").readBytes()
                withConsumer { external ->
                    external.launch(url + "movie.bin")
                    awaitCondition("External consumer did not complete Range request while owning foreground window", 30000) {
                        val result = external.state
                        if (result.complete) {
                            assertNull("External request failed: ${result.error}", result.error)
                            assertEquals("External Range status", 206, result.status)
                            assertEquals("External Range byte count", 10, result.bytes)
                            assertEquals("Callback must originate from the external application's UID", instrumentation.context.applicationInfo.uid, result.uid)
                            assertNotEquals("Consumer must run under another UID", context.applicationInfo.uid, result.uid)
                            assertNotEquals("Consumer must run in another process", android.os.Process.myPid(), result.pid)
                        }
                        result.complete && result.resumed && result.focused && !result.destroyed
                    }
                    var mainFocused = true
                    instrumentation.runOnMainSync { mainFocused = requireNotNull(activity).hasWindowFocus() }
                    assertFalse("Companion window must not own foreground focus while consumer is active", mainFocused)
                    assertEquals(Phase.RUNNING, client.state.value.phase)
                    assertTrue("Android must report the connection service as foreground",
                        context.getSystemService(android.app.ActivityManager::class.java).getRunningServices(20)
                            .any { it.service.className == ClientService::class.java.name && it.foreground })
                    // System-consumed Home can return false even after backgrounding both apps.
                    // Record that status, then require the actual lifecycle/window transition.
                    Log.i("KauswayFixture", JSONObject().put("event", "home_input")
                        .put("reported_success", device.pressHome()).toString())
                    awaitCondition("Home did not background the external consumer", 15000) {
                        !external.state.resumed && !external.state.focused && value.state == Lifecycle.State.CREATED
                    }
                    assertEquals(Phase.RUNNING, client.state.value.phase)
                    context.startService(Intent(context, ClientService::class.java).setAction(ClientService.STOP))
                    awaitCondition("Stop did not finish") { client.state.value.phase == Phase.STOPPED }
                    assertTrue("Pairing must be retained", client.state.value.paired)
                    try { Socket("127.0.0.1", port).close(); fail("Stopped listener is still reachable") }
                    catch (_: java.io.IOException) { }
                    // Bring the existing task back as a user would; don't rely on accessibility text.
                    device.executeShellCommand("am start -W -a android.intent.action.MAIN " +
                        "-c android.intent.category.LAUNCHER -f 0x10200000 " +
                        "-n ${context.packageName}/${MainActivity::class.java.name}")
                    awaitMainWindow(value)
                    awaitCondition("Reconnect controls did not become ready", 15000) {
                        mainCondition(value, "reconnect_ready") { it.findViewById<Button>(R.id.connect).isEnabled }
                    }
                    value.onActivity {
                        assertTrue("Reconnect must use saved pairing", it.findViewById<EditText>(R.id.invitation).text.isBlank())
                        assertEquals(port.toString(), it.findViewById<EditText>(R.id.port).text.toString())
                        it.findViewById<Button>(R.id.connect).performClick()
                    }
                    awaitCondition("Saved pairing did not reconnect") { client.state.value.phase == Phase.RUNNING }
                    assertArrayEquals(identity, File(context.noBackupFilesDir, "kausway-client/client.key").readBytes())
                }
            }
        }
    }
}
