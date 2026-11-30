import workletUrl from "./mic-worklet.ts?worker&url";
import { downsampleTo16k } from "./resample";

// Seconds of audio per PCM batch sent to the server.
const BATCH_SECONDS = 0.1;
// Speech RMS rarely passes about 0.3, so this spreads it over the 0 to 1 range.
const LEVEL_SCALE = 3;

export function micUnavailableReason(): string | null {
  if (!window.isSecureContext) {
    return "The microphone needs localhost or HTTPS. Open this page through an SSH tunnel (ssh -L 8765:localhost:8765 <nas>) or use the text box.";
  }
  return null;
}

// Capture the mic and deliver 16 kHz PCM16 in batches of about 100 ms, plus a level per block.
// stop() sends what is left as a last batch.
export async function startMic(
  onPcm: (pcm: Int16Array) => void,
  onLevel: (level: number) => void,
): Promise<{ stop(): void }> {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
  });
  const ctx = new AudioContext();
  try {
    // A context created outside a gesture can start suspended.
    await ctx.resume();
    await ctx.audioWorklet.addModule(workletUrl);
  } catch (error) {
    for (const track of stream.getTracks()) track.stop();
    void ctx.close();
    throw error;
  }
  const source = ctx.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(ctx, "mic-capture", { numberOfOutputs: 0 });
  const batchLength = Math.round(ctx.sampleRate * BATCH_SECONDS);
  let pending: Float32Array[] = [];
  let pendingLength = 0;

  const flush = () => {
    if (pendingLength === 0) return;
    const samples = new Float32Array(pendingLength);
    let offset = 0;
    for (const block of pending) {
      samples.set(block, offset);
      offset += block.length;
    }
    const pcm = downsampleTo16k(samples, ctx.sampleRate);
    // Keep the samples past the last whole output block for the next batch.
    const used = Math.floor((pcm.length * ctx.sampleRate) / 16000);
    const rest = samples.subarray(used);
    pending = rest.length > 0 ? [rest] : [];
    pendingLength = rest.length;
    if (pcm.length > 0) onPcm(pcm);
  };

  node.port.onmessage = (event: MessageEvent<Float32Array>) => {
    const block = event.data;
    pending.push(block);
    pendingLength += block.length;
    let sum = 0;
    for (const sample of block) sum += sample * sample;
    onLevel(Math.min(1, Math.sqrt(sum / block.length) * LEVEL_SCALE));
    if (pendingLength >= batchLength) flush();
  };
  source.connect(node);

  return {
    stop() {
      node.port.onmessage = null;
      flush();
      source.disconnect();
      for (const track of stream.getTracks()) track.stop();
      void ctx.close();
    },
  };
}
