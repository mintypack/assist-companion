package io.github.mintypack.companion.audio

import io.github.mintypack.companion.settings.Sensitivity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class KeywordLineTest {
    @Test
    fun buildsTheSherpaKeywordLine() {
        val phrase = WakePhrase("hey nova", "▁HE Y ▁NO V A")
        assertEquals("▁HE Y ▁NO V A #0.25 @hey_nova", keywordLine(phrase, Sensitivity.NORMAL))
    }

    @Test
    fun usesTheThresholdForTheSensitivity() {
        val phrase = WakePhrase("hey nova", "▁HE Y ▁NO V A")
        assertEquals("▁HE Y ▁NO V A #0.15 @hey_nova", keywordLine(phrase, Sensitivity.HIGH))
    }

    @Test
    fun thresholdsAreOrderedLowNormalHigh() {
        assertTrue(thresholdFor(Sensitivity.LOW) > thresholdFor(Sensitivity.NORMAL))
        assertTrue(thresholdFor(Sensitivity.NORMAL) > thresholdFor(Sensitivity.HIGH))
    }

    @Test
    fun thresholdStartingValues() {
        assertEquals(0.35f, thresholdFor(Sensitivity.LOW))
        assertEquals(0.25f, thresholdFor(Sensitivity.NORMAL))
        assertEquals(0.15f, thresholdFor(Sensitivity.HIGH))
    }
}
