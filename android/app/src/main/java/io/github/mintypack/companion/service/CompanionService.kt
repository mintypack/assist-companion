package io.github.mintypack.companion.service

import android.Manifest
import android.app.Service
import android.app.admin.DevicePolicyManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.IntentFilter
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioManager
import android.os.Binder
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import io.github.mintypack.companion.BuildConfig
import io.github.mintypack.companion.audio.FRAME_SAMPLES
import io.github.mintypack.companion.audio.MicCapture
import io.github.mintypack.companion.audio.SherpaWakeWordEngine
import io.github.mintypack.companion.audio.SileroSpeechDetector
import io.github.mintypack.companion.audio.SpeechEvent
import io.github.mintypack.companion.audio.ChimePlayer
import io.github.mintypack.companion.audio.WakePhrase
import io.github.mintypack.companion.audio.toPcm16Le
import io.github.mintypack.companion.bridge.BridgeEnvelope
import io.github.mintypack.companion.loop.ListeningLoop
import io.github.mintypack.companion.loop.LoopEffect
import io.github.mintypack.companion.loop.LoopEvent
import io.github.mintypack.companion.loop.LoopState
import io.github.mintypack.companion.loop.MicMode
import io.github.mintypack.companion.net.BackendSocket
import io.github.mintypack.companion.net.ChimeCache
import io.github.mintypack.companion.net.ChimeRef
import io.github.mintypack.companion.net.WakeConfigPoller
import io.github.mintypack.companion.net.WakeListGate
import io.github.mintypack.companion.settings.TabletSettings
import io.github.mintypack.companion.settings.TabletSettingsStore
import io.github.mintypack.companion.settings.tabletSettingsStore
import io.github.mintypack.companion.ui.StageActivity
import okhttp3.OkHttpClient
import org.json.JSONException
import java.io.File
import java.util.concurrent.TimeUnit

/** What the stage activity gives the service. The service calls these on its own thread. */
interface PageHost {
    /** Delivers one native envelope to the stage page. */
    fun deliver(envelope: String)

    fun setKeepScreenOn(on: Boolean)

    /** Whether the stage is in front of other apps. */
    fun stageVisible(): Boolean

    fun settingsChanged(previous: TabletSettings, current: TabletSettings)

    /**
     * Runs the look: live preview, countdown and one photo. [toPage] gets the look's envelopes for
     * the page and [done] runs once, both on any thread, unless [cancelPhotos] or another
     * takePhotos comes first. [deadlineMs] is the backend's deadline on the elapsed realtime clock.
     */
    fun takePhotos(
        request: LookRequest,
        deadlineMs: Long,
        toPage: (String) -> Unit,
        done: (List<Photo>, List<Pair<String, String>>) -> Unit,
    )

    /** Moves the preview of the look with [id] to where the page drew its box. */
    fun placePreview(id: String, rect: LookRect)

    /** The owner pressed Switch for the look with [id]. */
    fun switchCamera(id: String)

    /** The owner pressed Cancel for the look with [id]; `done` reports it. */
    fun ownerCancel(id: String)

    /** Stops the look with [id] and frees the camera; nothing is reported for it. */
    fun cancelPhotos(id: String)
}

/**
 * Foreground service (type microphone) that owns the mic, the wake word spotter, the VAD,
 * the listening loop and the one WebSocket to the backend. It runs whether or not the stage is visible.
 *
 * Threads: every piece of state lives on one "companion-service" HandlerThread (the worker).
 * The capture thread, OkHttp threads and WebView's bridge thread only post to it. Wake word
 * spotting and VAD also run on the worker, so frame routing, the ring buffer and the loop
 * see one ordered sequence of frames and events. The 100 ms tick runs there too.
 */
class CompanionService : Service() {

