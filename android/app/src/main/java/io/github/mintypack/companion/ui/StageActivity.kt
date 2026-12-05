package io.github.mintypack.companion.ui

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.media.AudioManager
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.ImageView
import androidx.camera.view.PreviewView
import android.widget.TextView
import io.github.mintypack.companion.R
import io.github.mintypack.companion.bridge.PageBridge
import io.github.mintypack.companion.service.CompanionService
import io.github.mintypack.companion.service.LookRect
import io.github.mintypack.companion.service.LookRequest
import io.github.mintypack.companion.service.PageHost
import io.github.mintypack.companion.service.Photo
import io.github.mintypack.companion.service.ScreenLockAdmin
import io.github.mintypack.companion.service.failedLook
import io.github.mintypack.companion.settings.TabletSettings
import io.github.mintypack.companion.settings.tabletSettingsStore
import org.json.JSONObject

/**
 * Full-screen stage: a WebView showing the backend's stage page, wired to [CompanionService]
 * through the page bridge. Opens setup instead when the backend address or the microphone
 * permission is missing.
 */
class StageActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())

    // Set on the main thread, read by the WebView's bridge thread
    @Volatile
    private var binder: CompanionService.LocalBinder? = null

    // URL of the page in the WebView, set on the main thread, read by the WebView's bridge thread
    @Volatile
    private var pageUrl = ""

    private var bound = false
    private var opened = false
    // Also read by the WebView's bridge thread
    @Volatile
    private var backendUrl = ""
    private lateinit var root: FrameLayout
    private lateinit var errorView: TextView
    private var webView: WebView? = null
    private var loadFailed = false
    // Read by the service on its own thread
    @Volatile
    private var resumed = false
    // Main thread only; null when the stage opened setup instead
    private var photoTaker: PhotoTaker? = null

    private val retryLoad = Runnable { webView?.loadUrl(stageUrl(backendUrl)) }

    // Called by the service on its own thread; everything hops to the main thread
    private val host = object : PageHost {
        override fun deliver(envelope: String) {
            val script = "window.companionBridge && window.companionBridge.receive(" + JSONObject.quote(envelope) + ")"
            main.post { webView?.evaluateJavascript(script, null) }
        }

        override fun setKeepScreenOn(on: Boolean) {
            main.post {
                // Without the flag the system screen timeout turns the screen off
                if (on) {
                    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                } else {
                    window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                }
            }
        }

        override fun stageVisible(): Boolean = resumed

        override fun settingsChanged(previous: TabletSettings, current: TabletSettings) {
            main.post { onSettingsChanged(previous, current) }
        }

        override fun takePhotos(
            request: LookRequest,
            deadlineMs: Long,
            toPage: (String) -> Unit,
            done: (List<Photo>, List<Pair<String, String>>) -> Unit,
        ) {
            main.post {
                val taker = photoTaker
                if (taker == null || isDestroyed) {
                    done(emptyList(), failedLook(request.camera, "the stage was closed"))
                } else {
                    taker.take(request, deadlineMs, toPage, done)
                }
            }
        }

        override fun placePreview(id: String, rect: LookRect) {
            main.post { photoTaker?.place(id, rect) }
        }

        override fun switchCamera(id: String) {
            main.post { photoTaker?.switchCamera(id) }
        }

        override fun ownerCancel(id: String) {
            main.post { photoTaker?.ownerCancel(id) }
        }

        override fun cancelPhotos(id: String) {
            main.post { photoTaker?.cancel(id) }
        }
    }

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, service: IBinder) {
            val localBinder = service as CompanionService.LocalBinder
            binder = localBinder
            localBinder.attachPage(host)
            webView?.loadUrl(stageUrl(backendUrl))
        }

        // Only happens if the service's process dies, which is this app's own process
        override fun onServiceDisconnected(name: ComponentName) {
            binder = null
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val settings = tabletSettingsStore().load()
        val micGranted = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        if (settings.backendUrl.isEmpty() || !micGranted) {
            openSetup()
            return
        }
        opened = true
        backendUrl = settings.backendUrl

        // Show over the lock screen and turn the screen on when this activity comes to the front
        setShowWhenLocked(true)
        setTurnScreenOn(true)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        root = FrameLayout(this)
        root.setBackgroundColor(Color.BLACK)
        errorView = TextView(this).apply {
            setBackgroundColor(Color.BLACK)
            setTextColor(Color.WHITE)
            textSize = 20f
            gravity = Gravity.CENTER
            setPadding(48, 48, 48, 48)
            visibility = View.GONE
            setOnLongClickListener {
                openSetup()
                true
            }
        }
        setContentView(root)
        addWebView()
        // Above the page: the look's live preview (TextureView based, so it blends over the WebView)
        // and the frozen last frame after the photo
        val preview = PreviewView(this).apply {
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
            scaleType = PreviewView.ScaleType.FILL_CENTER
            visibility = View.GONE
        }
        val freeze = ImageView(this).apply {
            scaleType = ImageView.ScaleType.CENTER_CROP
            visibility = View.GONE
        }
        root.addView(preview, FrameLayout.LayoutParams(0, 0))
        root.addView(freeze, FrameLayout.LayoutParams(0, 0))
        photoTaker = PhotoTaker(this, { display.rotation }, preview, freeze)
        root.addView(errorView, FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT)
        hideSystemBars()

        // Lets chrome://inspect on the PC debug the page in debug builds
        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) {
            WebView.setWebContentsDebuggingEnabled(true)
        }

        // The page loads once the service is bound, so its first messages have somewhere to go
        bound = bindService(Intent(this, CompanionService::class.java), connection, BIND_AUTO_CREATE)
    }

    override fun onStart() {
        super.onStart()
        if (!opened) return
        // Started while visible: Android only lets a microphone foreground service start from the foreground
        startForegroundService(Intent(this, CompanionService::class.java))
        askCameraPermission(tabletSettingsStore().load())
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        binder?.userActive()
        // The permission may have been changed in Android settings meanwhile
        binder?.checkCamera()
    }

    override fun onPause() {
        resumed = false
        super.onPause()
    }

    override fun onStop() {
        // The camera may not be used from the background
        photoTaker?.release()
        super.onStop()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != CAMERA_REQUEST) return
        // Empty results mean the request was interrupted, so it is asked again next time
        if (grantResults.isNotEmpty()) tabletSettingsStore().markCameraAsked()
        binder?.checkCamera()
    }

    // Touches count as activity for the screen-off timer
    override fun onUserInteraction() {
        super.onUserInteraction()
        binder?.userActive()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus && opened) hideSystemBars()
    }

    // Volume keys always change media volume, which the voice and the ring play on
    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        val direction = mediaVolumeDirection(keyCode) ?: return super.onKeyDown(keyCode, event)
        getSystemService(AudioManager::class.java)
            .adjustStreamVolume(AudioManager.STREAM_MUSIC, direction, AudioManager.FLAG_SHOW_UI)
        return true
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        photoTaker?.release()
        photoTaker = null
        if (bound) {
            binder?.detachPage(host)
            unbindService(connection)
            bound = false
        }
        binder = null
        webView?.let {
            root.removeView(it)
            it.destroy()
        }
        webView = null
        super.onDestroy()
    }

    private fun openSetup() {
        startActivity(Intent(this, SetupActivity::class.java))
        finish()
    }

    @SuppressLint("SetJavaScriptEnabled") // The stage page is a JavaScript app from the owner's own backend
    private fun addWebView() {
        val view = WebView(this)
        view.setBackgroundColor(Color.BLACK)
        view.settings.javaScriptEnabled = true
        view.settings.domStorageEnabled = true
        // Replies play without a tap first
        view.settings.mediaPlaybackRequiresUserGesture = false
        // The page finds this object as window.CompanionApp. JavaScript interfaces are visible to every
        // frame, so messages count only while the WebView shows the backend's own page; the stage
        // page itself has no frames
        val bridge = PageBridge(
            isAllowed = { isBackendOrigin(pageUrl, backendUrl) },
            onMessage = { json -> binder?.fromPage(json) },
        )
        view.addJavascriptInterface(bridge, "CompanionApp")
        view.webViewClient = StageClient()
        root.addView(view, 0, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        webView = view
    }

    /** Detaches the current page from the service and loads the stage again, optionally in a new WebView. */
    private fun restartPage(newWebView: Boolean) {
        val currentBinder = binder
        currentBinder?.detachPage(host)
        if (newWebView) {
            webView?.let {
                root.removeView(it)
                it.destroy()
            }
            webView = null
            addWebView()
        }
        if (currentBinder != null) {
            currentBinder.attachPage(host)
            webView?.loadUrl(stageUrl(backendUrl))
        }
    }

    private fun onSettingsChanged(previous: TabletSettings, current: TabletSettings) {
        if (current.backendUrl != previous.backendUrl && current.backendUrl.isNotEmpty()) {
            backendUrl = current.backendUrl
            restartPage(newWebView = false)
        }
        if (current.kiosk && !previous.kiosk) requestBatteryExemption()
        if (current.camera && !previous.camera) askCameraPermission(current)
        val screenOff = current.screenOffMinutes
        if (screenOff != null && screenOff != previous.screenOffMinutes) requestScreenLockAdmin()
    }

    /**
     * Shows Android's camera permission dialog once: only while the Camera switch is on and the app
     * has never asked. After a denial the settings sheet points to Android settings instead.
     */
    private fun askCameraPermission(settings: TabletSettings) {
        if (!settings.camera) return
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) return
        if (tabletSettingsStore().cameraAsked()) return
        requestPermissions(arrayOf(Manifest.permission.CAMERA), CAMERA_REQUEST)
    }

    // Only a device admin may turn the screen off; without it the system screen timeout still applies
    private fun requestScreenLockAdmin() {
        if (ScreenLockAdmin.isActive(this)) return
        val intent = Intent(DevicePolicyManager.ACTION_ADD_DEVICE_ADMIN)
            .putExtra(DevicePolicyManager.EXTRA_DEVICE_ADMIN, ScreenLockAdmin.component(this))
            .putExtra(DevicePolicyManager.EXTRA_ADD_EXPLANATION, getString(R.string.screen_lock_explanation))
        try {
            startActivity(intent)
        } catch (e: RuntimeException) {
            Log.w(TAG, "cannot open the device admin screen: ${e.message}")
        }
    }

    // Kiosk mode keeps running for days; battery optimization could otherwise stop the service
    @SuppressLint("BatteryLife") // A kiosk app that must hear its wake word is the case this request exists for
    private fun requestBatteryExemption() {
        val power = getSystemService(PowerManager::class.java)
        if (power.isIgnoringBatteryOptimizations(packageName)) return
        val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
        try {
            startActivity(intent)
        } catch (e: RuntimeException) {
            Log.w(TAG, "cannot ask for the battery optimization exemption: ${e.message}")
        }
    }

    private fun hideSystemBars() {
        val controller = window.insetsController ?: return
        controller.hide(WindowInsets.Type.systemBars())
        // A swipe from the edge shows the bars for a moment
        controller.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
    }

    private fun showLoadError(reason: String) {
        loadFailed = true
        errorView.text = getString(R.string.stage_unreachable, backendUrl, reason)
        errorView.visibility = View.VISIBLE
        main.removeCallbacks(retryLoad)
        main.postDelayed(retryLoad, RETRY_MS)
    }

    private inner class StageClient : WebViewClient() {
        // Keeps the WebView, and the bridge it exposes, on the backend's own pages
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
            !isBackendOrigin(request.url.toString(), backendUrl)

        override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
            if (view === webView) pageUrl = url
            loadFailed = false
        }

        // Also covers in-page URL changes, which do not start a new page load
        override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
            if (view === webView) pageUrl = url
        }

        override fun onPageFinished(view: WebView, url: String) {
            if (!loadFailed) errorView.visibility = View.GONE
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) showLoadError(error.description.toString())
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            if (request.isForMainFrame) showLoadError("HTTP ${response.statusCode}")
        }

        // The page's renderer crashed or was killed; this WebView cannot be used again
        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            Log.w(TAG, "stage renderer gone, crashed: ${detail.didCrash()}")
            if (view !== webView) return true
            restartPage(newWebView = true)
            return true
        }
    }

    private companion object {
        const val TAG = "StageActivity"
        const val RETRY_MS = 5_000L
        const val CAMERA_REQUEST = 1
    }
}
