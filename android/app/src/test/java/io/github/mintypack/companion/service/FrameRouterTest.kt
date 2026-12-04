package io.github.mintypack.companion.service

import io.github.mintypack.companion.audio.SpeechDetector
import io.github.mintypack.companion.audio.SpeechEvent
import io.github.mintypack.companion.audio.WakePhrase
import io.github.mintypack.companion.audio.WakeWordEngine
import io.github.mintypack.companion.loop.MicMode
import io.github.mintypack.companion.settings.Sensitivity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FrameRouterTest {
    // Frames of 4 samples, each sample holding the frame's id, so sent audio can be read back as ids
    private fun frame(id: Int) = ShortArray(FRAME) { id.toShort() }

    private fun ids(samples: ShortArray): List<Int> = samples.toList().chunked(FRAME).map { it.first().toInt() }

    /** Fires [delayFrames] frames after a frame with id [MARKER], like a spotter that reports late. */
    private class LateWakeEngine(private val delayFrames: Int) : WakeWordEngine {
        private var countdown = -1

        override fun setPhrases(phrases: List<WakePhrase>, sensitivity: Sensitivity) {}

        override fun accept(frame: ShortArray): Boolean {
            if (frame[0].toInt() == MARKER) {
                countdown = delayFrames
                return delayFrames == 0
            }
            if (countdown > 0) {
                countdown--
                return countdown == 0
            }
            return false
        }

        override fun reset() {
            countdown = -1
        }
    }

    private class NoSpeech : SpeechDetector {
        override fun accept(frame: ShortArray): SpeechEvent? = null
        override fun reset() {}
    }

    // A 1 s ring and a 10-frame wake tail at the test's frame size
    private fun router(delayFrames: Int = 3) =
        FrameRouter(LateWakeEngine(delayFrames), NoSpeech(), wakeTailSamples = 10 * FRAME, ringCapacitySamples = 50 * FRAME)

    @Test
    fun speechWithoutAWakePhraseSendsNoWakeTail() {
        val router = router()
        (1..20).forEach { assertFalse(router.accept(frame(it)).wakeHeard) }
        router.setMode(MicMode.SPEECH)
        assertEquals(0, router.audioStart().size)
    }

    @Test
    fun wordsBetweenThePhraseAndTheDetectionFollowAudioStart() {
        val router = router(delayFrames = 3)
        (1..20).forEach { assertFalse(router.accept(frame(it)).wakeHeard) }
        router.accept(frame(MARKER))
        assertFalse(router.accept(frame(21)).wakeHeard)
        assertFalse(router.accept(frame(22)).wakeHeard)
        assertTrue(router.accept(frame(23)).wakeHeard)

        // The loop's effects for a wake: SPEECH, audio_start with the buffer, then live streaming
        router.setMode(MicMode.SPEECH)
        val sent = ids(router.audioStart())
        router.startStreaming()
        val live = router.accept(frame(24)).stream

        assertEquals(10, sent.size)
        assertEquals(listOf(21, 22, 23), sent.takeLast(3))
        assertEquals(listOf(24), ids(live!!))
    }

    @Test
    fun followUpSendsOnlyItsOwnPreRoll() {
        val router = router()
        router.setMode(MicMode.PAUSED)
        repeat(30) { router.accept(frame(REPLY)) }
        router.setMode(MicMode.SPEECH)
        (1..5).forEach { assertNull(router.accept(frame(it)).stream) }
        assertEquals(listOf(1, 2, 3, 4, 5), ids(router.audioStart()))
    }

    @Test
    fun followUpAfterListenWhileTalkingDropsTheReply() {
        val router = router()
        router.setMode(MicMode.PAUSED)
        router.setMode(MicMode.WAKE_DURING_PLAYBACK)
        repeat(30) { router.accept(frame(REPLY)) }
        router.setMode(MicMode.SPEECH)
        router.accept(frame(1))
        assertEquals(listOf(1), ids(router.audioStart()))
    }

    @Test
    fun wakeAfterAReplySendsNoReplyAudio() {
        val router = router(delayFrames = 2)
        router.setMode(MicMode.PAUSED)
        repeat(30) { router.accept(frame(REPLY)) }
        router.setMode(MicMode.WAKE_ONLY)
        router.accept(frame(MARKER))
        router.accept(frame(1))
        assertTrue(router.accept(frame(2)).wakeHeard)
        router.setMode(MicMode.SPEECH)
        val sent = ids(router.audioStart())
        assertFalse(sent.contains(REPLY))
        assertEquals(listOf(MARKER, 1, 2), sent)
    }

    @Test
    fun bargeInKeepsTheWordsAfterThePhrase() {
        val router = router(delayFrames = 2)
        router.setMode(MicMode.PAUSED)
        repeat(30) { router.accept(frame(REPLY)) }
        router.setMode(MicMode.WAKE_DURING_PLAYBACK)
        repeat(20) { router.accept(frame(ECHO)) }
        router.accept(frame(MARKER))
        router.accept(frame(1))
        assertTrue(router.accept(frame(2)).wakeHeard)
        router.setMode(MicMode.SPEECH)
        val sent = ids(router.audioStart())
        assertFalse(sent.contains(REPLY))
        assertEquals(listOf(MARKER, 1, 2), sent.takeLast(3))
    }

    @Test
    fun anIgnoredWakeDoesNotMarkALaterSpeechStart() {
        val router = router(delayFrames = 0)
        router.setMode(MicMode.WAKE_DURING_PLAYBACK)
        assertTrue(router.accept(frame(MARKER)).wakeHeard)
        // The loop ignored the wake (for example the stage was unavailable); more reply frames follow
        repeat(20) { router.accept(frame(REPLY)) }
        router.setMode(MicMode.SPEECH)
        router.accept(frame(1))
        assertEquals(listOf(1), ids(router.audioStart()))
    }

    @Test
    fun streamingFramesSkipTheRing() {
        val router = router()
        router.setMode(MicMode.SPEECH)
        router.startStreaming()
        assertEquals(listOf(7), ids(router.accept(frame(7)).stream!!))
        router.stopStreaming()
        router.setMode(MicMode.PAUSED)
        assertEquals(0, router.audioStart().size)
    }

    private companion object {
        const val FRAME = 4
        const val MARKER = 100
        const val REPLY = 900
        const val ECHO = 800
    }
}
