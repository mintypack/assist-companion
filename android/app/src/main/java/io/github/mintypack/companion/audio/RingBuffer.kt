package io.github.mintypack.companion.audio

/**
 * Keeps the most recent samples, dropping the oldest once full.
 * Holds the audio around the wake phrase so speech right after it is not lost.
 * Safe to write from the capture thread and drain from another.
 */
class RingBuffer(capacitySamples: Int = SAMPLE_RATE) {
    init {
        require(capacitySamples > 0) { "capacitySamples must be positive, was $capacitySamples" }
    }

    private val data = ShortArray(capacitySamples)
    private var start = 0
    private var size = 0

    @Synchronized
    fun write(samples: ShortArray) {
        // Only the last capacity samples of a large write can survive
        val skip = maxOf(0, samples.size - data.size)
        for (i in skip until samples.size) {
            val end = (start + size) % data.size
            data[end] = samples[i]
            if (size < data.size) {
                size++
            } else {
                start = (start + 1) % data.size
            }
        }
    }

    /** Returns the stored samples, oldest first, and leaves the buffer as it is. */
    @Synchronized
    fun snapshot(): ShortArray = ShortArray(size) { data[(start + it) % data.size] }

    /** Returns the stored samples, oldest first, and empties the buffer. */
    @Synchronized
    fun drain(): ShortArray {
        val out = snapshot()
        clear()
        return out
    }

    @Synchronized
    fun clear() {
        start = 0
        size = 0
    }
}
