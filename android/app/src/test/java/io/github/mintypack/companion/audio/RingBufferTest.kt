package io.github.mintypack.companion.audio

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class RingBufferTest {
    private fun samples(vararg values: Int) = ShortArray(values.size) { values[it].toShort() }

    @Test
    fun drainReturnsWrittenSamplesInOrder() {
        val buffer = RingBuffer(5)
        buffer.write(samples(1, 2))
        buffer.write(samples(3))
        assertArrayEquals(samples(1, 2, 3), buffer.drain())
    }

    @Test
    fun snapshotKeepsTheSamples() {
        val buffer = RingBuffer(5)
        buffer.write(samples(1, 2, 3))
        assertArrayEquals(samples(1, 2, 3), buffer.snapshot())
        assertArrayEquals(samples(1, 2, 3), buffer.drain())
    }

    @Test
    fun keepsTheLastSamplesAfterOverflow() {
        val buffer = RingBuffer(4)
        buffer.write(samples(1, 2, 3))
        buffer.write(samples(4, 5, 6))
        assertArrayEquals(samples(3, 4, 5, 6), buffer.drain())
    }

    @Test
    fun keepsTheTailOfAWriteLargerThanCapacity() {
        val buffer = RingBuffer(3)
        buffer.write(samples(1, 2, 3, 4, 5))
        assertArrayEquals(samples(3, 4, 5), buffer.drain())
    }

    @Test
    fun orderIsPreservedAcrossWraparound() {
        val buffer = RingBuffer(4)
        buffer.write(samples(1, 2, 3))
        assertArrayEquals(samples(1, 2, 3), buffer.drain())
        buffer.write(samples(4, 5, 6))
        buffer.write(samples(7))
        assertArrayEquals(samples(4, 5, 6, 7), buffer.drain())
    }

    @Test
    fun drainEmptiesTheBuffer() {
        val buffer = RingBuffer(4)
        buffer.write(samples(1, 2))
        buffer.drain()
        assertEquals(0, buffer.drain().size)
    }

    @Test
    fun clearEmptiesTheBuffer() {
        val buffer = RingBuffer(4)
        buffer.write(samples(1, 2))
        buffer.clear()
        assertEquals(0, buffer.drain().size)
    }

    @Test
    fun defaultCapacityIsOneSecond() {
        val buffer = RingBuffer()
        buffer.write(ShortArray(SAMPLE_RATE + 10))
        assertEquals(SAMPLE_RATE, buffer.drain().size)
    }

    @Test
    fun rejectsANonPositiveCapacity() {
        assertThrows(IllegalArgumentException::class.java) { RingBuffer(0) }
    }
}
