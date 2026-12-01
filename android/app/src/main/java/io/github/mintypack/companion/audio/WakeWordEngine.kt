package io.github.mintypack.companion.audio

import android.content.res.AssetManager
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.KeywordSpotter
import com.k2fsa.sherpa.onnx.KeywordSpotterConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineStream
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import io.github.mintypack.companion.settings.Sensitivity

/** A wake phrase as the backend sends it: lowercase text and its BPE tokens. */
data class WakePhrase(val text: String, val tokens: String)

interface WakeWordEngine {
    fun setPhrases(phrases: List<WakePhrase>, sensitivity: Sensitivity)

    /** Feeds one PCM16 frame and returns true when a wake phrase was heard. */
    fun accept(frame: ShortArray): Boolean
    fun reset()
}

/** Trigger probability for a sensitivity: a lower threshold wakes more easily. */
fun thresholdFor(sensitivity: Sensitivity): Float = when (sensitivity) {
    Sensitivity.LOW -> 0.35f
    Sensitivity.NORMAL -> 0.25f
    Sensitivity.HIGH -> 0.15f
}

/** One sherpa-onnx keyword line: tokens, then "#threshold", then "@phrase" with spaces as underscores. */
fun keywordLine(phrase: WakePhrase, sensitivity: Sensitivity): String =
    "${phrase.tokens} #${thresholdFor(sensitivity)} @${phrase.text.replace(' ', '_')}"

// sherpa-onnx splits the keywords passed to createStream on "/"
private const val KEYWORD_SEPARATOR = "/"

private const val KWS_DIR = "kws"
private const val KWS_MODEL = "epoch-12-avg-2-chunk-16-left-64.int8.onnx"

/**
 * Open-vocabulary wake word spotting with the sherpa-onnx GigaSpeech zipformer model.
 * The model loads once; setPhrases only swaps the keyword stream.
 * Methods are synchronized so phrases can change while the capture thread calls accept.
 */
class SherpaWakeWordEngine(assets: AssetManager) : WakeWordEngine {
    private val spotter = KeywordSpotter(
        assets,
        KeywordSpotterConfig(
            featConfig = FeatureConfig(sampleRate = SAMPLE_RATE, featureDim = 80),
            modelConfig = OnlineModelConfig(
                transducer = OnlineTransducerModelConfig(
                    encoder = "$KWS_DIR/encoder-$KWS_MODEL",
                    decoder = "$KWS_DIR/decoder-$KWS_MODEL",
                    joiner = "$KWS_DIR/joiner-$KWS_MODEL",
                ),
                tokens = "$KWS_DIR/tokens.txt",
                // Empty lets sherpa-onnx read the model type from the model file, as the Python API does
                modelType = "",
                numThreads = 1,
            ),
            maxActivePaths = 4,
            // sherpa-onnx requires a default keywords file; it is empty so only the phrases given to setPhrases are active
            keywordsFile = "wake/keywords.txt",
            // The Python API's defaults, with which the model was checked on recorded audio; the Kotlin
            // defaults differ (score 1.5, two trailing blanks). Each keyword line sets its own threshold.
            keywordsScore = 1.0f,
            keywordsThreshold = 0.25f,
            numTrailingBlanks = 1,
        ),
    )
    private var stream: OnlineStream? = null
    private var released = false

    /**
     * Replaces the active phrases. An empty list disables detection.
     * Throws IllegalArgumentException when sherpa-onnx rejects the keywords, for example a token
     * not in the model; the previous phrases then stay active.
     */
    @Synchronized
    override fun setPhrases(phrases: List<WakePhrase>, sensitivity: Sensitivity) {
        check(!released) { "SherpaWakeWordEngine was released" }
        val replacement = if (phrases.isEmpty()) {
            null
        } else {
            val keywords = phrases.joinToString(KEYWORD_SEPARATOR) { keywordLine(it, sensitivity) }
            val created = spotter.createStream(keywords)
            // sherpa-onnx returns a null native stream when it cannot encode the keywords
            require(created.ptr != 0L) { "sherpa-onnx rejected the wake phrases: $keywords" }
            created
        }
        stream?.release()
        stream = replacement
    }

    @Synchronized
    override fun accept(frame: ShortArray): Boolean {
        val active = stream ?: return false
        active.acceptWaveform(frame.toFloatSamples(), SAMPLE_RATE)
        while (spotter.isReady(active)) {
            spotter.decode(active)
            // A detection is reported by the decode that found it; a later decode in the same loop would hide it
            if (spotter.getResult(active).keyword.isNotEmpty()) {
                // Clears the decoder state so the same utterance is not reported again
                spotter.reset(active)
                return true
            }
        }
        return false
    }

    @Synchronized
    override fun reset() {
        stream?.let { spotter.reset(it) }
    }

    /** Frees the native model and stream; afterwards accept returns false and setPhrases throws. */
    @Synchronized
    fun release() {
        if (released) return
        released = true
        stream?.release()
        stream = null
        spotter.release()
    }
}
