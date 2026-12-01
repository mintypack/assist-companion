package io.github.mintypack.companion.audio

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import kotlin.math.PI
import kotlin.math.min
import kotlin.math.sin

const val CHIME_SAMPLE_RATE = 24_000

private const val TONE_MS = 75
private const val FADE_MS = 10
private const val AMPLITUDE = 0.25 // of full scale, a soft level
private val TONES_HZ = listOf(880.0, 1_320.0) // a rising fifth

/**
 * The wake chime: two short sine tones, each faded in and out so it does not click.
 * About 150 ms of mono PCM16 at [sampleRate].
 */
fun chimeSamples(sampleRate: Int = CHIME_SAMPLE_RATE): ShortArray {
    val toneSamples = sampleRate * TONE_MS / 1_000
    val fadeSamples = sampleRate * FADE_MS / 1_000
    val out = ShortArray(toneSamples * TONES_HZ.size)
    TONES_HZ.forEachIndexed { tone, hz ->
        for (i in 0 until toneSamples) {
            // Linear ramp up over the first fade, down over the last
            val envelope = min(1.0, min(i, toneSamples - 1 - i).toDouble() / fadeSamples)
            val value = sin(2 * PI * hz * i / sampleRate) * envelope * AMPLITUDE
            out[tone * toneSamples + i] = (value * Short.MAX_VALUE).toInt().toShort()
        }
    }
    return out
}

/** Plays the wake chime. The sound is loaded once into a static AudioTrack and replayed from the start. */
class WakeChime {
    private val samples = chimeSamples()
    private val track = AudioTrack.Builder()
        .setAudioAttributes(
            AudioAttributes.Builder()
                // Media, like the stage's voice in the WebView: it follows the media volume, and Do Not
                // Disturb silences it only if it silences her voice too (it muted the sonification usage)
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build(),
        )
        .setAudioFormat(
            AudioFormat.Builder()
                .setSampleRate(CHIME_SAMPLE_RATE)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .build(),
        )
        // Static mode holds the whole sound in the track, so a replay needs no new data
        .setTransferMode(AudioTrack.MODE_STATIC)
        .setBufferSizeInBytes(samples.size * 2)
        .build()
        .also { it.write(samples, 0, samples.size) }

    fun play() {
        try {
            // Rewinds a track that played before; the first play starts at the beginning anyway
            if (track.playState != AudioTrack.PLAYSTATE_STOPPED) track.stop()
            track.reloadStaticData()
            track.play()
        } catch (e: IllegalStateException) {
            Log.w("WakeChime", "cannot play the chime: ${e.message}")
        }
    }

    fun release() {
        track.release()
    }
}