    /** Local binder for the stage activity. Every call hops onto the worker thread. */
    inner class LocalBinder : Binder() {
        fun attachPage(host: PageHost) {
            worker.post { onAttach(host) }
        }

        /** Detaches [host] if it is still the attached one; a running reply is cancelled. */
        fun detachPage(host: PageHost) {
            worker.post { onDetach(host) }
        }

        fun fromPage(json: String) {
            worker.post { onPageMessage(json) }
        }

        /** The owner touched the stage; the idle screen timer starts again. */
        fun userActive() {
            worker.post { lastActiveMs = now() }
        }

        /** The camera permission may have changed: the stage asked for it or came back from Android settings. */
        fun checkCamera() {
            worker.post { updateCamera() }
        }
    }

    private val binder = LocalBinder()
    private val workerThread = HandlerThread("companion-service")
    private lateinit var worker: Handler

    // Read on the main thread when the foreground notification is posted again
    @Volatile
    private var notificationText = notificationText(null, phrasesRejected = false, micDown = false)

    // Everything below is used on the worker thread only
    private lateinit var store: TabletSettingsStore
    private lateinit var settings: TabletSettings
    private lateinit var loop: ListeningLoop
    // Pings find a connection that died silently, for example after the Wi-Fi dropped, so it reconnects
    private val http = OkHttpClient.Builder().pingInterval(30, TimeUnit.SECONDS).build()
    private lateinit var socket: BackendSocket
    private lateinit var poller: WakeConfigPoller
    private val gate = WakeListGate()
    private val mic = MicCapture()

    // The native engines load when work starts, since loading takes a moment
    private var wake: SherpaWakeWordEngine? = null
    private var speech: SileroSpeechDetector? = null
    private var router: FrameRouter? = null
    // Built on the worker thread on first use, so SoundPool reports loads there
    private var chimePlayer: ChimePlayer? = null
    private lateinit var chimeCache: ChimeCache

    // Debug builds only: level log and the DUMP_AUDIO broadcast
    private var diagnostics: MicDiagnostics? = null
    private val dumpReceiver = object : BroadcastReceiver() {
        // Runs on the worker thread, the handler it was registered with
        override fun onReceive(context: Context, intent: Intent) {
            diagnostics?.dump()
        }
    }

    private var started = false
    private var destroyed = false

    private val pendingEvents = ArrayDeque<LoopEvent>()
    private var dispatching = false

    private var micDown = false
    private var micRetries = 0
    // The audio mode before the call mode was taken for a reply; null while not holding it
    private var savedAudioMode: Int? = null

    private var activePhrases: List<WakePhrase>? = null
    private var phrasesRejected = false

    private var deviceName = DEFAULT_DEVICE
    private var socketStatus: String? = null
    private var lastPlaybackEventMs = 0L
    private var lastActiveMs = 0L

    private var host: PageHost? = null
    private var pageReady = false
    private var screenOnSent = true
    // A reminder card or an alarm is on screen; the idle timer does not run
    private var remindersHold = false

