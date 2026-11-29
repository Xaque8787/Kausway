package io.github.xaque8787.kausway.companion

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.UiModeManager
import android.content.*
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.text.InputType
import android.view.View
import android.view.KeyEvent
import android.view.ViewGroup
import android.widget.*
import kotlinx.coroutines.*

/** Touch and D-pad UI; the foreground service owns all native resources. */
class MainActivity : Activity() {
    private val scope = MainScope()
    private var observing: Job? = null
    private var bound = false
    private var snapshot = ClientState()
    private lateinit var invitation: EditText
    private lateinit var port: EditText
    private lateinit var relay: EditText
    private lateinit var connect: Button
    private lateinit var stop: Button
    private lateinit var cancel: Button
    private lateinit var forget: Button
    private lateinit var address: TextView
    private lateinit var status: TextView
    private lateinit var pairing: TextView
    private lateinit var copy: Button
    private lateinit var browser: Button
    private val tv: Boolean get() = getSystemService(UiModeManager::class.java).currentModeType == Configuration.UI_MODE_TYPE_TELEVISION
    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, service: IBinder) {
            observing?.cancel()
            observing = scope.launch { (service as ClientService.LocalBinder).state.collect { render(it) } }
        }
        override fun onServiceDisconnected(name: ComponentName) {
            render(ClientState(message = "Service stopped. Reopen this screen to reconnect."))
        }
    }

    @android.annotation.SuppressLint("SetTextI18n") // Ports are protocol ASCII, not locale-formatted quantities.
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        val preferences = getSharedPreferences(ClientService.SETTINGS, MODE_PRIVATE)
        val wide = tv || resources.configuration.screenWidthDp >= 840
        val root = LinearLayout(this).apply {
            orientation = if (wide) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
            setPadding(dp(if (tv) 40 else 20), dp(24), dp(if (tv) 40 else 20), dp(24))
        }
        fun panel(): LinearLayout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(8), 0, dp(16), dp(12))
        }
        val left = panel()
        val right = panel()
        if (wide) {
            root.addView(ScrollView(this).apply { addView(left) }, LinearLayout.LayoutParams(0, -1, 1f))
            root.addView(ScrollView(this).apply { addView(right) }, LinearLayout.LayoutParams(0, -1, 1f))
            setContentView(root)
        } else {
            root.addView(left); root.addView(right)
            setContentView(ScrollView(this).apply { isFillViewport = true; addView(root) })
        }
        fun label(parent: LinearLayout, text: String, large: Boolean = false): TextView = TextView(this).apply {
            this.text = text
            textSize = if (large) (if (tv) 30f else 28f) else (if (tv) 19f else 16f)
            setTextColor(Color.rgb(224, 235, 245))
            setPadding(0, dp(8), 0, dp(12))
            parent.addView(this)
        }
        fun field(parent: LinearLayout, idValue: Int, hintValue: Int, type: Int): EditText {
            label(parent, getString(hintValue))
            return EditText(this).apply {
                id = idValue; hint = getString(hintValue); inputType = type
                textSize = if (tv) 20f else 18f
                setTextColor(Color.WHITE); setHintTextColor(Color.LTGRAY)
                minHeight = dp(56); isSingleLine = true
                setPadding(dp(12), dp(8), dp(12), dp(8))
                setBackgroundResource(R.drawable.control_background)
                // Single-line editors use left/right for the caret; up/down navigate the form.
                setOnKeyListener { view, key, event ->
                    val direction = when (key) {
                        KeyEvent.KEYCODE_DPAD_DOWN -> View.FOCUS_DOWN
                        KeyEvent.KEYCODE_DPAD_UP -> View.FOCUS_UP
                        else -> null
                    }
                    if (direction == null) false else {
                        if (event.action == KeyEvent.ACTION_DOWN) view.focusSearch(direction)?.requestFocus()
                        true
                    }
                }
                parent.addView(this, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(12) })
            }
        }
        fun button(parent: LinearLayout, idValue: Int, textValue: Int, action: () -> Unit): Button = Button(this).apply {
            id = idValue; setText(textValue); isAllCaps = false
            textSize = if (tv) 20f else 17f; setTextColor(Color.WHITE)
            minHeight = dp(56); isFocusable = true
            setBackgroundResource(R.drawable.control_background)
            setOnClickListener { action() }
            parent.addView(this, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(12) })
        }
        label(left, getString(R.string.app_name), true)
        pairing = label(left, getString(R.string.unpaired))
        invitation = field(left, R.id.invitation, R.string.invitation_hint, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        invitation.isSaveEnabled = false
        port = field(left, R.id.port, R.string.port_hint, InputType.TYPE_CLASS_NUMBER).apply {
            setText(preferences.getInt(ClientService.PORT, 8097).toString())
        }
        relay = field(left, R.id.relay, R.string.relay_hint, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI).apply {
            setText(preferences.getString(ClientService.RELAY, ""))
        }
        connect = button(left, R.id.connect, R.string.connect) { connect() }
        cancel = button(left, R.id.cancel_pairing, R.string.cancel) { command(ClientService.CANCEL) }
        forget = button(left, R.id.forget, R.string.forget) {
            AlertDialog.Builder(this).setTitle(R.string.forget_title).setMessage(R.string.forgot_confirm)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(R.string.confirm_forget) { _, _ -> command(ClientService.FORGET) }.show()
        }
        invitation.nextFocusDownId = R.id.port
        port.nextFocusUpId = R.id.invitation
        port.nextFocusDownId = R.id.relay
        relay.nextFocusUpId = R.id.port
        relay.nextFocusDownId = R.id.connect
        connect.nextFocusUpId = R.id.relay
        label(right, getString(R.string.status_title), true)
        status = label(right, getString(R.string.stopped)).apply { id = R.id.connection_status; accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        address = label(right, "—", true).apply { id = R.id.proxy_address; setTextIsSelectable(!tv) }
        stop = button(right, R.id.stop, R.string.stop) { command(ClientService.STOP) }
        copy = button(right, R.id.copy_address, R.string.copy) {
            snapshot.proxyUrl?.let { getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Kausway local server", it)) }
            Toast.makeText(this, R.string.copied, Toast.LENGTH_SHORT).show()
        }
        browser = button(right, R.id.open_browser, R.string.browser) {
            snapshot.proxyUrl?.let {
                try { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(it))) }
                catch (_: ActivityNotFoundException) { Toast.makeText(this, R.string.no_browser, Toast.LENGTH_LONG).show() }
            }
        }
        browser.visibility = if (tv) View.GONE else View.VISIBLE
        label(right, getString(R.string.usage))
        label(right, getString(R.string.local_access))
        if (wide) {
            connect.nextFocusRightId = R.id.stop
            stop.nextFocusLeftId = R.id.connect
            copy.nextFocusLeftId = R.id.connect
        }
        render(ClientState())
        invitation.requestFocus()
    }

    override fun onStart() {
        super.onStart()
        bound = bindService(Intent(this, ClientService::class.java), connection, BIND_AUTO_CREATE)
    }
    override fun onStop() {
        observing?.cancel()
        if (bound) unbindService(connection)
        bound = false
        super.onStop()
    }
    override fun onDestroy() { scope.cancel(); super.onDestroy() }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        render(snapshot)
    }

    private fun connect() {
        val selected = port.text.toString().toIntOrNull()
        if (selected == null || selected !in 1..65535) { port.error = getString(R.string.invalid_port); port.requestFocus(); return }
        if (!snapshot.paired && invitation.text.isBlank()) { invitation.error = getString(R.string.pairing_required); invitation.requestFocus(); return }
        getSharedPreferences(ClientService.SETTINGS, MODE_PRIVATE).edit()
            .putInt(ClientService.PORT, selected).putString(ClientService.RELAY, relay.text.toString().trim()).apply()
        val intent = Intent(this, ClientService::class.java).setAction(ClientService.CONNECT)
            .putExtra(ClientService.PORT, selected).putExtra(ClientService.INVITATION, invitation.text.toString())
        if (launch(intent)) {
            invitation.text.clear()
            getSystemService(android.view.inputmethod.InputMethodManager::class.java)
                .hideSoftInputFromWindow(invitation.windowToken, 0)
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
            }
        }
    }

    private fun command(action: String) { launch(Intent(this, ClientService::class.java).setAction(action)) }
    private fun launch(intent: Intent): Boolean = try {
        if (Build.VERSION.SDK_INT >= 26 && intent.action in setOf(ClientService.CONNECT, ClientService.FORGET)) startForegroundService(intent)
        else startService(intent)
        true
    } catch (_: RuntimeException) {
        Toast.makeText(this, "Android could not start the service. Keep this app visible and retry.", Toast.LENGTH_LONG).show()
        false
    }

    private fun render(value: ClientState) {
        val previous = snapshot.phase
        snapshot = value
        pairing.setText(if (value.paired) R.string.paired else R.string.unpaired)
        val notificationHint = if (value.active && !getSystemService(android.app.NotificationManager::class.java).areNotificationsEnabled())
            getString(R.string.notification_denied) else ""
        status.text = listOf(value.message, value.diagnostics, notificationHint).filter { it.isNotBlank() }.joinToString("\n")
        address.text = value.proxyUrl ?: "—"
        invitation.isEnabled = !value.active
        port.isEnabled = !value.active
        relay.isEnabled = !value.active
        connect.isEnabled = !value.active
        stop.isEnabled = value.active && value.phase != Phase.STOPPING
        cancel.visibility = if (value.phase in setOf(Phase.PAIRING, Phase.STARTING)) View.VISIBLE else View.GONE
        forget.isEnabled = value.paired && !value.active
        copy.isEnabled = value.proxyUrl != null
        browser.isEnabled = value.proxyUrl != null
        listOf(invitation, port, relay, connect, stop, forget, copy, browser).forEach {
            it.alpha = if (it.isEnabled) 1f else 0.45f
        }
        if (tv && previous != value.phase) {
            when (value.phase) {
                Phase.STARTING, Phase.PAIRING -> cancel.requestFocus()
                Phase.RUNNING -> stop.requestFocus()
                Phase.STOPPED, Phase.ERROR -> connect.requestFocus()
                Phase.STOPPING -> Unit
            }
        } else if (!tv && previous != value.phase && value.phase in setOf(Phase.RUNNING, Phase.ERROR)) {
            status.post { status.requestRectangleOnScreen(android.graphics.Rect(0, 0, status.width, status.height), false) }
        }
    }
}
