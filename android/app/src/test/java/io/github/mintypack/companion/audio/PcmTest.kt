package io.github.mintypack.companion.audio

import org.junit.Assert.assertArrayEquals
import org.junit.Test

class PcmTest {
    @Test
    fun pcm16IsLittleEndian() {
        val bytes = shortArrayOf(0x0102, -2, Short.MIN_VALUE).toPcm16Le()
        assertArrayEquals(byteArrayOf(0x02, 0x01, 0xFE.toByte(), 0xFF.toByte(), 0x00, 0x80.toByte()), bytes)
    }
}
