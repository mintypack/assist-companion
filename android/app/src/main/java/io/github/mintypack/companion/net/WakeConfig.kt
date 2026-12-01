package io.github.mintypack.companion.net

import io.github.mintypack.companion.audio.WakePhrase
import io.github.mintypack.companion.loop.LoopState
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.ScheduledThreadPoolExecutor
import java.util.concurrent.TimeUnit

/** Wake phrases from a `/api/stage/character` body; null when the body is not a JSON object. */
fun parseWake(json: String): List<WakePhrase>? {
    val root = try {
        JSONObject(json)
    } catch (e: JSONException) {
        return null
    }
    val wake = root.optJSONArray("wake") ?: return emptyList()
    val phrases = mutableListOf<WakePhrase>()
    for (i in 0 until wake.length()) {
        val entry = wake.optJSONObject(i) ?: continue
        val text = entry.optString("text")
        val tokens = entry.optString("tokens")
        if (text.isNotEmpty() && tokens.isNotEmpty()) phrases.add(WakePhrase(text, tokens))
    }
    return phrases
}

/**
 * Fetches the wake phrases now and then periodically, and calls [onChange] when the list differs
 * from the last one. [onChange] runs on an OkHttp thread.
 */
class WakeConfigPoller(
    private val client: OkHttpClient,
    private val onChange: (List<WakePhrase>) -> Unit,
    private val periodMs: Long = 60_000,
) {
    private val lock = Any()
    private val timer = ScheduledThreadPoolExecutor(1) { task ->
        Thread(task, "wake-config-poller").apply { isDaemon = true }
    }.apply {
        setKeepAliveTime(1, TimeUnit.SECONDS)
        allowCoreThreadTimeOut(true)
        removeOnCancelPolicy = true
    }

    // Guarded by lock
    private var characterRequest: Request? = null
    private var lastList: List<WakePhrase>? = null
    private var polling: ScheduledFuture<*>? = null
    private var generation = 0

    /**
     * Starts polling the backend; the first fetch happens immediately. Returns false, and does not
     * poll, when OkHttp cannot parse the address.
     */
    fun start(backendUrl: String): Boolean {
        synchronized(lock) {
            stopPolling()
            characterRequest = try {
                Request.Builder().url(backendUrl.trimEnd('/') + "/api/stage/character").build()
            } catch (e: IllegalArgumentException) {
                null
            }
            if (characterRequest == null) return false
            lastList = null
            polling = timer.scheduleWithFixedDelay({ fetch() }, 0, periodMs, TimeUnit.MILLISECONDS)
            return true
        }
    }

    /** Fetches now, in addition to the periodic fetches. */
    fun refreshNow() {
        timer.execute { fetch() }
    }

    fun stop() {
        synchronized(lock) { stopPolling() }
    }

    private fun stopPolling() {
        generation++
        polling?.cancel(false)
        polling = null
        characterRequest = null
    }

    private fun fetch() {
        val request: Request
        val fetchGeneration: Int
        synchronized(lock) {
            request = characterRequest ?: return
            fetchGeneration = generation
        }
        client.newCall(request).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                // The next poll or reconnect tries again
            }

            override fun onResponse(call: Call, response: Response) {
                val body = response.use { if (it.isSuccessful) it.body.string() else null }
                val phrases = body?.let { parseWake(it) } ?: return
                synchronized(lock) {
                    if (fetchGeneration != generation || phrases == lastList) return
                    lastList = phrases
                    onChange(phrases)
                }
            }
        })
    }
}

/** Holds the newest wake list until the listening loop is idle. */
class WakeListGate {
    private var held: List<WakePhrase>? = null

    @Synchronized
    fun offer(list: List<WakePhrase>) {
        held = list
    }

    /** Returns the held list once when the state is IDLE, otherwise null. */
    @Synchronized
    fun onLoopState(state: LoopState): List<WakePhrase>? {
        if (state != LoopState.IDLE) return null
        val list = held
        held = null
        return list
    }
}
