package io.github.mintypack.companion.audio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.abs

class WakeChimeTest {
    private val samples = chimeSamples(CHIME_SAMPLE_RATE)

    @Test
    fun lastsAboutOneHundredFiftyMilliseconds() {
        assertEquals(CHIME_SAMPLE_RATE * 150 / 1_000, samples.size)
    }

    @Test
    fun isSoftButAudible() {
        val peak = samples.maxOf { abs(it.toInt()) }
        assertTrue("peak $peak", peak > Short.MAX_VALUE / 8)
        assertTrue("peak $peak", peak <= Short.MAX_VALUE / 4 + 1)
    }

    @Test
    fun eachToneFadesInAndOut() {
        val toneSamples = samples.size / 2
        for (edge in listOf(0, toneSamples - 1, toneSamples, samples.size - 1)) {
            assertEquals("sample $edge", 0, samples[edge].toInt())
        }
        // Still quiet a few samples into the fade
        assertTrue(abs(samples[5].toInt()) < Short.MAX_VALUE / 40)
    }
}
