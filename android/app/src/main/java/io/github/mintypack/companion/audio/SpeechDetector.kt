package io.github.mintypack.companion.audio

import android.content.res.AssetManager
import com.k2fsa.sherpa.onnx.SileroVadModelConfig
import com.k2fsa.sherpa.onnx.Vad
import com.k2fsa.sherpa.onnx.VadModelConfig

enum class SpeechEvent { STARTED, ENDED }

interface SpeechDetector {
    /** Feeds one PCM16 frame and returns STARTED or ENDED when speech begins or stops, otherwise null. */
    fun accept(frame: ShortArray): SpeechEvent?
    fun reset()
}

/** Turns two consecutive "is someone speaking" readings into a speech event. */
fun speechEdge(wasSpeaking: Boolean, isSpeaking: Boolean): SpeechEvent? = when {
    !wasSpeaking && isSpeaking -> SpeechEvent.STARTED
    wasSpeaking && !isSpeaking -> SpeechEvent.ENDED
    else -> null
}

/**
 * Speech start and end detection with Silero VAD through sherpa-onnx.
 * Speech ends after silenceMs of silence. Methods are synchronized so reset can come from another thread.
 */
class SileroSpeechDetector(assets: AssetManager, silenceMs: Int = 1_000) : SpeechDetector {
    private val vad = Vad(
        assets,
        VadModelConfig(
            sileroVadModelConfig = SileroVadModelConfig(
                model = "vad/silero_vad.onnx",
                threshold = 0.5f,
                minSilenceDuration = silenceMs / 1_000f,
                minSpeechDuration = 0.25f,
                windowSize = 512,
                // Above the listening loop's 15 s utterance cap, so the loop decides when an utterance is too long
                maxSpeechDuration = 20f,
            ),
            sampleRate = SAMPLE_RATE,
            numThreads = 1,
        ),
    )
    private var speaking = false
    private var released = false

    @Synchronized
    override fun accept(frame: ShortArray): SpeechEvent? {
        // The native model is gone after release
        if (released) return null
        vad.acceptWaveform(frame.toFloatSamples())
        // The VAD queues finished speech segments; the audio is streamed elsewhere, so they are dropped
        vad.clear()
        val nowSpeaking = vad.isSpeechDetected()
        val event = speechEdge(speaking, nowSpeaking)
        speaking = nowSpeaking
        return event
    }

    @Synchronized
    override fun reset() {
        if (released) return
        vad.reset()
        speaking = false
    }

    /** Frees the native model; afterwards accept returns null and reset does nothing. */
    @Synchronized
    fun release() {
        if (released) return
        released = true
        vad.release()
    }
}
