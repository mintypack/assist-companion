package io.github.mintypack.companion.audio

import android.media.AudioAttributes
import android.media.SoundPool
import android.util.Log
import java.io.File

private const val TAG = "ChimePlayer"

/**
 * Plays the wake chime: the backend's custom sound once it is loaded, otherwise the built-in tone.
 * Create, use and play it on one thread with a Looper; SoundPool reports loads on that thread.
 */
class ChimePlayer {
    private val pool = SoundPool.Builder()
        .setMaxStreams(1)
        .setAudioAttributes(
            AudioAttributes.Builder()
                // Media, like the built-in tone and her voice, so Do Not Disturb treats them the same
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build(),
        )
        .build()
    private var builtIn: WakeChime? = null
    private var builtInFailed = false
    private var customFile: File? = null
    private var customId = 0 // SoundPool sound id, 0 when there is none
    private var customReady = false

    init {
        pool.setOnLoadCompleteListener { _, soundId, status ->
            // A load finishing after the file was replaced is ignored
            if (soundId != customId) return@setOnLoadCompleteListener
            customReady = status == 0
            if (!customReady) Log.w(TAG, "cannot load the custom chime, status $status")
        }
    }

    /** Uses [file] as the chime, or the built-in tone when null. The file loads in the background. */
    fun use(file: File?) {
        if (file == customFile) return
        if (customId != 0) pool.unload(customId)
        customFile = file
        customReady = false
        customId = if (file != null) pool.load(file.path, 1) else 0
    }

    fun play() {
        // SoundPool returns stream id 0 when it could not play
        if (customReady && pool.play(customId, 1f, 1f, 1, 0, 1f) != 0) return
        playBuiltIn()
    }

    fun release() {
        pool.release()
        builtIn?.release()
    }

    /** Plays the built-in tone, building it on first use; if the device cannot build it, it stays off. */
    private fun playBuiltIn() {
        if (builtInFailed) return
        val chime = builtIn ?: try {
            WakeChime().also { builtIn = it }
        } catch (e: RuntimeException) {
            builtInFailed = true
            Log.w(TAG, "cannot create the built-in chime: ${e.message}")
            return
        }
        chime.play()
    }
}
