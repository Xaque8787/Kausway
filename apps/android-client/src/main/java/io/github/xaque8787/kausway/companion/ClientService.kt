package io.github.xaque8787.kausway.companion

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.LinkProperties
import android.os.Binder
import android.os.Build
import android.os.IBinder
import io.github.xaque8787.kausway.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.io.File

enum class Phase { STOPPED, STARTING, PAIRING, RUNNING, STOPPING, ERROR }

data class ClientState(
    val phase: Phase = Phase.STOPPED,
    val paired: Boolean = false,
    val message: String = "Stopped",
    val proxyUrl: String? = null,
    val diagnostics: String = "",
) {
    val active: Boolean get() = phase in setOf(Phase.STARTING, Phase.PAIRING, Phase.RUNNING, Phase.STOPPING)
}

/** One process-owned client. Activities only observe/control this service. */
class ClientService : Service() {
    companion object {
        const val CONNECT = "kausway.CONNECT"
        const val STOP = "kausway.STOP"
        const val CANCEL = "kausway.CANCEL"
        const val FORGET = "kausway.FORGET"
        const val INVITATION = "invitation"
        const val PORT = "port"
        const val SETTINGS = "settings"
        const val RELAY = "relayUrl"
        private const val CHANNEL = "connection"
        private const val NOTIFICATION = 1
    }

