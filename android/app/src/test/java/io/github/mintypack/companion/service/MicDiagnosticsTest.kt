package io.github.mintypack.companion.service

import io.github.mintypack.companion.loop.MicMode
import org.junit.Assert.assertEquals
import org.junit.Test

class MicDiagnosticsTest {
    @Test
    fun levelLineShowsRmsAndPeak() {
        // A constant half-scale signal: RMS and peak 0.5, about -6 dBFS
        val samples = 16_000
        val half = 16_384.0
        val line = levelLine(MicMode.WAKE_ONLY, half * half * samples, samples, 16_384)
        assertEquals("mode=WAKE_ONLY wake input rms=0.5000 (-6.0 dBFS) peak=0.5000 (-6.0 dBFS)", line)
    }

    @Test
    fun levelLineWithoutWakeInput() {
        assertEquals("mode=PAUSED wake input: none", levelLine(MicMode.PAUSED, 0.0, 0, 0))
    }
}