    // Turning the screen on (power button, a wake) starts the idle timer again
    private val screenOnReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            worker.post { lastActiveMs = now() }
        }
    }
    // Read by the socket on OkHttp threads when it builds a hello
    @Volatile
    private var cameraUsable = false
    private var cameraPermission = "unasked"
    // The running look, and the check that waits for the stage to come to the front
    private var lookId: String? = null
    private var lookWait: Runnable? = null

    private val pageQueue = ArrayDeque<String>()
    // The latest reminders envelope, delivered when the page becomes ready
    private var remindersEnvelope: String? = null

    private var micLevelShown = false
    private var levelSum = 0.0
    private var levelSamples = 0

    private val tick = object : Runnable {
        override fun run() {
            onTick()
            worker.postDelayed(this, TICK_MS)
        }
    }

    private val postMicLevel = object : Runnable {
        override fun run() {
            if (levelSamples > 0) {
                deliverLive(BridgeEnvelope.mic(micLevel(levelSum, levelSamples)))
                levelSum = 0.0
                levelSamples = 0
            }
            worker.postDelayed(this, MIC_LEVEL_MS)
        }
    }

    private val restartMic = Runnable { if (!destroyed) startMic() }

    private val socketListener = object : BackendSocket.Listener {
        override fun onStatus(status: String) {
            worker.post { onSocketStatus(status) }
        }

        override fun onText(json: String) {
            worker.post { onServerText(json) }
        }

        override fun onBinary(bytes: ByteArray) {
            worker.post { onServerAudio(bytes) }
        }
    }

    override fun onCreate() {
        super.onCreate()
        Notifications.createChannels(this)
        workerThread.start()
        worker = Handler(workerThread.looper)
        store = tabletSettingsStore()
        settings = store.load()
        loop = ListeningLoop(
            followUpMs = settings.followUpSeconds * 1_000L,
            listenWhileTalking = settings.listenWhileTalking,
            nowMs = now(),
            maxUtteranceMs = settings.maxSpeechSeconds * 1_000L,
        )
        socket = BackendSocket(http, socketListener)
        socket.cameraAvailable = { cameraUsable }
        chimeCache = ChimeCache(File(cacheDir, "chime"), http)
        poller = WakeConfigPoller(
            http,
            onChange = { list -> worker.post { onWakeList(list) } },
            onChime = { ref -> onChime(ref) },
        )
        registerReceiver(
            screenOnReceiver,
            IntentFilter(Intent.ACTION_SCREEN_ON),
            null,
            worker,
            Context.RECEIVER_NOT_EXPORTED,
        )
        if (BuildConfig.DEBUG) {
            diagnostics = MicDiagnostics(cacheDir)
            // Exported so "adb shell am broadcast" can reach it; only a sender holding DUMP (the adb
            // shell) may. Release builds never register it
            registerReceiver(
                dumpReceiver,
                IntentFilter(DUMP_AUDIO_ACTION),
                android.Manifest.permission.DUMP,
                worker,
                Context.RECEIVER_EXPORTED,
            )
        }
    }

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            // The microphone type needs RECORD_AUDIO and the app in the foreground (the stage activity visible)
            startForeground(
                Notifications.LISTENING_ID,
                Notifications.listening(this, notificationText),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE,
            )
        } catch (e: RuntimeException) {
            // For example a restart by the system while the app is in the background
            Log.w(TAG, "cannot enter the foreground: ${e.message}")
            reopenStage()
            stopSelf()
            return START_NOT_STICKY
        }
        worker.post {
            if (!started) startWork() else applySettings(store.load())
        }
        return START_STICKY
    }

    override fun onDestroy() {
        unregisterReceiver(screenOnReceiver)
        if (diagnostics != null) unregisterReceiver(dumpReceiver)
        worker.post { shutdown() }
        workerThread.quitSafely()
        super.onDestroy()
    }

    /** Opens the stage, which starts this service again while visible; possible with the overlay permission. */
    private fun reopenStage() {
        if (!Settings.canDrawOverlays(this)) return
        try {
            startActivity(Intent(this, StageActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (e: RuntimeException) {
            Log.w(TAG, "cannot open the stage: ${e.message}")
        }
    }

    private fun startWork() {
        started = true
        // Setup or the page may have changed the settings since onCreate; the loop is idle, so this applies at once
        settings = store.load()
        configureLoop()
        val wakeEngine = SherpaWakeWordEngine(assets)
        val speechDetector = SileroSpeechDetector(assets, settings.endSilenceMs)
        wake = wakeEngine
        speech = speechDetector
        router = FrameRouter(wakeEngine, speechDetector)
        startMic()
        updateCamera()
        connectBackend()
        lastActiveMs = now()
        worker.post(tick)
    }

    private fun shutdown() {
        destroyed = true
        worker.removeCallbacksAndMessages(null)
        if (!started) return
        mic.stop()
        socket.close()
        poller.stop()
        wake?.release()
        speech?.release()
        chimePlayer?.release()
        setCommunicationMode(false)
    }

    // Backend connection

    private fun connectBackend() {
        if (settings.backendUrl.isEmpty()) {
            // Setup has not run yet; never connect to an empty address
            socket.close()
            poller.stop()
            return
        }
        val socketOk = socket.connect(settings.backendUrl, settings.token, deviceName)
        val pollerOk = poller.start(settings.backendUrl)
        // A stored address OkHttp cannot parse leaves the app offline until setup or the page saves a new one
        if (!socketOk || !pollerOk) Log.w(TAG, "backend address is not usable: ${settings.backendUrl}")
    }

    private fun onSocketStatus(status: String) {
        socketStatus = status
        deliverLive(BridgeEnvelope.status(status))
        if (status == "open") poller.refreshNow()
        statusLoopEvent(status)?.let { dispatch(it) }
    }

    private fun onServerText(json: String) {
        serverLoopEvent(json)?.let { dispatch(it) }
        // A character switch brings the new character's wake phrases without waiting for the next poll
        if (isCharacterMessage(json)) poller.refreshNow()
        val envelope = try {
            BridgeEnvelope.server(json)
        } catch (e: JSONException) {
            Log.w(TAG, "server sent a message that is not a JSON object")
            return
        }
        if (isRemindersMessage(json)) {
            remindersEnvelope = envelope
            remindersHold = remindersHoldScreen(json)
        }
        toPage(envelope)
        parseLook(json)?.let { onLook(it) }
        parseLookCancel(json)?.let { onLookCancel(it) }
    }

    private fun onServerAudio(bytes: ByteArray) {
        toPage(BridgeEnvelope.audio(bytes))
    }

    // Stage page

    private fun onAttach(newHost: PageHost) {
        host = newHost
        pageReady = false
        lastActiveMs = now()
        screenOnSent = true
        newHost.setKeepScreenOn(true)
        updateCamera()
    }

    private fun onDetach(oldHost: PageHost) {
        if (host !== oldHost) return
        host = null
        pageReady = false
        pageQueue.clear()
        dispatch(LoopEvent.PageDetached)
    }

    private fun onPageMessage(json: String) {
        when (val action = pageAction(json, settings) ?: return) {
            is PageAction.Loop -> {
                val event = action.event
                if (event == LoopEvent.WakeWord) Log.i(WAKE_TAG, "wake by double tap while ${loop.state}")
                if (event == LoopEvent.PlaybackStarted || event == LoopEvent.PlaybackDrained) {
                    lastPlaybackEventMs = now()
                }
                dispatch(event)
            }
            is PageAction.Forward -> if (!socket.send(action.messageJson)) Log.w(TAG, "page message dropped: not connected")
            is PageAction.Device -> {
                deviceName = action.name
                socket.setDevice(action.name)
            }
            is PageAction.Save -> {
                store.save(action.settings)
                applySettings(action.settings)
                // Sends back what was kept, for example the old address when the new one was invalid
                toPage(BridgeEnvelope.settings(settings, cameraPermission))
            }
            PageAction.Ready -> onPageReady()
            is PageAction.LookRect -> if (action.id == lookId) host?.placePreview(action.id, action.rect)
            is PageAction.LookSwitch -> if (action.id == lookId) host?.switchCamera(action.id)
            is PageAction.LookCancel -> if (action.id == lookId) host?.ownerCancel(action.id)
        }
    }

    private fun onPageReady() {
        val current = host ?: return
        pageReady = true
        current.deliver(BridgeEnvelope.settings(settings, cameraPermission))
        socketStatus?.let { current.deliver(BridgeEnvelope.status(it)) }
        while (pageQueue.isNotEmpty()) current.deliver(pageQueue.removeFirst())
        // Last, so an older list in the queue never replaces the latest one
        remindersEnvelope?.let { current.deliver(it) }
    }

    /**
     * Delivers an envelope to the page. While the page is not ready (the stage is still opening)
     * envelopes of a running turn are kept until it is; outside a turn they are dropped.
     */
    private fun toPage(envelope: String) {
        val current = host
        if (current != null && pageReady) {
            current.deliver(envelope)
            return
        }
        if (loop.state == LoopState.IDLE) return
        pageQueue.addLast(envelope)
        while (pageQueue.size > PAGE_QUEUE_MAX) pageQueue.removeFirst()
    }

    /** Delivers an envelope that is only useful right now (status, mic level); dropped when the page is not ready. */
    private fun deliverLive(envelope: String) {
        val current = host
        if (current != null && pageReady) current.deliver(envelope)
    }

    // Settings

    private fun applySettings(new: TabletSettings) {
        val previous = settings
        if (new == previous) return
        settings = new
        if (!started) return
        if (new.backendUrl != previous.backendUrl || new.token != previous.token) {
            // A turn on the old connection cannot finish
            dispatch(LoopEvent.Disconnected)
            connectBackend()
        }
        if (new.followUpSeconds != previous.followUpSeconds ||
            new.listenWhileTalking != previous.listenWhileTalking ||
            new.maxSpeechSeconds != previous.maxSpeechSeconds
        ) {
            configureLoop()
        }
        if (new.endSilenceMs != previous.endSilenceMs) speech?.setSilenceMs(new.endSilenceMs)
        if (new.sensitivity != previous.sensitivity) {
            activePhrases?.let { applyPhrases(it) }
        }
        if (new.camera != previous.camera) updateCamera()
        host?.settingsChanged(previous, new)
    }

    private fun configureLoop() {
        loop.configure(settings.followUpSeconds * 1_000L, settings.listenWhileTalking, settings.maxSpeechSeconds * 1_000L)
    }

    /**
     * Records through the echo canceller (the voice-communication input) while call audio is held
     * (see holdsCallAudio). The recorder restarts when this changes.
     */
    private fun applyEchoCancel(on: Boolean) {
        try {
            mic.setEchoCancel(on)
        } catch (e: RuntimeException) {
            // The recorder restart failed and capture is stopped
            onMicError(e)
        }
    }

    // Camera

    /**
     * Reads the camera permission again. A new hello tells the backend when the camera became usable
     * or unusable (the Camera switch or the permission changed); the page hears of a permission change.
     */
    private fun updateCamera() {
        val granted = checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        val permission = cameraPermissionState(granted, store.cameraAsked())
        val usable = cameraAllowed(settings, granted)
        if (usable != cameraUsable) {
            cameraUsable = usable
            socket.sendHello()
        }
        if (permission != cameraPermission) {
            cameraPermission = permission
            deliverLive(BridgeEnvelope.settings(settings, permission))
        }
    }

    private fun onLook(request: LookRequest) {
        // A newer look replaces a running one
        lookId?.let { stopLook(it) }
        lookId = request.id
        updateCamera()
        if (!cameraUsable) {
            val reason = if (settings.camera) "camera permission is off" else "camera is off"
            finishLook(request.id, emptyList(), failedLook(request.camera, reason))
            return
        }
        // The countdown on the page must be seen, so the stage comes up and the screen turns on
        bringStageToFront()
        val deadlineMs = now() + request.timeoutS * 1_000L
        waitForStage(request.copy(countdownS = clampCountdown(request.countdownS)), deadlineMs, now())
    }

    /**
     * Starts the photos once the stage is in front and its page is ready to show the countdown;
     * gives up after STAGE_WAIT_MS, so the camera never runs without the countdown on screen.
     */
    private fun waitForStage(request: LookRequest, deadlineMs: Long, startedMs: Long) {
        lookWait = null
        if (lookId != request.id) return
        val current = host
        if (current != null && pageReady && current.stageVisible()) {
            current.takePhotos(
                request,
                deadlineMs,
                toPage = { envelope -> worker.post { toPage(envelope) } },
                done = { photos, errors -> worker.post { finishLook(request.id, photos, errors) } },
            )
            return
        }
        if (now() - startedMs >= STAGE_WAIT_MS) {
            finishLook(request.id, emptyList(), failedLook(request.camera, "the stage did not come to the front"))
            return
        }
        val retry = Runnable { waitForStage(request, deadlineMs, startedMs) }
        lookWait = retry
        worker.postDelayed(retry, STAGE_POLL_MS)
    }

    private fun onLookCancel(id: String) {
        if (lookId != id) return
        stopLook(id)
        lookId = null
    }

    private fun stopLook(id: String) {
        lookWait?.let { worker.removeCallbacks(it) }
        lookWait = null
        host?.cancelPhotos(id)
    }

    /** Sends the result to the backend, unless the look was cancelled or replaced. */
    private fun finishLook(id: String, photos: List<Photo>, errors: List<Pair<String, String>>) {
        if (lookId != id) return
        lookId = null
        if (!socket.send(lookResultJson(id, photos, errors))) Log.w(TAG, "look result dropped: not connected")
    }

    // Wake phrases

    private fun onWakeList(list: List<WakePhrase>) {
        gate.offer(list)
        gate.onLoopState(loop.state)?.let { applyPhrases(it) }
    }

    /**
     * Holds the call audio mode from a reply with listen while talking on until the loop is idle,
     * so the echo canceller has its reference; restores the earlier mode afterwards.
     */
    private fun setCommunicationMode(on: Boolean) {
        val audio = getSystemService(AudioManager::class.java)
        val saved = savedAudioMode
        if (on && saved == null) {
            savedAudioMode = audio.mode
            audio.mode = AudioManager.MODE_IN_COMMUNICATION
        } else if (!on && saved != null) {
            audio.mode = saved
            savedAudioMode = null
        }
    }

    private fun applyPhrases(list: List<WakePhrase>) {
        val engine = wake ?: return
        try {
            engine.setPhrases(list, settings.sensitivity)
            activePhrases = list
            phrasesRejected = false
            Log.i(WAKE_TAG, "wake phrases: ${list.joinToString { it.text }}")
        } catch (e: IllegalArgumentException) {
            // The backend sent tokens the model lacks; the previous phrases stay active
            phrasesRejected = true
            Log.w(WAKE_TAG, "wake phrases rejected: ${e.message}")
        } catch (e: IllegalStateException) {
            // The engine was released during shutdown
            return
        }
        updateNotification()
    }

    // Microphone

    private fun startMic() {
        try {
            mic.start(onFrame = ::postFrame, onError = ::postMicError)
        } catch (e: RuntimeException) {
            onMicError(e)
        }
    }

    // Runs on the capture thread, which does not catch exceptions, so nothing may escape.
    // The worker's queue is unbounded: a frame is 640 bytes, so even a stalled worker grows it
    // by only about 2 MB a minute, and dropping frames would cut words out of an utterance.
    private fun postFrame(frame: ShortArray) {
        try {
            worker.post { onFrame(frame) }
        } catch (e: RuntimeException) {
            Log.e(TAG, "cannot hand a mic frame to the service thread", e)
        }
    }

    // Runs on the capture thread
    private fun postMicError(error: Throwable) {
        try {
            worker.post { onMicError(error) }
        } catch (e: RuntimeException) {
            Log.e(TAG, "cannot report a mic error", e)
        }
    }

    private fun onMicError(error: Throwable) {
        if (destroyed) return
        val delay = MIC_RETRY_MS[minOf(micRetries, MIC_RETRY_MS.size - 1)]
        micRetries++
        Log.w(TAG, "microphone failed, retrying in $delay ms: ${error.message}")
        micDown = true
        updateNotification()
        worker.removeCallbacks(restartMic)
        worker.postDelayed(restartMic, delay)
    }

    private fun onFrame(frame: ShortArray) {
        if (destroyed) return
        if (micDown) {
            micDown = false
            micRetries = 0
            updateNotification()
        }
        val activeRouter = router ?: return
        val mode = activeRouter.mode
        diagnostics?.onFrame(frame, mode, fedToWake = mode == MicMode.WAKE_ONLY || mode == MicMode.WAKE_DURING_PLAYBACK)
        val result = activeRouter.accept(frame)
        result.stream?.let { socket.sendBinary(it.toPcm16Le()) }
        if (micLevelShown) {
            levelSum += sumOfSquares(frame)
            levelSamples += frame.size
        }
        if (result.wakeHeard) onWakeDetected()
        when (result.speech) {
            SpeechEvent.STARTED -> dispatch(LoopEvent.SpeechStarted)
            SpeechEvent.ENDED -> dispatch(LoopEvent.SpeechEnded)
            null -> {}
        }
    }

    private fun onWakeDetected() {
        Log.i(WAKE_TAG, "wake phrase heard while ${loop.state}")
        // Without the overlay permission the stage cannot come to the front, so no turn starts
        val event = if (Settings.canDrawOverlays(this)) LoopEvent.WakeWord else LoopEvent.StageUnavailable
        dispatch(event)
    }

    // Listening loop

    /** Feeds an event to the loop and carries out its effects; events raised by effects queue up behind it. */
    private fun dispatch(event: LoopEvent) {
        pendingEvents.addLast(event)
        if (dispatching) return
        dispatching = true
        try {
            while (pendingEvents.isNotEmpty()) {
                val next = pendingEvents.removeFirst()
                val before = loop.state
                loop.handle(next).forEach { perform(it) }
                if (loop.state != before) onLoopStateChanged(loop.state)
            }
        } finally {
            dispatching = false
        }
    }

    private fun perform(effect: LoopEffect) {
        when (effect) {
            LoopEffect.BringStageToFront -> {
                // The loop brings the stage up exactly when a wake phrase starts an utterance
                // (also a barge-in), never for the follow-up window or an ignored wake
                if (settings.wakeChime) playChime()
                bringStageToFront()
            }
            LoopEffect.ShowStage -> bringStageToFront()
            LoopEffect.SendAudioStart -> sendAudioStart()
            LoopEffect.StartStreaming -> router?.startStreaming()
            LoopEffect.StopStreaming -> router?.stopStreaming()
            LoopEffect.SendAudioEnd -> socket.send(AUDIO_END)
            LoopEffect.SendCancel -> socket.send(CANCEL)
            is LoopEffect.SetMicMode -> router?.setMode(effect.mode)
            is LoopEffect.ShowMicLevel -> showMicLevel(effect.on)
            LoopEffect.NotifyStageUnavailable -> Notifications.postStageUnavailable(this)
        }
    }

    private fun onLoopStateChanged(state: LoopState) {
        val nowMs = now()
        lastActiveMs = nowMs
        gate.onLoopState(state)?.let { applyPhrases(it) }
        val holdCallAudio = holdsCallAudio(state, router?.mode, savedAudioMode != null)
        setCommunicationMode(holdCallAudio)
        applyEchoCancel(holdCallAudio)
        if (state == LoopState.SPEAKING) lastPlaybackEventMs = nowMs
        // A turn that ended before the stage was ready has nothing left to show
        if (state == LoopState.IDLE && !pageReady) pageQueue.clear()
    }

    private fun onTick() {
        val nowMs = now()
        dispatch(LoopEvent.Tick(nowMs))
        if (loop.state == LoopState.SPEAKING && speakingStalled(lastPlaybackEventMs, nowMs)) {
            Log.w(TAG, "no playback event from the page while speaking; dropping the turn")
            dispatch(LoopEvent.PageDetached)
        }
        if (loop.state != LoopState.IDLE || remindersHold) lastActiveMs = nowMs
        val current = host ?: return
        val on = keepScreenOn(settings.screenOffMinutes, lastActiveMs, nowMs)
        if (on != screenOnSent) {
            screenOnSent = on
            current.setKeepScreenOn(on)
            if (!on) lockIdleScreen(current)
        }
    }

    private fun sendAudioStart() {
        if (!socket.send(AUDIO_START)) {
            Log.w(TAG, "wake phrase heard but the backend is not connected")
            router?.clearBuffer()
            dispatch(LoopEvent.Disconnected)
            return
        }
        val buffered = router?.audioStart() ?: return
        var offset = 0
        while (offset < buffered.size) {
            val end = minOf(offset + FRAME_SAMPLES, buffered.size)
            socket.sendBinary(buffered.copyOfRange(offset, end).toPcm16Le())
            offset = end
        }
    }

    private fun showMicLevel(on: Boolean) {
        if (on == micLevelShown) return
        micLevelShown = on
        levelSum = 0.0
        levelSamples = 0
        if (on) {
            worker.postDelayed(postMicLevel, MIC_LEVEL_MS)
        } else {
            worker.removeCallbacks(postMicLevel)
            deliverLive(BridgeEnvelope.mic(null))
        }
    }

    private fun playChime() {
        chimePlayer().play()
    }

    private fun chimePlayer(): ChimePlayer = chimePlayer ?: ChimePlayer().also { chimePlayer = it }

    /** Downloads the backend's custom chime if needed (on the poller's thread), then uses it on the worker. */
    private fun onChime(ref: ChimeRef?) {
        val file = if (ref != null) chimeCache.fetch(ref) else null
        if (ref == null) chimeCache.clear()
        worker.post {
            if (!destroyed) chimePlayer().use(file)
        }
    }

    private fun bringStageToFront() {
        val intent = Intent(this, StageActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT)
        try {
            // Allowed from the background because the app holds "Display over other apps"
            startActivity(intent)
        } catch (e: RuntimeException) {
            Log.w(TAG, "cannot bring the stage to the front: ${e.message}")
        }
        wakeScreen()
    }

    /** Turns the screen on for a few seconds, until the stage activity keeps it on itself. */
    private fun wakeScreen() {
        val power = getSystemService(PowerManager::class.java)
        // SCREEN_BRIGHT_WAKE_LOCK is deprecated for apps that can use FLAG_KEEP_SCREEN_ON, but a
        // service has no window; ACQUIRE_CAUSES_WAKEUP turns the screen on when the lock is taken
        @Suppress("DEPRECATION")
        val lock = power.newWakeLock(
            PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
            "companion:wake",
        )
        lock.acquire(WAKE_SCREEN_MS)
    }

    /**
     * Clearing the keep-screen-on flag only hands the screen to the system timeout, which then starts
     * over; with the device admin granted the screen is switched off at once instead.
     */
    private fun lockIdleScreen(current: PageHost) {
        val interactive = getSystemService(PowerManager::class.java).isInteractive
        if (!lockScreenNow(ScreenLockAdmin.isActive(this), interactive, current.stageVisible())) return
        try {
            getSystemService(DevicePolicyManager::class.java).lockNow()
        } catch (e: SecurityException) {
            Log.w(TAG, "cannot lock the idle screen: ${e.message}")
        }
    }

    private fun updateNotification() {
        val text = notificationText(activePhrases?.size, phrasesRejected, micDown)
        if (text == notificationText) return
        notificationText = text
        Notifications.updateListening(this, text)
    }

    private fun now(): Long = SystemClock.elapsedRealtime()

    private companion object {
        const val TAG = "CompanionService"
        const val WAKE_TAG = "CompanionWake"
        const val DEFAULT_DEVICE = "Stage"
        const val TICK_MS = 100L
        const val MIC_LEVEL_MS = 33L
        const val WAKE_SCREEN_MS = 5_000L
        const val STAGE_WAIT_MS = 2_000L
        const val STAGE_POLL_MS = 100L
        const val PAGE_QUEUE_MAX = 1_000
        val MIC_RETRY_MS = listOf(1_000L, 2_000L, 5_000L, 10_000L, 30_000L)
        const val AUDIO_START = """{"type":"audio_start","sample_rate":16000}"""
        const val AUDIO_END = """{"type":"audio_end"}"""
        const val CANCEL = """{"type":"cancel"}"""
    }
}