    inner class LocalBinder : Binder() {
        val state: StateFlow<ClientState> get() = this@ClientService.state
        fun stop() { scope.launch { stopConnection(false) } }
    }
    private val binder = LocalBinder()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val mutableState = MutableStateFlow(ClientState())
    val state = mutableState.asStateFlow()
    private var client: KauswayClient? = null
    private var operation: Job? = null
    private var monitor: Job? = null
    private var stopping: Job? = null
    private var foreground = false
    private var networkRegistered = false
    private val storage: File get() = File(noBackupFilesDir, "kausway-client")
    private fun paired() = File(storage, "host.json").isFile

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) = changed()
        override fun onLost(network: Network) = changed()
        override fun onLinkPropertiesChanged(network: Network, properties: LinkProperties) = changed()
        private fun changed() {
            scope.launch {
                try { client?.notifyNetworkChange() } catch (_: Exception) { /* Status polling reports connection errors. */ }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        mutableState.value = ClientState(paired = paired())
        if (Build.VERSION.SDK_INT >= 26) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CHANNEL, getString(R.string.notifications), NotificationManager.IMPORTANCE_LOW).apply {
                    description = getString(R.string.notification_description)
                }
            )
        }
        try {
            getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(networkCallback)
            networkRegistered = true
        } catch (_: RuntimeException) { /* Binding can still work; never crash on optional monitoring. */ }
    }

    override fun onBind(intent: Intent): IBinder = binder

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            CONNECT -> {
                if (!state.value.active) {
                    try {
                        showForeground(getString(R.string.starting))
                        connect(intent.getStringExtra(INVITATION).orEmpty(), intent.getIntExtra(PORT, 8097))
                    } catch (_: RuntimeException) {
                        mutableState.value = ClientState(Phase.ERROR, paired(), "Android could not start the connection service. Open this app and try again.")
                        finishForeground()
                    }
                }
            }
            STOP, CANCEL -> stopConnection(false)
            FORGET -> {
                try {
                    showForeground("Removing saved pairing…")
                    stopConnection(true)
                } catch (_: RuntimeException) {
                    mutableState.value = ClientState(Phase.ERROR, paired(), "Open this app to remove pairing.")
                    finishForeground()
                }
            }
        }
        // Explicit user start only. A killed/force-stopped app retains pairing, not a fictional running listener.
        return START_NOT_STICKY
    }

    private suspend fun initialize(): KauswayClient {
        client?.let { return it }
        val relay = getSharedPreferences(SETTINGS, MODE_PRIVATE).getString(RELAY, null)?.trim()?.ifBlank { null }
        return KauswayClient.initialize(applicationContext,
            KauswayConfig(storage, deviceName = "Android companion", relayUrl = relay)).also {
                client = it
                // Catch changes delivered while initialize() was still creating the native client.
                it.notifyNetworkChange()
            }
    }

    private fun connect(invitation: String, port: Int) {
        mutableState.value = ClientState(Phase.STARTING, paired(), getString(R.string.starting))
        operation = scope.launch {
            var stage = "Client initialization"
            try {
                require(port in 1..65535) { "invalid port" }
                val sdk = initialize()
                if (invitation.isNotBlank()) {
                    stage = "Host pairing"
                    mutableState.value = ClientState(Phase.PAIRING, paired(), "Pairing…")
                    monitor = scope.launch {
                        while (isActive) {
                            val progress = try { sdk.getPairingProgress() }
                                catch (error: CancellationException) { throw error }
                                catch (_: Exception) { null }
                            val text = when (progress) {
                                PairingStage.RESOLVING -> "Resolving short code…"
                                PairingStage.CONNECTING -> "Connecting to host…"
                                null -> "Pairing…"
                            }
                            mutableState.value = state.value.copy(message = text)
                            delay(500)
                        }
                    }
                    sdk.pair(invitation.trim())
                    monitor?.cancelAndJoin()
                } else if (!paired()) {
                    throw KauswayException(KauswayErrorCode.NOT_PAIRED, "No saved pairing")
                }
                ensureActive()
                stage = "Local proxy startup"
                val connection = sdk.startProxy(ProxyOptions(port = port, protectUrl = false))
                ensureActive()
                mutableState.value = ClientState(Phase.RUNNING, true, "Local proxy running", connection.proxyUrl)
                showForeground("Local proxy running on port $port")
                monitor = scope.launch {
                    while (isActive) {
                        try {
                            val status = sdk.getStatus()
                            val observed = listOf(status.state.name, status.authorization.name,
                                "Path: ${status.path.name}", status.rttMs?.let { "RTT: ${it.toInt()} ms" }).filterNotNull().joinToString(" · ")
                            mutableState.value = state.value.copy(diagnostics = observed)
                        } catch (_: KauswayException) {
                            mutableState.value = state.value.copy(diagnostics = "Status unavailable; use Stop and reconnect if needed.")
                        }
                        delay(3000)
                    }
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                monitor?.cancelAndJoin()
                closeClient()
                mutableState.value = ClientState(Phase.ERROR, paired(), "$stage failed: ${describe(error)}")
                finishForeground()
            }
        }
    }

    private fun stopConnection(forget: Boolean) {
        if (stopping?.isActive == true) return
        mutableState.value = state.value.copy(phase = Phase.STOPPING, message = getString(R.string.stopping), proxyUrl = null)
        stopping = scope.launch {
            var failure: String? = null
            try {
                client?.cancelPairing()
                operation?.cancelAndJoin()
                monitor?.cancelAndJoin()
                if (forget) initialize().forgetPairing()
            } catch (error: Exception) {
                failure = describe(error)
            } finally {
                closeClient()
                mutableState.value = ClientState(if (failure == null) Phase.STOPPED else Phase.ERROR,
                    paired(), failure ?: getString(R.string.stopped))
                finishForeground()
            }
        }
    }

    private suspend fun closeClient() {
        val owned = client
        client = null
        try { owned?.shutdown() } catch (_: Exception) { /* Endpoint teardown is best effort after a failure. */ }
    }

    private fun describe(error: Exception): String {
        // Never expose raw exception messages, invitation inputs or native capability URLs.
        if (error !is KauswayException) return "Connection failed. Check your port, relay settings and host, then retry."
        return when (error.code) {
            KauswayErrorCode.NOT_PAIRED -> getString(R.string.pairing_required)
            KauswayErrorCode.INVALID_INVITATION -> "Invitation or short code is invalid. Check the input."
            KauswayErrorCode.RENDEZVOUS_NOT_FOUND, KauswayErrorCode.RENDEZVOUS_TIMEOUT,
            KauswayErrorCode.RENDEZVOUS_UNAVAILABLE -> "Code discovery failed. Wait for publication or use the full invitation URL."
            KauswayErrorCode.RENDEZVOUS_EXPIRED -> "Invitation expired. Create a new invitation."
            KauswayErrorCode.AUTHORIZATION_DENIED -> "Host denied access. Check device authorization or create a new invitation."
            KauswayErrorCode.STORAGE -> "Client storage is unavailable or already in use. Stop the connection and retry."
            KauswayErrorCode.CANCELLED -> "Pairing cancelled."
            KauswayErrorCode.CONFIGURATION -> "Check the selected port and relay settings. Stop before changing proxy options."
            else -> "${error.code}: check host connectivity and whether the selected port is already in use."
        }
    }

    @Suppress("DEPRECATION") // API 24–25 use the pre-channel notification builder.
    private fun showForeground(text: String) {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 1, Intent(this, ClientService::class.java).setAction(STOP), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL) else Notification.Builder(this)
        val notification = builder.setSmallIcon(R.drawable.ic_kausway).setContentTitle(getString(R.string.app_name))
            .setContentText(text).setContentIntent(open).setOngoing(true).setCategory(Notification.CATEGORY_SERVICE)
            .addAction(Notification.Action.Builder(null, getString(R.string.stop), stop).build()).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTIFICATION, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        else startForeground(NOTIFICATION, notification)
        foreground = true
    }

    private fun finishForeground() {
        if (foreground) stopForeground(STOP_FOREGROUND_REMOVE)
        foreground = false
        stopSelf()
    }

    override fun onDestroy() {
        if (networkRegistered) getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(networkCallback)
        scope.launch {
            client?.cancelPairing()
            operation?.cancelAndJoin()
            monitor?.cancelAndJoin()
            closeClient()
            scope.cancel()
        }
        super.onDestroy()
    }
}
