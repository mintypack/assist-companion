package io.github.mintypack.companion.ui

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import io.github.mintypack.companion.R
import io.github.mintypack.companion.net.parseWake
import io.github.mintypack.companion.settings.TabletSettings
import io.github.mintypack.companion.settings.tabletSettingsStore
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * First run: asks for the backend address and checks it, then asks for the microphone,
 * notification and "Display over other apps" permissions, then opens the stage.
 */
class SetupActivity : Activity() {
    private val http = OkHttpClient.Builder().callTimeout(5, TimeUnit.SECONDS).build()
    private var check: Call? = null

    private lateinit var address: EditText
    private lateinit var checkButton: Button
    private lateinit var status: TextView
    private lateinit var settingsButton: Button
    private lateinit var overlayButton: Button
    private lateinit var skipOverlayButton: Button

    // All of these are saved across recreation, for example a rotation
    private var progress = SetupProgress()

    // A system settings screen was opened by this activity and the owner has not come back yet
    private var settingsOpen = false

    // That screen actually covered this activity (onStop ran); only then does onResume mean "came back"
    private var settingsLeft = false

    // The runtime permission dialog is showing; its result advances setup
    private var permissionPending = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val padding = (24 * resources.displayMetrics.density).toInt()
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(padding, padding, padding, padding)
            // Keeps the content clear of the status and navigation bars
            fitsSystemWindows = true
        }
        layout.addView(TextView(this).apply {
            setText(R.string.setup_title)
            textSize = 26f
        })
        layout.addView(TextView(this).apply {
            setText(R.string.setup_intro)
            setPadding(0, padding / 2, 0, padding / 2)
        })
        layout.addView(TextView(this).apply { setText(R.string.setup_address_label) })
        address = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
            setText(tabletSettingsStore().load().backendUrl)
            setHint(R.string.setup_address_hint)
        }
        layout.addView(address)
        checkButton = Button(this).apply {
            setText(R.string.setup_check)
            setOnClickListener { checkAddress() }
        }
        layout.addView(checkButton)
        status = TextView(this).apply { setPadding(0, padding / 2, 0, padding / 2) }
        layout.addView(status)
        settingsButton = Button(this).apply {
            setText(R.string.setup_open_settings)
            visibility = View.GONE
            setOnClickListener { openAppSettings() }
        }
        layout.addView(settingsButton)
        overlayButton = Button(this).apply {
            setText(R.string.setup_overlay_open)
            visibility = View.GONE
            setOnClickListener { openOverlaySettings() }
        }
        layout.addView(overlayButton)
        skipOverlayButton = Button(this).apply {
            setText(R.string.setup_overlay_skip)
            visibility = View.GONE
            setOnClickListener {
                progress = progress.copy(overlaySkipped = true)
                advance()
            }
        }
        layout.addView(skipOverlayButton)
        setContentView(layout)

        if (savedInstanceState != null) {
            restore(savedInstanceState)
            // Shows the step setup was at; a pending dialog or settings screen advances by itself
            if (!permissionPending && !settingsOpen) advance()
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(KEY_ADDRESS, address.text.toString())
        outState.putBoolean(KEY_ADDRESS_CHECKED, progress.addressChecked)
        outState.putBoolean(KEY_MIC_ASKED, progress.micAsked)
        outState.putBoolean(KEY_OVERLAY_ASKED, progress.overlayAsked)
        outState.putBoolean(KEY_OVERLAY_RETURNED, progress.overlayReturned)
        outState.putBoolean(KEY_OVERLAY_SKIPPED, progress.overlaySkipped)
        outState.putBoolean(KEY_SETTINGS_OPEN, settingsOpen)
        outState.putBoolean(KEY_SETTINGS_LEFT, settingsLeft)
        outState.putBoolean(KEY_PERMISSION_PENDING, permissionPending)
    }

    private fun restore(state: Bundle) {
        address.setText(state.getString(KEY_ADDRESS, ""))
        progress = SetupProgress(
            addressChecked = state.getBoolean(KEY_ADDRESS_CHECKED),
            micAsked = state.getBoolean(KEY_MIC_ASKED),
            overlayAsked = state.getBoolean(KEY_OVERLAY_ASKED),
            overlayReturned = state.getBoolean(KEY_OVERLAY_RETURNED),
            overlaySkipped = state.getBoolean(KEY_OVERLAY_SKIPPED),
        )
        settingsOpen = state.getBoolean(KEY_SETTINGS_OPEN)
        settingsLeft = state.getBoolean(KEY_SETTINGS_LEFT)
        permissionPending = state.getBoolean(KEY_PERMISSION_PENDING)
    }

    override fun onStop() {
        super.onStop()
        if (settingsOpen) settingsLeft = true
    }

    override fun onResume() {
        super.onResume()
        // The permission dialog only pauses this activity, so its resume never counts as a return
        if (settingsOpen && settingsLeft) {
            settingsOpen = false
            settingsLeft = false
            if (progress.overlayAsked && !progress.overlayReturned) {
                progress = progress.copy(overlayReturned = true)
            }
            advance()
        }
    }

    override fun onDestroy() {
        check?.cancel()
        super.onDestroy()
    }

    private fun checkAddress() {
        val url = TabletSettings.normalizeBackendUrl(address.text.toString())
        if (url == null) {
            status.setText(R.string.setup_invalid)
            return
        }
        val request = try {
            Request.Builder().url("$url/api/stage/character").build()
        } catch (e: IllegalArgumentException) {
            // OkHttp rejects an address that normalizing let through
            status.setText(R.string.setup_invalid)
            return
        }
        status.setText(R.string.setup_checking)
        checkButton.isEnabled = false
        check = http.newCall(request).also {
            it.enqueue(object : Callback {
                // OkHttp calls these on its own thread
                override fun onFailure(call: Call, e: IOException) {
                    val reason = e.message ?: e.javaClass.simpleName
                    runOnUiThread { checkFailed(getString(R.string.setup_check_failed, reason)) }
                }

                override fun onResponse(call: Call, response: Response) {
                    val code = response.code
                    val body = try {
                        response.use { if (it.isSuccessful) it.body.string() else null }
                    } catch (e: IOException) {
                        // The connection broke while the body was read
                        onFailure(call, e)
                        return
                    }
                    runOnUiThread {
                        when {
                            body == null -> checkFailed(getString(R.string.setup_http_error, code))
                            parseWake(body) == null -> checkFailed(getString(R.string.setup_not_companion))
                            else -> addressOk(url)
                        }
                    }
                }
            })
        }
    }

    private fun checkFailed(message: String) {
        if (isDestroyed) return
        checkButton.isEnabled = true
        status.text = message
    }

    private fun addressOk(url: String) {
        if (isDestroyed) return
        checkButton.isEnabled = true
        status.text = ""
        val store = tabletSettingsStore()
        store.save(store.load().copy(backendUrl = url))
        progress = progress.copy(addressChecked = true)
        advance()
    }

    /** Carries out the next setup step: asks for a permission, explains a missing one, or opens the stage. */
    private fun advance() {
        val micGranted = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        val step = nextSetupStep(progress, micGranted, Settings.canDrawOverlays(this))
        settingsButton.visibility = if (step == SetupStep.MIC_DENIED) View.VISIBLE else View.GONE
        val overlayChoice = step == SetupStep.WAIT_OVERLAY || step == SetupStep.OVERLAY_DENIED
        overlayButton.visibility = if (overlayChoice) View.VISIBLE else View.GONE
        skipOverlayButton.visibility = if (overlayChoice) View.VISIBLE else View.GONE
        when (step) {
            SetupStep.CHECK_ADDRESS -> {}
            SetupStep.ASK_MIC -> {
                progress = progress.copy(micAsked = true)
                permissionPending = true
                // Notifications are asked together with the mic; the app works without them
                requestPermissions(
                    arrayOf(Manifest.permission.RECORD_AUDIO, Manifest.permission.POST_NOTIFICATIONS),
                    PERMISSIONS_REQUEST,
                )
            }
            SetupStep.MIC_DENIED -> status.setText(R.string.setup_mic_needed)
            SetupStep.ASK_OVERLAY -> openOverlaySettings()
            // The buttons stay visible in case the settings screen never covered this one
            SetupStep.WAIT_OVERLAY -> status.setText(R.string.setup_overlay)
            SetupStep.OVERLAY_DENIED -> status.setText(R.string.setup_overlay_denied)
            SetupStep.OPEN_STAGE -> {
                // A fresh task holds only the new stage, so no earlier stage stays underneath.
                // The stage starts the listening service while it is visible.
                startActivity(
                    Intent(this, StageActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK),
                )
                finish()
            }
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != PERMISSIONS_REQUEST) return
        permissionPending = false
        advance()
    }

    /** Opens the "Display over other apps" switch; Android has no dialog for this permission. */
    private fun openOverlaySettings() {
        progress = progress.copy(overlayAsked = true, overlayReturned = false)
        status.setText(R.string.setup_overlay)
        openSettingsScreen(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
    }

    private fun openAppSettings() {
        openSettingsScreen(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
    }

    private fun openSettingsScreen(intent: Intent) {
        settingsOpen = true
        settingsLeft = false
        startActivity(intent)
    }

    private companion object {
        const val PERMISSIONS_REQUEST = 1
        const val KEY_ADDRESS = "address"
        const val KEY_ADDRESS_CHECKED = "addressChecked"
        const val KEY_MIC_ASKED = "micAsked"
        const val KEY_OVERLAY_ASKED = "overlayAsked"
        const val KEY_OVERLAY_RETURNED = "overlayReturned"
        const val KEY_OVERLAY_SKIPPED = "overlaySkipped"
        const val KEY_SETTINGS_OPEN = "settingsOpen"
        const val KEY_SETTINGS_LEFT = "settingsLeft"
        const val KEY_PERMISSION_PENDING = "permissionPending"
    }
}
