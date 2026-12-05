package io.github.mintypack.companion.service

import io.github.mintypack.companion.bridge.BridgeEnvelope
import io.github.mintypack.companion.bridge.PageMessage
import io.github.mintypack.companion.loop.LoopEvent
import io.github.mintypack.companion.loop.LoopState
import io.github.mintypack.companion.loop.MicMode
import io.github.mintypack.companion.settings.TabletSettings
import org.json.JSONException
import org.json.JSONObject
import kotlin.math.min
import kotlin.math.sqrt

// Decisions of CompanionService that need no Android types, kept here so JVM unit tests cover them

/** The listening loop event a server JSON message means, or null when it means none. */
fun serverLoopEvent(json: String): LoopEvent? {
    val obj = try {
        JSONObject(json)
    } catch (e: JSONException) {
        return null
    }
    return when (obj.opt("type")) {
        "state" -> (obj.opt("state") as? String)?.let { LoopEvent.ServerState(it) }
        "stand_down" -> LoopEvent.StandDown
        "stop" -> LoopEvent.ServerStop
        "alarm" -> LoopEvent.Alarm
        // A reminder card shown without speech (quiet mode) needs the stage up and the screen on too
        "show_stage" -> LoopEvent.Alarm
        // Raised for every segment, also one without audio, so a caption-only reply is spoken like any other
        "segment" -> LoopEvent.ReplyArrived
        else -> null
    }
}

/** Whether a server JSON message is the reminders list. */
/** Whether a `reminders` list has an item ringing or being delivered: its card must stay on screen. */
fun remindersHoldScreen(json: String): Boolean {
    val items = try {
        val message = JSONObject(json)
        if (message.opt("type") != "reminders") return false
        message.optJSONArray("items") ?: return false
    } catch (e: JSONException) {
        return false
    }
    for (index in 0 until items.length()) {
        val item = items.optJSONObject(index) ?: continue
        if (item.optString("status") == "ringing" || item.optBoolean("delivering")) return true
    }
    return false
}

/**
 * Whether the idle screen is switched off by locking: only with the device admin granted, while the
 * screen is on, and while the stage is in front (the app cannot see touches in other apps).
 */
fun lockScreenNow(adminActive: Boolean, interactive: Boolean, stageVisible: Boolean): Boolean =
    adminActive && interactive && stageVisible

fun isRemindersMessage(json: String): Boolean =
    try {
        JSONObject(json).opt("type") == "reminders"
    } catch (e: JSONException) {
        false
    }

/** Whether a server JSON message names the active character, after which the wake phrases may differ. */
fun isCharacterMessage(json: String): Boolean =
    try {
        JSONObject(json).opt("type") == "character"
    } catch (e: JSONException) {
        false
    }

/**
 * Whether the call audio mode and the echo-cancelled mic input are held. They are taken when a
 * reply starts playing with the wake engine fed during playback (listen while talking on), kept
 * through the follow-up window and any later states of the turn, and released at IDLE, so the
 * recorder never restarts while the owner is likely to speak.
 */
fun holdsCallAudio(state: LoopState, mode: MicMode?, held: Boolean): Boolean = when {
    state == LoopState.IDLE -> false
    held -> true
    else -> state == LoopState.SPEAKING && mode == MicMode.WAKE_DURING_PLAYBACK
}

/** The loop event for a socket status: a closed or rejected socket ends any running turn. */
fun statusLoopEvent(status: String): LoopEvent? = when (status) {
    "closed", "unauthorized" -> LoopEvent.Disconnected
    else -> null
}

/** What the service does with one envelope posted by the stage page. */
sealed interface PageAction {
    data class Loop(val event: LoopEvent) : PageAction
    data class Forward(val messageJson: String) : PageAction // sent to the server unchanged
    data class Device(val name: String) : PageAction
    data class Save(val settings: TabletSettings) : PageAction
    data object Ready : PageAction
    data class LookRect(val id: String, val rect: io.github.mintypack.companion.service.LookRect) : PageAction
    data class LookSwitch(val id: String) : PageAction
    data class LookCancel(val id: String) : PageAction
}

