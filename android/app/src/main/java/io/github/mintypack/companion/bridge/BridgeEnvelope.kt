package io.github.mintypack.companion.bridge

import io.github.mintypack.companion.service.LookRect
import io.github.mintypack.companion.service.Photo
import io.github.mintypack.companion.service.photosJson
import io.github.mintypack.companion.settings.TabletSettings
import java.util.Base64
import org.json.JSONException
import org.json.JSONObject

sealed interface PageMessage {
    data class Send(val messageJson: String) : PageMessage
    data class Playback(val drained: Boolean) : PageMessage
    data class Device(val name: String) : PageMessage
    data class SaveSettings(val settings: TabletSettings) : PageMessage
    data object Ready : PageMessage

    // A double tap on the stage, which counts as the wake phrase
    data object Wake : PageMessage

    // Look controls: where the preview goes, and the Switch and Cancel buttons
    data class LookRect(val id: String, val rect: io.github.mintypack.companion.service.LookRect) : PageMessage
    data class LookSwitch(val id: String) : PageMessage
    data class LookCancel(val id: String) : PageMessage
}

// JSON strings exchanged with the stage page through the JavaScript bridge
object BridgeEnvelope {
    // Returns null for anything that is not a well-formed page message
    fun parsePage(json: String): PageMessage? {
        val obj = try {
            JSONObject(json)
        } catch (e: JSONException) {
            return null
        }
        return when (obj.opt("kind")) {
            "send" -> obj.optJSONObject("message")?.let { PageMessage.Send(it.toString()) }
            "playback" -> when (obj.opt("event")) {
                "started" -> PageMessage.Playback(drained = false)
                "drained" -> PageMessage.Playback(drained = true)
                else -> null
            }
            "device" -> (obj.opt("name") as? String)?.let { PageMessage.Device(it) }
            "saveSettings" -> obj.optJSONObject("settings")?.let {
                PageMessage.SaveSettings(TabletSettings.fromJsonObject(it))
            }
            "ready" -> PageMessage.Ready
            "wake" -> PageMessage.Wake
            "look_rect" -> lookId(obj)?.let { id -> lookRect(obj)?.let { PageMessage.LookRect(id, it) } }
            "look_switch" -> lookId(obj)?.let { PageMessage.LookSwitch(it) }
            "look_cancel" -> lookId(obj)?.let { PageMessage.LookCancel(it) }
            else -> null
        }
    }

    private fun lookId(obj: JSONObject): String? = (obj.opt("id") as? String)?.takeIf { it.isNotBlank() }

    private fun lookRect(obj: JSONObject): LookRect? {
        val values = listOf("x", "y", "width", "height").map { (obj.opt(it) as? Number)?.toDouble() ?: return null }
        return LookRect(values[0], values[1], values[2], values[3])
    }

    fun server(messageJson: String): String =
        JSONObject().put("kind", "server").put("message", JSONObject(messageJson)).toString()

    fun audio(pcm: ByteArray): String =
        JSONObject().put("kind", "audio").put("data", Base64.getEncoder().encodeToString(pcm)).toString()

    fun status(status: String): String =
        JSONObject().put("kind", "status").put("status", status).toString()

    fun mic(level: Float?): String =
        JSONObject()
            .put("kind", "mic")
            .put("level", if (level == null) JSONObject.NULL else level.toDouble())
            .toString()

    // cameraPermission is read-only for the page: "granted", "denied" or "unasked"
    fun settings(settings: TabletSettings, cameraPermission: String = "unasked"): String =
        JSONObject()
            .put("kind", "settings")
            .put("settings", settings.toJsonObject().put("cameraPermission", cameraPermission))
            .toString()

    fun lookState(id: String, camera: String, countdownS: Int, switchMs: Long): String =
        JSONObject()
            .put("kind", "look_state")
            .put("id", id)
            .put("camera", camera)
            .put("countdown_s", countdownS)
            .put("switch_ms", switchMs)
            .toString()

    fun lookCaptured(id: String): String = JSONObject().put("kind", "look_captured").put("id", id).toString()

    fun lookEnd(id: String): String = JSONObject().put("kind", "look_end").put("id", id).toString()

    fun lookPhotos(id: String, photos: List<Photo>): String =
        JSONObject()
            .put("kind", "look_photos")
            .put("id", id)
            .put("photos", photosJson(photos))
            .toString()
}
