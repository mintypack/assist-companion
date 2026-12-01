package io.github.mintypack.companion.audio

import java.nio.ByteBuffer
import java.nio.ByteOrder

private const val WAV_HEADER_BYTES = 44

/** A mono PCM16 WAV file holding [samples] at [sampleRate]. */
fun wavBytes(samples: ShortArray, sampleRate: Int): ByteArray {
    val dataBytes = samples.size * 2
    val buffer = ByteBuffer.allocate(WAV_HEADER_BYTES + dataBytes).order(ByteOrder.LITTLE_ENDIAN)
    buffer.put("RIFF".toByteArray(Charsets.US_ASCII))
    buffer.putInt(WAV_HEADER_BYTES - 8 + dataBytes)
    buffer.put("WAVE".toByteArray(Charsets.US_ASCII))
    buffer.put("fmt ".toByteArray(Charsets.US_ASCII))
    buffer.putInt(16) // size of the fmt chunk
    buffer.putShort(1) // PCM
    buffer.putShort(1) // mono
    buffer.putInt(sampleRate)
    buffer.putInt(sampleRate * 2) // bytes per second
    buffer.putShort(2) // bytes per sample frame
    buffer.putShort(16) // bits per sample
    buffer.put("data".toByteArray(Charsets.US_ASCII))
    buffer.putInt(dataBytes)
    for (sample in samples) buffer.putShort(sample)
    return buffer.array()
}
