package io.github.mintypack.companion.audio

/** Sample rate of all tablet audio input: 16 kHz mono PCM16. */
const val SAMPLE_RATE = 16_000

/** Converts PCM16 samples to floats in [-1, 1), the input format of the sherpa-onnx engines. */
fun ShortArray.toFloatSamples(): FloatArray = FloatArray(size) { this[it] / 32_768f }

/** Encodes PCM16 samples as little-endian bytes, the wire format of utterance audio. */
fun ShortArray.toPcm16Le(): ByteArray {
    val bytes = ByteArray(size * 2)
    for (i in indices) {
        val sample = this[i].toInt()
        bytes[2 * i] = (sample and 0xFF).toByte()
        bytes[2 * i + 1] = (sample shr 8 and 0xFF).toByte()
    }
    return bytes
}
