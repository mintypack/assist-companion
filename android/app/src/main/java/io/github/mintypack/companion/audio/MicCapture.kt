package io.github.mintypack.companion.audio

import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AudioEffect
import android.media.audiofx.NoiseSuppressor
import android.os.Process
import android.util.Log

/** Samples in one 20 ms frame at 16 kHz. */
const val FRAME_SAMPLES = SAMPLE_RATE * 20 / 1_000

/**
 * Captures 16 kHz mono PCM16 from the microphone and hands out 20 ms frames.
 *
 * start creates the recorder on the calling thread, so setup errors are thrown there, and then
 * reads on its own "mic-capture" thread; onFrame runs on that thread. start, stop and
 * setEchoCancel are synchronized and must not be called from inside onFrame.
 * The app must hold the RECORD_AUDIO permission before start is called.
 */
class MicCapture() {
    private var echoCancel = false
    private var onFrame: ((ShortArray) -> Unit)? = null
    private var record: AudioRecord? = null
    private val effects = mutableListOf<AudioEffect>()
    private var thread: Thread? = null

    @Volatile
    private var running = false

    @Synchronized
    fun start(onFrame: (ShortArray) -> Unit) {
        check(thread == null) { "MicCapture is already capturing" }
        val recorder = createRecord()
        try {
            attachEffects(recorder.audioSessionId)
            recorder.startRecording()
            // startRecording does not throw when another app holds the mic; the state tells
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "AudioRecord did not start" }
        } catch (e: RuntimeException) {
            releaseEffects()
            recorder.release()
            throw e
        }
        record = recorder
        this.onFrame = onFrame
        running = true
        thread = Thread({ readLoop(recorder, onFrame) }, "mic-capture").apply { start() }
    }

    @Synchronized
    fun stop() {
        val current = thread ?: return
        check(Thread.currentThread() !== current) { "MicCapture.stop must not be called from onFrame" }
        running = false
        // The blocking read returns within one frame, so the join is short
        current.join()
        thread = null
        releaseEffects()
        record?.stop()
        record?.release()
        record = null
        onFrame = null
    }

    /**
     * Switches between the plain voice-recognition input and the echo-cancelled
     * voice-communication input. While capturing, the recorder restarts with the new input.
     */
    @Synchronized
    fun setEchoCancel(on: Boolean) {
        if (on == echoCancel) return
        echoCancel = on
        val callback = onFrame ?: return
        stop()
        start(callback)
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
        // Room for several frames so a slow onFrame does not drop audio
        val bufferBytes = maxOf(minBytes, FRAME_SAMPLES * 2 * 8)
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

    private fun attachEffects(sessionId: Int) {
        // Audio effects attach to the recorder's session; create returns null when the device has none
        if (NoiseSuppressor.isAvailable()) {
            NoiseSuppressor.create(sessionId)?.let { effects.add(it) }
        }
        if (echoCancel && AcousticEchoCanceler.isAvailable()) {
            AcousticEchoCanceler.create(sessionId)?.let { effects.add(it) }
        }
        effects.forEach { it.enabled = true }
    }

    private fun releaseEffects() {
        effects.forEach { it.release() }
        effects.clear()
    }

    private fun readLoop(recorder: AudioRecord, onFrame: (ShortArray) -> Unit) {
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
        while (running) {
            // A new array per frame, so callers may keep the frames they receive
            val frame = ShortArray(FRAME_SAMPLES)
            val read = recorder.read(frame, 0, FRAME_SAMPLES)
            if (read < 0) {
                Log.w(TAG, "AudioRecord.read failed with $read, capture stopped")
                return
            }
            if (read > 0) {
                onFrame(if (read == FRAME_SAMPLES) frame else frame.copyOf(read))
            }
        }
    }

    private companion object {
        const val TAG = "MicCapture"
    }
}
