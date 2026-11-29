package io.github.xaque8787.kausway.companion

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.Build
import android.os.IBinder
import android.widget.Button
import android.widget.EditText
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.Until
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
class CompanionTest {
    private val instrumentation get() = InstrumentationRegistry.getInstrumentation()
    private val context get() = instrumentation.targetContext
    private val device get() = UiDevice.getInstance(instrumentation)

    private fun awaitCondition(message: String, timeout: Long = 45000, condition: () -> Boolean) {
        val end = System.currentTimeMillis() + timeout
        while (System.currentTimeMillis() < end) {
            if (condition()) return
            Thread.sleep(100)
        }
        fail(message)
    }

    @Test fun remoteFocusReachesConnectWithoutTouch() {
        ActivityScenario.launch(MainActivity::class.java).use { scenario ->
            instrumentation.setInTouchMode(false)
            scenario.onActivity { it.findViewById<EditText>(R.id.port).requestFocus() }
            device.waitForIdle()
            device.pressDPadDown()
            device.waitForIdle()
            device.pressDPadDown()
            device.waitForIdle()
            scenario.onActivity { assertTrue("Connect must be reachable by D-pad; focused ID ${it.currentFocus?.id}", it.findViewById<Button>(R.id.connect).hasFocus()) }
        }
    }

    @Suppress("DEPRECATION") // Android still exposes this process's own running services.
    @Test fun anotherApplicationUsesForegroundProxyAndPairingSurvivesReconnect() {
        val invite = InstrumentationRegistry.getArguments().getString("kauswayInvite")
        assumeTrue("Real host fixture not supplied", invite != null)
        context.getSharedPreferences(ClientService.SETTINGS, Context.MODE_PRIVATE).edit()
            .putString(ClientService.RELAY, "none").commit()
        if (Build.VERSION.SDK_INT >= 33) {
            android.os.ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(
                "pm grant ${context.packageName} android.permission.POST_NOTIFICATIONS")).use { it.readBytes() }
        }
        val ready = CountDownLatch(1)
        var binder: ClientService.LocalBinder? = null
        val binding = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, service: IBinder) {
                binder = service as ClientService.LocalBinder
                ready.countDown()
            }
            override fun onServiceDisconnected(name: ComponentName) { binder = null }
        }
        assertTrue(context.bindService(Intent(context, ClientService::class.java), binding, Context.BIND_AUTO_CREATE))
        assertTrue(ready.await(15, TimeUnit.SECONDS))
        val port = ServerSocket(0).use { it.localPort }
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                scenario.onActivity {
                    it.findViewById<EditText>(R.id.invitation).setText(requireNotNull(invite))
                    it.findViewById<EditText>(R.id.port).setText(port.toString())
                    it.findViewById<Button>(R.id.connect).performClick()
                }
                awaitCondition("Companion did not start the proxy") {
                    val state = binder?.state?.value
                    assertNotEquals("Service failed: ${state?.message}", Phase.ERROR, state?.phase)
                    state?.phase == Phase.RUNNING
                }
                val url = "http://127.0.0.1:$port/"
                assertEquals(url, binder!!.state.value.proxyUrl)
                val identity = File(context.noBackupFilesDir, "kausway-client/client.key").readBytes()
                // Launch an activity installed in another application/UID, not an in-process HTTP helper.
                val consumerPackage = instrumentation.context.packageName
                assertNotEquals(context.applicationInfo.uid, instrumentation.context.applicationInfo.uid)
                context.startActivity(Intent().setComponent(ComponentName(consumerPackage, ConsumerActivity::class.java.name))
                    .putExtra("url", url + "movie.bin").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                assertTrue(device.wait(Until.hasObject(By.text("Range: 206; bytes: 10")), 30000))
                assertEquals(consumerPackage, device.currentPackageName)
                assertEquals(Phase.RUNNING, binder!!.state.value.phase)
                assertTrue("Android must report the connection service as foreground",
                    context.getSystemService(android.app.ActivityManager::class.java).getRunningServices(20)
                        .any { it.service.className == ClientService::class.java.name && it.foreground })
                device.pressHome()
                assertEquals(Phase.RUNNING, binder!!.state.value.phase)
                context.startService(Intent(context, ClientService::class.java).setAction(ClientService.STOP))
                awaitCondition("Stop did not finish") { binder?.state?.value?.phase == Phase.STOPPED }
                assertTrue("Pairing must be retained", binder!!.state.value.paired)
                try { Socket("127.0.0.1", port).close(); fail("Stopped listener is still reachable") }
                catch (_: java.io.IOException) { }
                // ActivityScenario.resume only dismisses its own test activities. After Home,
                // relaunch the existing task as a user would before interacting with its UI.
                // NEW_TASK | RESET_TASK_IF_NEEDED preserves this activity and its saved pairing.
                device.executeShellCommand("am start -W -a android.intent.action.MAIN " +
                    "-c android.intent.category.LAUNCHER -f 0x10200000 " +
                    "-n ${context.packageName}/${MainActivity::class.java.name}")
                assertTrue("Companion did not return to the foreground",
                    device.wait(Until.hasObject(By.res(context.packageName, "connect")), 15000))
                scenario.onActivity {
                    assertTrue("Reconnect must use saved pairing", it.findViewById<EditText>(R.id.invitation).text.isBlank())
                    assertEquals(port.toString(), it.findViewById<EditText>(R.id.port).text.toString())
                    it.findViewById<Button>(R.id.connect).performClick()
                }
                awaitCondition("Saved pairing did not reconnect") { binder?.state?.value?.phase == Phase.RUNNING }
                assertArrayEquals(identity, File(context.noBackupFilesDir, "kausway-client/client.key").readBytes())
            }
        } finally {
            instrumentation.runOnMainSync { binder?.stop() }
            awaitCondition("Service cleanup did not finish") { binder?.state?.value?.phase == Phase.STOPPED }
            context.unbindService(binding)
        }
    }
}