/**
 * Decides what a page envelope does. A cancel becomes a loop event and is not forwarded,
 * because the loop sends the only cancel. Saved settings are merged onto [current].
 */
fun pageAction(json: String, current: TabletSettings): PageAction? {
    return when (val message = BridgeEnvelope.parsePage(json) ?: return null) {
        is PageMessage.Send ->
            if (isCancel(message.messageJson)) {
                PageAction.Loop(LoopEvent.PageCancel)
            } else {
                PageAction.Forward(message.messageJson)
            }
        is PageMessage.Playback ->
            PageAction.Loop(if (message.drained) LoopEvent.PlaybackDrained else LoopEvent.PlaybackStarted)
        is PageMessage.Device -> PageAction.Device(message.name)
        is PageMessage.SaveSettings -> {
            // parsePage fills invalid fields from the defaults; merging needs the raw object instead
            val raw = JSONObject(json).getJSONObject("settings")
            PageAction.Save(mergeSettings(current, raw))
        }
        PageMessage.Ready -> PageAction.Ready
        PageMessage.Wake -> PageAction.Loop(LoopEvent.WakeWord)
        is PageMessage.LookRect -> PageAction.LookRect(message.id, message.rect)
        is PageMessage.LookSwitch -> PageAction.LookSwitch(message.id)
        is PageMessage.LookCancel -> PageAction.LookCancel(message.id)
    }
}

private fun isCancel(messageJson: String): Boolean =
    try {
        JSONObject(messageJson).opt("type") == "cancel"
    } catch (e: JSONException) {
        false
    }

/**
 * Applies the valid fields of [saved] onto [current]. The backend address is normalized;
 * an address that is not an http(s) host keeps the current one.
 */
fun mergeSettings(current: TabletSettings, saved: JSONObject): TabletSettings {
    val merged = TabletSettings.fromJsonObject(saved, current)
    if (merged.backendUrl == current.backendUrl) return merged
    val normalized = TabletSettings.normalizeBackendUrl(merged.backendUrl) ?: current.backendUrl
    return merged.copy(backendUrl = normalized)
}

// Same scale as the browser page's own microphone level
private const val MIC_LEVEL_SCALE = 3f

/** Mic level for the page's sound bars: the RMS of PCM16 samples, scaled to 0..1. */
fun micLevel(sumOfSquares: Double, sampleCount: Int): Float {
    if (sampleCount <= 0) return 0f
    val rms = sqrt(sumOfSquares / sampleCount) / 32_768.0
    return min(1f, (rms * MIC_LEVEL_SCALE).toFloat())
}

/** Sum of squared PCM16 samples, the input of [micLevel]. */
fun sumOfSquares(samples: ShortArray): Double {
    var sum = 0.0
    for (sample in samples) {
        sum += sample.toDouble() * sample
    }
    return sum
}

/** Whether the stage keeps the screen on: always with no limit, else until the limit after the last turn. */
fun keepScreenOn(screenOffMinutes: Int?, lastActiveMs: Long, nowMs: Long): Boolean {
    if (screenOffMinutes == null) return true
    return nowMs - lastActiveMs < screenOffMinutes * 60_000L
}

// How long SPEAKING may go without a playback event from the page before the turn is dropped.
// The page reports each segment start and each drain, so this bounds one segment, not the whole reply
const val SPEAKING_STALL_MS = 60_000L

/** True when the page has reported no playback for too long while the loop is SPEAKING. */
fun speakingStalled(lastPlaybackEventMs: Long, nowMs: Long): Boolean =
    nowMs - lastPlaybackEventMs >= SPEAKING_STALL_MS

/** Text of the persistent notification. [phraseCount] is null until the first wake list arrives. */
fun notificationText(phraseCount: Int?, phrasesRejected: Boolean, micDown: Boolean): String {
    val main = when {
        micDown -> "Microphone unavailable, retrying"
        phraseCount == null -> "Waiting for the wake phrases from the backend"
        phraseCount == 0 -> "No wake phrase set"
        else -> "Nova is listening"
    }
    return if (phrasesRejected) "$main. New wake phrases were rejected; the previous ones stay." else main
}
