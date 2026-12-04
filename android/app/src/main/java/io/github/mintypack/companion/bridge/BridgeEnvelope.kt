package io.github.mintypack.companion.bridge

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
            else -> null
        }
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

    fun lookPhotos(id: String, photos: List<Photo>): String =
        JSONObject()
            .put("kind", "look_photos")
            .put("id", id)
            .put("photos", photosJson(photos))
            .toString()
}
