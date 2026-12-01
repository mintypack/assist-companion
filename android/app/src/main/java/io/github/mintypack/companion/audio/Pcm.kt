package io.github.mintypack.companion.audio

/** Sample rate of all tablet audio input: 16 kHz mono PCM16. */
const val SAMPLE_RATE = 16_000

/** Converts PCM16 samples to floats in [-1, 1), the input format of the sherpa-onnx engines. */
fun ShortArray.toFloatSamples(): FloatArray = FloatArray(size) { this[it] / 32_768f }
