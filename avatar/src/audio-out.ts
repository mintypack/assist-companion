export interface AudioOut {
  // Current time on the audio clock, in seconds.
  now(): number;
  // Plays mono PCM16 at the given audio clock time and returns its end time.
  schedule(pcm: Int16Array, sampleRate: number, at: number): number;
  stopAll(): void;
  // Seconds between scheduling a sample on the clock and hearing it.
  latency(): number;
  // Current output level, 0 to 1.
  level(): number;
}

// RMS of typical TTS speech stays under about 0.25, so this brings its peaks near 1.
const LEVEL_SCALE = 4;

export class WebAudioOut implements AudioOut {
  private readonly ctx = new AudioContext();
  private readonly gain: GainNode;
  private readonly analyser: AnalyserNode;
  private readonly samples: Float32Array<ArrayBuffer>;
  private readonly sources = new Set<AudioBufferSourceNode>();

  constructor() {
    this.gain = this.ctx.createGain();
    this.analyser = this.ctx.createAnalyser();
    this.analyser.fftSize = 1024;
    this.gain.connect(this.analyser);
    this.analyser.connect(this.ctx.destination);
    this.samples = new Float32Array(this.analyser.fftSize);
  }

  // Browsers keep an AudioContext suspended until a user gesture resumes it.
  resume(): Promise<void> {
    return this.ctx.resume();
  }

  now(): number {
    return this.ctx.currentTime;
  }

  schedule(pcm: Int16Array, sampleRate: number, at: number): number {
    const buffer = this.ctx.createBuffer(1, pcm.length, sampleRate);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) {
      channel[i] = (pcm[i] ?? 0) / 32768;
    }
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.gain);
    source.onended = () => {
      source.disconnect();
      this.sources.delete(source);
    };
    source.start(at);
    this.sources.add(source);
    return at + buffer.duration;
  }

  // Plays a sine tone straight to the speakers, past the level analyser so the mouth stays still.
  tone(frequency: number, at: number, duration: number, gain = 0.3): void {
    const oscillator = this.ctx.createOscillator();
    const envelope = this.ctx.createGain();
    oscillator.frequency.value = frequency;
    // Short ramps at both ends avoid clicks.
    envelope.gain.setValueAtTime(0, at);
    envelope.gain.linearRampToValueAtTime(gain, at + 0.01);
    envelope.gain.setValueAtTime(gain, at + duration - 0.01);
    envelope.gain.linearRampToValueAtTime(0, at + duration);
    oscillator.connect(envelope);
    envelope.connect(this.ctx.destination);
    oscillator.onended = () => {
      oscillator.disconnect();
      envelope.disconnect();
    };
    oscillator.start(at);
    oscillator.stop(at + duration);
  }

  latency(): number {
    const latency = this.ctx.outputLatency;
    return Number.isFinite(latency) ? latency : 0;
  }

  stopAll(): void {
    for (const source of this.sources) {
      source.stop();
    }
    this.sources.clear();
  }

  level(): number {
    this.analyser.getFloatTimeDomainData(this.samples);
    let sum = 0;
    for (const sample of this.samples) {
      sum += sample * sample;
    }
    const rms = Math.sqrt(sum / this.samples.length);
    return Math.min(1, rms * LEVEL_SCALE);
  }
}
