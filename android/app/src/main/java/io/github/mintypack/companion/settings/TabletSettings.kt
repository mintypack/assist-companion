package io.github.mintypack.companion.settings

import android.content.SharedPreferences
import java.net.URI
import java.net.URISyntaxException
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONException
import org.json.JSONObject

enum class Sensitivity(val wireName: String) {
    LOW("low"),
    NORMAL("normal"),
    HIGH("high"),
}

data class TabletSettings(
    val backendUrl: String = "",
    val token: String = "",
    val followUpSeconds: Int = 6,
    val maxSpeechSeconds: Int = 15,
    val endSilenceMs: Int = 1_000,
    val listenWhileTalking: Boolean = false,
    val sensitivity: Sensitivity = Sensitivity.NORMAL,
    val screenOffMinutes: Int? = null,
    val kiosk: Boolean = false,
    val wakeChime: Boolean = true,
    val camera: Boolean = true,
) {
    // Leaves the token out, so a logged settings value cannot leak it
    override fun toString(): String =
        "TabletSettings(backendUrl=$backendUrl, token=${if (token.isEmpty()) "" else "<redacted>"}, " +
            "followUpSeconds=$followUpSeconds, maxSpeechSeconds=$maxSpeechSeconds, endSilenceMs=$endSilenceMs, " +
            "listenWhileTalking=$listenWhileTalking, " +
            "sensitivity=$sensitivity, screenOffMinutes=$screenOffMinutes, kiosk=$kiosk, wakeChime=$wakeChime, camera=$camera)"

    fun toJson(): String = toJsonObject().toString()

    fun toJsonObject(): JSONObject = JSONObject()
        .put("backendUrl", backendUrl)
        .put("token", token)
        .put("followUpSeconds", followUpSeconds)
        .put("maxSpeechSeconds", maxSpeechSeconds)
        .put("endSilenceMs", endSilenceMs)
        .put("listenWhileTalking", listenWhileTalking)
        .put("sensitivity", sensitivity.wireName)
        .put("screenOffMinutes", screenOffMinutes ?: JSONObject.NULL)
        .put("kiosk", kiosk)
        .put("wakeChime", wakeChime)
        .put("camera", camera)

    companion object {
        private val FOLLOW_UP_RANGE = 0..30

        // The backend takes up to 60 s of audio per utterance, which includes up to 5 s before speech starts
        val MAX_SPEECH_RANGE = 5..50
        val END_SILENCE_RANGE = 300..3_000
        private val SCREEN_OFF_RANGE = 1..240

        // Keeps each valid field and takes the fallback's value for missing or invalid ones
        fun fromJson(json: String, fallback: TabletSettings = TabletSettings()): TabletSettings {
            val obj = try {
                JSONObject(json)
            } catch (e: JSONException) {
                return fallback
            }
            return fromJsonObject(obj, fallback)
        }

        fun fromJsonObject(obj: JSONObject, fallback: TabletSettings = TabletSettings()): TabletSettings {
            val followUp = obj.opt("followUpSeconds")
            val maxSpeech = obj.opt("maxSpeechSeconds")
            val endSilence = obj.opt("endSilenceMs")
            val screenOff = obj.opt("screenOffMinutes")
            val sensitivity = Sensitivity.entries.firstOrNull { it.wireName == obj.opt("sensitivity") }
            return TabletSettings(
                backendUrl = obj.opt("backendUrl") as? String ?: fallback.backendUrl,
                token = obj.opt("token") as? String ?: fallback.token,
                followUpSeconds = if (followUp is Int && followUp in FOLLOW_UP_RANGE) {
                    followUp
                } else {
                    fallback.followUpSeconds
                },
                maxSpeechSeconds = if (maxSpeech is Int && maxSpeech in MAX_SPEECH_RANGE) {
                    maxSpeech
                } else {
                    fallback.maxSpeechSeconds
                },
                endSilenceMs = if (endSilence is Int && endSilence in END_SILENCE_RANGE) {
                    endSilence
                } else {
                    fallback.endSilenceMs
                },
                listenWhileTalking = obj.opt("listenWhileTalking") as? Boolean ?: fallback.listenWhileTalking,
                sensitivity = sensitivity ?: fallback.sensitivity,
                screenOffMinutes = when {
                    obj.has("screenOffMinutes") && obj.isNull("screenOffMinutes") -> null
                    screenOff is Int && screenOff in SCREEN_OFF_RANGE -> screenOff
                    else -> fallback.screenOffMinutes
                },
                kiosk = obj.opt("kiosk") as? Boolean ?: fallback.kiosk,
                wakeChime = obj.opt("wakeChime") as? Boolean ?: fallback.wakeChime,
                camera = obj.opt("camera") as? Boolean ?: fallback.camera,
            )
        }

        private val PORT_RANGE = 1..65535

        // Returns scheme://host[:port], or null if the input is not an http(s) host that OkHttp accepts
        fun normalizeBackendUrl(input: String): String? {
            val trimmed = input.trim()
            if (trimmed.isEmpty()) return null
            val withScheme = if (trimmed.contains("://")) trimmed else "http://$trimmed"
            val uri = try {
                URI(withScheme)
            } catch (e: URISyntaxException) {
                return null
            }
            val scheme = uri.scheme?.lowercase()
            if (scheme != "http" && scheme != "https") return null
            val host = uri.host
            if (host.isNullOrEmpty()) return null
            if (uri.port != -1 && uri.port !in PORT_RANGE) return null
            val port = if (uri.port == -1) "" else ":${uri.port}"
            val normalized = "$scheme://$host$port"
            // OkHttp throws on an address it cannot parse, so only those it parses are kept
            return if (normalized.toHttpUrlOrNull() != null) normalized else null
        }
    }
}

class TabletSettingsStore(private val prefs: SharedPreferences) {
    fun load(): TabletSettings {
        val json = prefs.getString(KEY, null) ?: return TabletSettings()
        return TabletSettings.fromJson(json)
    }

    fun save(settings: TabletSettings) {
        prefs.edit().putString(KEY, settings.toJson()).apply()
    }

    /** Whether the app has shown the camera permission dialog; Android cannot tell never asked from denied. */
    fun cameraAsked(): Boolean = prefs.getBoolean(CAMERA_ASKED_KEY, false)

    fun markCameraAsked() {
        prefs.edit().putBoolean(CAMERA_ASKED_KEY, true).apply()
    }

    private companion object {
        const val KEY = "settings"
        const val CAMERA_ASKED_KEY = "camera_asked"
    }
}
