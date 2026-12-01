package io.github.mintypack.companion.service

import io.github.mintypack.companion.audio.RingBuffer
import io.github.mintypack.companion.audio.SAMPLE_RATE
import io.github.mintypack.companion.audio.SpeechDetector
import io.github.mintypack.companion.audio.SpeechEvent
import io.github.mintypack.companion.audio.WakeWordEngine
import io.github.mintypack.companion.loop.MicMode

/**
 * Audio sent after audio_start when a wake phrase started the utterance: the last 700 ms of the
 * ring. The spotter reports the phrase a moment after it ends, so the words said in that gap are
 * in the ring; the tail may also hold the end of the phrase itself.
 */
const val WAKE_TAIL_SAMPLES = SAMPLE_RATE * 700 / 1_000

/**
 * Routes mic frames by [MicMode] to the wake word engine, the speech detector, the stream or the
 * ring buffer, and decides which buffered audio follows audio_start.
 *
 * Not thread safe: the service calls it on its worker thread only. The service carries out the
 * loop's effects synchronously, so a wake detection and the switch to SPEECH happen before the
 * next frame arrives.
 */
class FrameRouter(
    private val wake: WakeWordEngine,
    private val speech: SpeechDetector,
    private val wakeTailSamples: Int = WAKE_TAIL_SAMPLES,
    ringCapacitySamples: Int = SAMPLE_RATE,
) {
    /** What one frame produced: a wake detection, a speech edge, and the frame to stream if streaming. */
    class FrameResult(
        val wakeHeard: Boolean = false,
        val speech: SpeechEvent? = null,
        val stream: ShortArray? = null,
    )

    private val ring = RingBuffer(ringCapacitySamples)

    var mode: MicMode = MicMode.WAKE_ONLY
        private set

    private var streaming = false

    // True from a wake detection until the next frame; SPEECH entered meanwhile was started by that wake
    private var wakeJustHeard = false

    // True when the next audio_start follows a wake phrase rather than the follow-up window
    private var sendWakeTail = false

    fun accept(frame: ShortArray): FrameResult {
        wakeJustHeard = false
        return when (mode) {
            MicMode.WAKE_ONLY, MicMode.WAKE_DURING_PLAYBACK -> {
                ring.write(frame)
                if (wake.accept(frame)) {
                    wakeJustHeard = true
                    FrameResult(wakeHeard = true)
                } else {
                    NOTHING
                }
            }
            MicMode.SPEECH -> {
                val stream = if (streaming) {
                    frame
                } else {
                    // The speech that opens a follow-up utterance is sent from here
                    ring.write(frame)
                    null
                }
                FrameResult(speech = speech.accept(frame), stream = stream)
            }
            // Nothing listens, but the ring keeps the latest audio
            MicMode.PAUSED -> {
                ring.write(frame)
                NOTHING
            }
        }
    }

    fun setMode(next: MicMode) {
        val previous = mode
        mode = next
        when (next) {
            MicMode.WAKE_ONLY, MicMode.WAKE_DURING_PLAYBACK -> {
                wake.reset()
                sendWakeTail = false
                // Audio from a turn (the owner's utterance or the reply playing) is never sent later
                if (previous == MicMode.PAUSED || previous == MicMode.SPEECH) ring.clear()
            }
            MicMode.SPEECH -> {
                speech.reset()
                sendWakeTail = wakeJustHeard
                // The follow-up window starts with an empty ring, so no reply audio is sent
                if (!wakeJustHeard) ring.clear()
            }
            MicMode.PAUSED -> sendWakeTail = false
        }
    }

    /**
     * Buffered audio to send right after audio_start, oldest first; empties the ring.
     * After a wake phrase only the last [wakeTailSamples]; in the follow-up window the whole ring.
     */
    fun audioStart(): ShortArray {
        val buffered = ring.drain()
        val tailOnly = sendWakeTail
        sendWakeTail = false
        if (!tailOnly || buffered.size <= wakeTailSamples) return buffered
        return buffered.copyOfRange(buffered.size - wakeTailSamples, buffered.size)
    }

    /** Drops the buffered audio, for example when audio_start could not be sent. */
    fun clearBuffer() {
        ring.clear()
        sendWakeTail = false
    }

    fun startStreaming() {
        streaming = true
    }

    fun stopStreaming() {
        streaming = false
    }

    private companion object {
        val NOTHING = FrameResult()
    }
}
