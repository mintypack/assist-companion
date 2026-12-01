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

    private var addressChecked = false
    private var micAsked = false
    private var overlayAsked = false

    // True while a system settings screen opened by this activity is in front
    private var awaitingReturn = false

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
        setContentView(layout)
    }

    override fun onResume() {
        super.onResume()
        if (awaitingReturn) {
            awaitingReturn = false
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
        status.setText(R.string.setup_checking)
        checkButton.isEnabled = false
        val request = Request.Builder().url("$url/api/stage/character").build()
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
        addressChecked = true
        advance()
    }

    /** Asks for the next missing permission, or opens the stage when nothing is left to ask. */
    private fun advance() {
        if (!addressChecked) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            if (!micAsked) {
                micAsked = true
                // Notifications are asked together with the mic; the app works without them
                requestPermissions(
                    arrayOf(Manifest.permission.RECORD_AUDIO, Manifest.permission.POST_NOTIFICATIONS),
                    PERMISSIONS_REQUEST,
                )
            } else {
                status.setText(R.string.setup_mic_needed)
                settingsButton.visibility = View.VISIBLE
            }
            return
        }
        settingsButton.visibility = View.GONE
        if (!Settings.canDrawOverlays(this) && !overlayAsked) {
            overlayAsked = true
            status.setText(R.string.setup_overlay)
            awaitingReturn = true
            // Android has no dialog for this permission; it opens a settings screen with a switch
            startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
            return
        }
        // The stage starts the listening service while it is visible
        startActivity(Intent(this, StageActivity::class.java))
        finish()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == PERMISSIONS_REQUEST) advance()
    }

    private fun openAppSettings() {
        awaitingReturn = true
        startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
    }

    private companion object {
        const val PERMISSIONS_REQUEST = 1
    }
}
