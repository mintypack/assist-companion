package io.github.mintypack.companion.net

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.ScheduledThreadPoolExecutor
import java.util.concurrent.TimeUnit

private const val UNAUTHORIZED_CLOSE_CODE = 4401

/**
 * The WebSocket to the backend. Connects, identifies the device with a hello, and reconnects
 * after drops until [close] is called or the server rejects the token.
 *
 * [connect], [send], [sendBinary], [setDevice], [sendHello] and [close] are safe to call from any thread.
 */
class BackendSocket(
    private val client: OkHttpClient,
    private val listener: Listener,
    private val reconnectDelaysMs: List<Long> = listOf(1_000, 2_000, 5_000, 10_000),
) {
    /** Every method is called on an OkHttp thread, never the caller's; implementations must hop to their own thread. */
    interface Listener {
        fun onStatus(status: String) // "open", "closed", "unauthorized"
        fun onText(json: String)
        fun onBinary(bytes: ByteArray)
    }

    private val lock = Any()
    private val retryTimer = ScheduledThreadPoolExecutor(1) { task ->
        Thread(task, "backend-socket-retry").apply { isDaemon = true }
    }.apply {
        setKeepAliveTime(1, TimeUnit.SECONDS)
        allowCoreThreadTimeOut(true)
        removeOnCancelPolicy = true
    }

    /** Whether the hello reports the camera as usable; the service keeps this current. */
    @Volatile
    var cameraAvailable: () -> Boolean = { false }

    // Guarded by lock
    private var request: Request? = null
    private var token = ""
    private var device = ""
    private var socket: WebSocket? = null
    private var isOpen = false
    private var failedAttempts = 0
    private var pendingRetry: ScheduledFuture<*>? = null
    private var generation = 0

    /**
     * Connects to [backendUrl], closing any earlier socket. Returns false, and stays closed, when
     * OkHttp cannot parse the address.
     */
    fun connect(backendUrl: String, token: String, device: String): Boolean {
        synchronized(lock) {
            stopCurrent()
            this.token = token
            this.device = device
            failedAttempts = 0
            request = try {
                Request.Builder().url(toWebSocketUrl(backendUrl)).build()
            } catch (e: IllegalArgumentException) {
                null
            }
            if (request == null) return false
            openSocket()
            return true
        }
    }

    /** Sends a text frame; false when the socket is not open. */
    fun send(json: String): Boolean = synchronized(lock) {
        val current = socket
        isOpen && current != null && current.send(json)
    }

    /** Sends a binary frame; false when the socket is not open. */
    fun sendBinary(pcm: ByteArray): Boolean = synchronized(lock) {
        val current = socket
        isOpen && current != null && current.send(pcm.toByteString())
    }

    /** Remembers the device name and, when the socket is open, sends a new hello. */
    fun setDevice(device: String) {
        synchronized(lock) {
            this.device = device
            sendHello()
        }
    }

    /** Sends a new hello when the socket is open, for example after [cameraAvailable] changed. */
    fun sendHello() {
        synchronized(lock) {
            val current = socket
            if (isOpen && current != null) current.send(helloJson())
        }
    }

    /** Closes the socket and cancels any pending reconnect. */
    fun close() {
        synchronized(lock) { stopCurrent() }
    }

    private fun stopCurrent() {
        generation++
        pendingRetry?.cancel(false)
        pendingRetry = null
        val current = socket
        socket = null
        isOpen = false
        current?.close(1000, null)
    }

    private fun openSocket() {
        val current = request ?: return
        socket = client.newWebSocket(current, SocketListener())
    }

    private fun helloJson(): String {
        val hello = JSONObject()
            .put("type", "hello")
            .put("stage", true)
            .put("app", true)
            .put("device", device)
            .put("camera", cameraAvailable())
        if (token.isNotEmpty()) hello.put("token", token)
        return hello.toString()
    }

    private fun scheduleRetry() {
        // Caller holds lock
        val delay = reconnectDelaysMs[minOf(failedAttempts, reconnectDelaysMs.size - 1)]
        failedAttempts++
        val scheduledGeneration = generation
        pendingRetry = retryTimer.schedule({
            synchronized(lock) {
                // Skip when close() or connect() happened since this retry was scheduled
                if (scheduledGeneration == generation) openSocket()
            }
        }, delay, TimeUnit.MILLISECONDS)
    }

    /** One instance per OkHttp socket; events from a socket that is no longer current are ignored. */
    private inner class SocketListener : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            synchronized(lock) {
                if (socket !== webSocket) return
                isOpen = true
                failedAttempts = 0
                webSocket.send(helloJson())
            }
            listener.onStatus("open")
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (isCurrent(webSocket)) listener.onText(text)
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            if (isCurrent(webSocket)) listener.onBinary(bytes.toByteArray())
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(1000, null)
            ended(webSocket, code)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            ended(webSocket, code)
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            ended(webSocket, null)
        }

        private fun isCurrent(webSocket: WebSocket) = synchronized(lock) { socket === webSocket }

        private fun ended(webSocket: WebSocket, code: Int?) {
            val unauthorized = code == UNAUTHORIZED_CLOSE_CODE
            synchronized(lock) {
                if (socket !== webSocket) return
                socket = null
                isOpen = false
                if (!unauthorized) scheduleRetry()
            }
            listener.onStatus(if (unauthorized) "unauthorized" else "closed")
        }
    }
}

/** ws:// or wss:// URL of the backend socket for an http(s) backend URL. */
private fun toWebSocketUrl(backendUrl: String): String {
    val base = backendUrl.trimEnd('/')
    val withScheme = when {
        base.startsWith("https://") -> "wss://" + base.removePrefix("https://")
        base.startsWith("http://") -> "ws://" + base.removePrefix("http://")
        else -> base
    }
    return "$withScheme/ws"
}
