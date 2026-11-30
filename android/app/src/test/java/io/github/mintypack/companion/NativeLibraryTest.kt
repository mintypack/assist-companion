package io.github.mintypack.companion

import com.k2fsa.sherpa.onnx.KeywordSpotterConfig
import org.junit.Assert.assertEquals
import org.junit.Test

class NativeLibraryTest {
    @Test
    fun sherpaKotlinApiIsOnTheClasspath() {
        assertEquals("keywords.txt", KeywordSpotterConfig().keywordsFile)
    }
}
