package io.github.mintypack.companion.audio

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SpeechDetectorTest {
    @Test
    fun reportsSpeechEdgesOnly() {
        assertEquals(SpeechEvent.STARTED, speechEdge(wasSpeaking = false, isSpeaking = true))
        assertEquals(SpeechEvent.ENDED, speechEdge(wasSpeaking = true, isSpeaking = false))
        assertNull(speechEdge(wasSpeaking = true, isSpeaking = true))
        assertNull(speechEdge(wasSpeaking = false, isSpeaking = false))
    }

    @Test
    fun convertsPcm16ToFloatSamples() {
        val pcm = shortArrayOf(0, 16384, Short.MIN_VALUE)
        assertArrayEquals(floatArrayOf(0f, 0.5f, -1f), pcm.toFloatSamples(), 0f)
    }
}
