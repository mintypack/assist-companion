package io.github.mintypack.companion.service

import io.github.mintypack.companion.settings.TabletSettings
import java.util.Base64
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

// The backend rejects a jpeg larger than this
private const val MAX_JPEG_BYTES = 2_000_000

// The longest countdown the app runs, whatever the backend asks for
private const val MAX_COUNTDOWN_S = 10

// How long the backend waits when its look message does not say
private const val DEFAULT_TIMEOUT_S = 15

// Time kept free after the last countdown for the capture and the result to reach the backend
private const val LOOK_MARGIN_MS = 5_000L

/** The error message of a look the owner cancelled; the backend tells the model so. */
const val CANCELLED_BY_OWNER = "cancelled by the owner"

data class LookRequest(val id: String, val countdownS: Int, val camera: String, val timeoutS: Int)

/** Where the page wants the camera preview, in CSS pixels of the page. */
data class LookRect(val x: Double, val y: Double, val width: Double, val height: Double)

data class Photo(val camera: String, val jpeg: ByteArray)

/** The error list of a look that took no photo with [camera]. */
fun failedLook(camera: String, message: String): List<Pair<String, String>> = listOf(camera to message)

fun otherCamera(camera: String): String = if (camera == "front") "back" else "front"

/** The camera a look starts with: the requested one if present, else the other, else null. */
fun startCamera(requested: String, hasFront: Boolean, hasBack: Boolean): String? {
    fun present(camera: String) = if (camera == "front") hasFront else hasBack
    return when {
        present(requested) -> requested
        present(otherCamera(requested)) -> otherCamera(requested)
        else -> null
    }
}

/** How long from [nowMs] a switch may still start a full countdown before the backend's deadline. */
fun switchWindowMs(nowMs: Long, deadlineMs: Long, countdownS: Int): Long =
    maxOf(0L, deadlineMs - nowMs - countdownS * 1_000L - LOOK_MARGIN_MS)

/** Returns the request for a `look` message, or null for another type, a blank id or malformed JSON. */
fun parseLook(json: String): LookRequest? {
    val obj = parseObject(json) ?: return null
    if (obj.opt("type") != "look") return null
    val id = obj.opt("id") as? String
    if (id.isNullOrBlank()) return null
    val camera = if (obj.opt("camera") == "back") "back" else "front"
    val timeoutS = maxOf(1, obj.optInt("timeout_s", DEFAULT_TIMEOUT_S))
    return LookRequest(id, obj.optInt("countdown_s", 0), camera, timeoutS)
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

fun clampCountdown(seconds: Int): Int = seconds.coerceIn(0, MAX_COUNTDOWN_S)

/**
 * The camera permission as the page sees it: "granted", "denied" or "unasked". Android cannot tell
 * a never asked permission from a denied one, so the app remembers whether it asked.
 */
fun cameraPermissionState(granted: Boolean, asked: Boolean): String = when {
    granted -> "granted"
    asked -> "denied"
    else -> "unasked"
}

/** Width and height scaled down so the longest side is at most [maxSide]; smaller sizes are kept. */
fun fitLongestSide(width: Int, height: Int, maxSide: Int): Pair<Int, Int> {
    val longest = maxOf(width, height)
    if (longest <= maxSide) return width to height
    val scale = maxSide.toDouble() / longest
    val scaledWidth = maxOf(1, Math.round(width * scale).toInt())
    val scaledHeight = maxOf(1, Math.round(height * scale).toInt())
    return scaledWidth to scaledHeight
}

/**
 * The shape (width to height) of the page's preview box for a screen of this size: 3:4 when the
 * screen is not wider than tall, like the page's CSS portrait rule, otherwise 4:3.
 */
fun boxAspect(screenWidth: Int, screenHeight: Int): Pair<Int, Int> =
    if (screenWidth <= screenHeight) 3 to 4 else 4 to 3

/** A part of a photo, in pixels. */
data class PhotoCrop(val x: Int, val y: Int, val width: Int, val height: Int)

/**
 * The part of a decoded photo to keep: the capture's crop rect (left, top, right, bottom in the
 * image's pixels), kept inside the image. Null when the crop is the whole image, or when the
 * bitmap's size differs from the image's, which means the decoder already cropped it.
 */
fun photoCrop(
    bitmapWidth: Int,
    bitmapHeight: Int,
    imageWidth: Int,
    imageHeight: Int,
    left: Int,
    top: Int,
    right: Int,
    bottom: Int,
): PhotoCrop? {
    if (bitmapWidth != imageWidth || bitmapHeight != imageHeight) return null
    val x = left.coerceIn(0, imageWidth)
    val y = top.coerceIn(0, imageHeight)
    val width = right.coerceIn(x, imageWidth) - x
    val height = bottom.coerceIn(y, imageHeight) - y
    if (width == 0 || height == 0) return null
    if (width == imageWidth && height == imageHeight) return null
    return PhotoCrop(x, y, width, height)
}

private fun parseObject(json: String): JSONObject? = try {
    JSONObject(json)
} catch (e: JSONException) {
    null
}
