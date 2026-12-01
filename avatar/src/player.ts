import type { AudioOut } from "./audio-out";
import type { Segment } from "./protocol";

export interface PlayerHooks {
  onStart(seg: Segment): void;
  onDrained(): void;
}

type Timer = ReturnType<typeof setTimeout>;
type SetTimer = (fn: () => void, ms: number) => Timer;
type ClearTimer = (timer: Timer) => void;

interface Entry {
  seg: Segment;
  started: boolean;
  ended: boolean;
}

// Delay before the first audio when nothing is queued, so it does not start mid-buffer.
const LEAD = 0.05;
const SECONDS_PER_CHAR = 0.055;
const MIN_SILENT = 1.2;
const MAX_SILENT = 8;

// Plays reply segments in order on the audio clock and fires each segment's cues
// when its audio starts.
export class SegmentPlayer {
  private entries: Entry[] = [];
  private current: Entry | null = null;
  // Audio clock time when everything scheduled so far has finished.
  private tail = 0;
  private timers = new Set<Timer>();
  // Bumped to cancel a pending drain, whose timer may re-arm under a new handle.
  private drainGeneration = 0;
  private isPlaying = false;

  constructor(
    private readonly out: AudioOut,
    private readonly hooks: PlayerHooks,
    // Wrapped so the browser timer functions are not called with the player as this.
    private readonly setTimer: SetTimer = (fn, ms) => setTimeout(fn, ms),
    private readonly clearTimer: ClearTimer = (timer) => clearTimeout(timer),
  ) {}

  get playing(): boolean {
    return this.isPlaying;
  }

  // Whether any segment is queued or playing, also one that has not started yet.
  get pending(): boolean {
    return this.entries.length > 0;
  }

  segment(seg: Segment): void {
    this.cancelDrain();
    const entry: Entry = { seg, started: false, ended: false };
    this.entries.push(entry);
    this.current = entry;
    if (!seg.audio) {
      const duration = seg.text === "" ? 0 : silentDuration(seg.text);
      this.begin(entry, Math.max(this.tail, this.out.now()));
      this.tail += duration;
    }
  }

  audio(data: ArrayBuffer): void {
    const entry = this.current;
    if (entry === null || !entry.seg.audio || data.byteLength === 0) return;
    const now = this.out.now();
    const at = this.tail > now ? this.tail : now + LEAD;
    // The server sends little-endian PCM16, which matches every platform the page runs on.
    this.tail = this.out.schedule(new Int16Array(data), entry.seg.sample_rate, at);
    if (!entry.started) this.begin(entry, at);
  }

  segmentEnd(id: number): void {
    // Ids restart per turn, so match the latest segment with this id that is still open.
    let entry: Entry | undefined;
    for (let i = this.entries.length - 1; i >= 0; i--) {
      const candidate = this.entries[i];
      if (candidate !== undefined && candidate.seg.id === id && !candidate.ended) {
        entry = candidate;
        break;
      }
    }
    if (entry === undefined) return;
    entry.ended = true;
    if (entry === this.current) this.current = null;
    // An audio segment whose synthesis produced no frames still shows its cues.
    if (!entry.started) this.begin(entry, Math.max(this.tail, this.out.now()));
    this.armDrain();
  }

  stop(): void {
    this.out.stopAll();
    for (const timer of this.timers) {
      this.clearTimer(timer);
    }
    this.timers.clear();
    this.cancelDrain();
    this.entries = [];
    this.current = null;
    this.tail = 0;
    this.isPlaying = false;
  }

  private begin(entry: Entry, at: number): void {
    entry.started = true;
    this.after(at, () => {
      this.isPlaying = true;
      this.hooks.onStart(entry.seg);
    });
    if (this.tail < at) this.tail = at;
  }

  private armDrain(): void {
    this.cancelDrain();
    if (this.entries.length === 0 || this.entries.some((e) => !e.ended)) return;
    const generation = this.drainGeneration;
    this.after(this.tail, () => {
      if (generation !== this.drainGeneration) return;
      this.entries = [];
      this.isPlaying = false;
      this.hooks.onDrained();
    });
  }

  private cancelDrain(): void {
    this.drainGeneration += 1;
  }

  // Runs fn once audio scheduled at the given clock time is audible, never before it.
  // The timer re-arms when the audio clock runs behind the wall clock.
  private after(at: number, fn: () => void): void {
    const target = at + this.out.latency();
    const ms = Math.max(0, Math.ceil((target - this.out.now()) * 1000));
    const timer = this.setTimer(() => {
      this.timers.delete(timer);
      if (this.out.now() < target) {
        this.after(at, fn);
        return;
      }
      fn();
    }, ms);
    this.timers.add(timer);
  }
}

function silentDuration(text: string): number {
  return Math.min(MAX_SILENT, Math.max(MIN_SILENT, text.length * SECONDS_PER_CHAR));
}
