package io.github.xaque8787.kausway.companion

import android.app.Instrumentation
import android.content.ComponentName
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.Message
import android.os.Messenger
import android.os.ResultReceiver
import android.util.Log
import org.json.JSONObject
import java.io.Closeable
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** Framework-only IPC from the separately installed test application/UID. */
internal class ExternalConsumerSession(private val instrumentation: Instrumentation) : Closeable {
    data class State(
        val uid: Int = -1, val pid: Int = -1,
        val resumed: Boolean = false, val focused: Boolean = false, val destroyed: Boolean = false,
        val complete: Boolean = false, val status: Int = -1, val bytes: Int = 0, val error: String? = null,
    ) {
        fun json(): JSONObject = JSONObject().put("uid", uid).put("pid", pid)
            .put("resumed", resumed).put("focused", focused).put("destroyed", destroyed)
            .put("complete", complete).put("status", status).put("bytes", bytes)
            .put("error", error ?: JSONObject.NULL)
    }
    private val latest = AtomicReference(State())
    val state: State get() = latest.get()
    private val controller = AtomicReference<Messenger?>()
    private val closing = AtomicBoolean()
    private val closeSent = AtomicBoolean()
    private val closeError = AtomicReference<String?>()
    private val finished = CountDownLatch(1)
    private var launched = false
    private val receiver = object : ResultReceiver(Handler(Looper.getMainLooper())) {
        @Suppress("DEPRECATION")
        override fun onReceiveResult(code: Int, data: Bundle) {
            controller.set(data.getParcelable("controller"))
            val value = State(data.getInt("uid", -1), data.getInt("pid", -1),
                data.getBoolean("resumed"), data.getBoolean("focused"), data.getBoolean("destroyed"),
                data.getBoolean("complete"), data.getInt("status", -1), data.getInt("bytes"), data.getString("error"))
            latest.set(value)
            Log.i("KauswayFixture", JSONObject().put("event", "consumer_callback").put("code", code)
                .put("state", value.json()).toString())
            if (code == ConsumerActivity.DESTROYED) finished.countDown()
            else if (closing.get()) requestClose()
        }
    }

    fun launch(url: String) {
        check(!launched) { "Consumer session can only be launched once" }
        launched = true
        instrumentation.targetContext.startActivity(Intent().setComponent(ComponentName(
            instrumentation.context.packageName, ConsumerActivity::class.java.name))
            .putExtra("url", url).putExtra(ConsumerActivity.RECEIVER, receiver)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK))
    }

    private fun requestClose() {
        val remote = controller.get() ?: return // A late startup callback also observes closing.
        if (!closeSent.compareAndSet(false, true)) return
        try { remote.send(Message.obtain(null, ConsumerActivity.CLOSE)) }
        catch (failure: android.os.RemoteException) {
            closeError.set(failure.javaClass.simpleName)
            finished.countDown()
        }
    }

    override fun close() {
        if (!launched || state.destroyed) return
        closing.set(true)
        requestClose()
        check(finished.await(15, TimeUnit.SECONDS)) { "External consumer did not acknowledge activity/task cleanup: ${state.json()}" }
        check(closeError.get() == null && state.destroyed) { "External consumer cleanup failed: ${closeError.get()}; ${state.json()}" }
    }
}
