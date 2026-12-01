package io.github.mintypack.companion.service

import android.util.Log
import io.github.mintypack.companion.audio.RingBuffer
import io.github.mintypack.companion.audio.SAMPLE_RATE
import io.github.mintypack.companion.audio.wavBytes
import io.github.mintypack.companion.loop.MicMode
import java.io.File
import java.util.Locale
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.sqrt

/** Action of the debug broadcast that writes the last mic audio to the app's cache dir. */
const val DUMP_AUDIO_ACTION = "io.github.mintypack.companion.DUMP_AUDIO"

/** One line of the mic level log: RMS and peak as fractions of full scale and in dBFS. */
fun levelLine(mode: MicMode, sumOfSquares: Double, wakeSamples: Int, peak: Int): String {
    if (wakeSamples == 0) return "mode=$mode wake input: none"
    val rms = sqrt(sumOfSquares / wakeSamples) / 32_768.0
    val peakFraction = peak / 32_768.0
    return String.format(
        Locale.ROOT,
        "mode=$mode wake input rms=%.4f (%.1f dBFS) peak=%.4f (%.1f dBFS)",
        rms,
        dbfs(rms),
        peakFraction,
        dbfs(peakFraction),
    )
}

private fun dbfs(fraction: Double): Double = if (fraction <= 0.0) -120.0 else 20 * log10(fraction)

/**
 * Debug builds only: logs the level of the audio fed to the wake word engine once a second and
 * keeps its last 10 s for [dump]. Used on the worker thread only.
 */
class MicDiagnostics(private val cacheDir: File) {
    private val recent = RingBuffer(SAMPLE_RATE * 10)
    private var sumOfSquares = 0.0
    private var wakeSamples = 0
    private var peak = 0
    private var seenSamples = 0

    fun onFrame(frame: ShortArray, mode: MicMode, fedToWake: Boolean) {
        if (fedToWake) {
            recent.write(frame)
            sumOfSquares += sumOfSquares(frame)
            wakeSamples += frame.size
            for (sample in frame) peak = max(peak, abs(sample.toInt()))
        }
        seenSamples += frame.size
        if (seenSamples >= SAMPLE_RATE) {
            Log.d(TAG, levelLine(mode, sumOfSquares, wakeSamples, peak))
            sumOfSquares = 0.0
            wakeSamples = 0
            peak = 0
            seenSamples = 0
        }
    }

    /** Writes the last 10 s of wake engine input as a 16 kHz mono WAV and logs where; the audio is kept for another dump. */
    fun dump() {
        val file = File(cacheDir, "mic-dump.wav")
        try {
            file.writeBytes(wavBytes(recent.snapshot(), SAMPLE_RATE))
            Log.d(TAG, "mic dump written to ${file.absolutePath}")
        } catch (e: java.io.IOException) {
            Log.w(TAG, "cannot write the mic dump: ${e.message}")
        }
    }

    private companion object {
        const val TAG = "CompanionAudio"
    }
}
