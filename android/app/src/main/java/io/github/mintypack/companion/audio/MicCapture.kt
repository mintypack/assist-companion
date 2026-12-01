package io.github.mintypack.companion.audio

import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AudioEffect
import android.media.audiofx.NoiseSuppressor
import android.os.Process

/** Samples in one 20 ms frame at 16 kHz. */
const val FRAME_SAMPLES = SAMPLE_RATE * 20 / 1_000

/**
 * Captures 16 kHz mono PCM16 from the microphone and hands out 20 ms frames.
 *
 * start creates the recorder on the calling thread, so setup errors are thrown there, and then
 * reads on its own "mic-capture" thread. onFrame and onError run on that thread.
 * start, stop and setEchoCancel are synchronized; stop and setEchoCancel must not be called
 * from inside onFrame. The app must hold the RECORD_AUDIO permission before start is called.
 */
class MicCapture {
    private var echoCancel = false
    private var session: Session? = null

    /** One recorder run: the recorder, its effects, the reading thread and the callbacks. */
    private class Session(
        val record: AudioRecord,
        val effects: List<AudioEffect>,
        val onFrame: (ShortArray) -> Unit,
        val onError: (Throwable) -> Unit,
    ) {
        @Volatile
        var running = true
        lateinit var thread: Thread

        fun release() {
            effects.forEach { it.release() }
            record.release()
        }
    }

    /**
     * Starts capturing. If a read fails later (for example after the audio server restarts),
     * the recorder is released, capture stops, and onError is called once on the capture thread.
     * MicCapture does not retry; start may be called again, also from inside onError.
     */
    @Synchronized
    fun start(onFrame: (ShortArray) -> Unit, onError: (Throwable) -> Unit) {
        check(session == null) { "MicCapture is already capturing" }
        val recorder = createRecord()
        val effects = mutableListOf<AudioEffect>()
        try {
            attachEffects(recorder.audioSessionId, effects)
            recorder.startRecording()
            // startRecording does not throw when another app holds the mic; the state tells
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "AudioRecord did not start" }
        } catch (e: RuntimeException) {
            effects.forEach { it.release() }
            recorder.release()
            throw e
        }
        val started = Session(recorder, effects, onFrame, onError)
        started.thread = Thread({ readLoop(started) }, "mic-capture")
        session = started
        started.thread.start()
    }

    @Synchronized
    fun stop() {
        val current = session ?: return
        check(Thread.currentThread() !== current.thread) { "MicCapture.stop must not be called from onFrame" }
        session = null
        current.running = false
        // Stopping the recorder makes a pending read return right away
        current.record.stop()
        current.thread.join(JOIN_TIMEOUT_MS)
        current.release()
    }

    /**
     * Switches between the plain voice-recognition input and the echo-cancelled
     * voice-communication input. While capturing, the recorder restarts with the new input
     * and the same callbacks. If that restart fails, this throws and capture stays stopped;
     * the caller must call start again.
     */
    @Synchronized
    fun setEchoCancel(on: Boolean) {
        if (on == echoCancel) return
        echoCancel = on
        val current = session ?: return
        stop()
        start(current.onFrame, current.onError)
    }

    private fun createRecord(): AudioRecord {
        // VOICE_COMMUNICATION is tuned for calls and pairs with the echo canceller
        val source = if (echoCancel) {
            MediaRecorder.AudioSource.VOICE_COMMUNICATION
        } else {
            MediaRecorder.AudioSource.VOICE_RECOGNITION
        }
        val minBytes = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        // About 0.5 s of audio, since wake word and VAD work runs on the capture thread
        val bufferBytes = maxOf(minBytes, SAMPLE_RATE / 2 * BYTES_PER_SAMPLE)
        val recorder = try {
            AudioRecord(
                source,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                bufferBytes,
            )
        } catch (e: SecurityException) {
            throw IllegalStateException("RECORD_AUDIO permission is not granted", e)
        }
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            throw IllegalStateException("AudioRecord failed to initialize")
        }
        return recorder
    }

    private fun attachEffects(sessionId: Int, effects: MutableList<AudioEffect>) {
        // Audio effects attach to the recorder's session; create returns null when the device has none
        if (NoiseSuppressor.isAvailable()) {
            NoiseSuppressor.create(sessionId)?.let { effects.add(it) }
        }
        if (echoCancel && AcousticEchoCanceler.isAvailable()) {
            AcousticEchoCanceler.create(sessionId)?.let { effects.add(it) }
        }
        effects.forEach { it.enabled = true }
    }

    private fun readLoop(current: Session) {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        while (current.running) {
            // A new array per frame, so callers may keep the frames they receive
            val frame = ShortArray(FRAME_SAMPLES)
            val read = current.record.read(frame, 0, FRAME_SAMPLES)
            // stop() ended this session; whatever read returned is not an error
            if (!current.running) return
            if (read < 0) {
                failed(current, read)
                return
            }
            if (read > 0) {
                current.onFrame(if (read == FRAME_SAMPLES) frame else frame.copyOf(read))
            }
        }
    }

    // Runs on the capture thread after a read error
    private fun failed(current: Session, code: Int) {
        synchronized(this) {
            // stop() may have ended this session meanwhile; then it already released everything
            if (session !== current) return
            session = null
            current.running = false
            current.release()
        }
        current.onError(IllegalStateException("AudioRecord.read failed with $code"))
    }

    private companion object {
        const val BYTES_PER_SAMPLE = 2
        const val JOIN_TIMEOUT_MS = 1_000L
    }
}
