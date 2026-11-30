const TARGET_RATE = 16000;

// Downsample mono audio to 16 kHz PCM16 by averaging each block of input samples.
export function downsampleTo16k(input: Float32Array, inputRate: number): Int16Array {
  const ratio = inputRate / TARGET_RATE;
  const length = Math.floor(input.length / ratio);
  const out = new Int16Array(length);
  for (let i = 0; i < length; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.max(start + 1, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) {
      sum += input[j] ?? 0;
    }
    const value = Math.min(1, Math.max(-1, sum / (end - start)));
    out[i] = Math.round(value * 32767);
  }
  return out;
}
