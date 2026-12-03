package io.github.mintypack.companion.service

import io.github.mintypack.companion.settings.TabletSettings
import java.util.Base64
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

// The backend rejects a jpeg larger than this
private const val MAX_JPEG_BYTES = 2_000_000

data class LookRequest(val id: String, val countdownS: Int)

data class Photo(val camera: String, val jpeg: ByteArray)

/** Returns the request for a `look` message, or null for another type, a blank id or malformed JSON. */
fun parseLook(json: String): LookRequest? {
    val obj = parseObject(json) ?: return null
    if (obj.opt("type") != "look") return null
    val id = obj.opt("id") as? String
    if (id.isNullOrBlank()) return null
    return LookRequest(id, obj.optInt("countdown_s", 0))
}

/** Returns the id of a `look_cancel` message, or null for another type, a blank id or malformed JSON. */
fun parseLookCancel(json: String): String? {
    val obj = parseObject(json) ?: return null
    if (obj.opt("type") != "look_cancel") return null
    val id = obj.opt("id") as? String
    return if (id.isNullOrBlank()) null else id
}

/** The `look_result` message. A photo over the size limit is dropped and reported as an error. */
fun lookResultJson(id: String, photos: List<Photo>, errors: List<Pair<String, String>>): String {
    val (sendable, oversized) = photos.partition { it.jpeg.size <= MAX_JPEG_BYTES }
    val allErrors = errors + oversized.map { it.camera to "photo too large" }
    val result = JSONObject()
        .put("type", "look_result")
        .put("id", id)
        .put("photos", photosJson(sendable))
    if (allErrors.isNotEmpty()) {
        val array = JSONArray()
        for ((camera, message) in allErrors) {
            array.put(JSONObject().put("camera", camera).put("message", message))
        }
        result.put("errors", array)
    }
    return result.toString()
}

fun photosJson(photos: List<Photo>): JSONArray {
    val array = JSONArray()
    for (photo in photos) {
        array.put(
            JSONObject()
                .put("camera", photo.camera)
                .put("jpeg", Base64.getEncoder().encodeToString(photo.jpeg)),
        )
    }
    return array
}

fun cameraAllowed(settings: TabletSettings, permissionGranted: Boolean): Boolean =
    settings.camera && permissionGranted

private fun parseObject(json: String): JSONObject? = try {
    JSONObject(json)
} catch (e: JSONException) {
    null
}
