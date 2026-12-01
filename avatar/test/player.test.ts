import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AudioOut } from "../src/audio-out";
import { SegmentPlayer } from "../src/player";
import type { Segment } from "../src/protocol";

interface Scheduled {
  samples: number;
  sampleRate: number;
  at: number;
}

class FakeAudioOut implements AudioOut {
  scheduled: Scheduled[] = [];
  stopAllCalls = 0;
  // Seconds the audio clock runs behind the wall clock.
  lag = 0;

  now(): number {
    return Date.now() / 1000 - this.lag;
  }

  latency(): number {
    return 0;
  }

  schedule(pcm: Int16Array, sampleRate: number, at: number): number {
    this.scheduled.push({ samples: pcm.length, sampleRate, at });
    return at + pcm.length / sampleRate;
  }

  stopAll(): void {
    this.stopAllCalls += 1;
  }

  level(): number {
    return 0;
  }
}

function seg(id: number, text = "Hello there.", audio = true): Segment {
  return { type: "segment", id, text, emotion: "neutral", cards: [], sample_rate: 24000, audio };
}

// PCM16 buffer of the given duration at 24000 Hz.
function pcm(seconds: number): ArrayBuffer {
  return new ArrayBuffer(Math.round(seconds * 24000) * 2);
}

function setup() {
  const out = new FakeAudioOut();
  const started: { id: number; at: number }[] = [];
  const drained: number[] = [];
  const player = new SegmentPlayer(out, {
    onStart: (s) => started.push({ id: s.id, at: out.now() }),
    onDrained: () => drained.push(out.now()),
  });
  return { out, player, started, drained };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(0);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("SegmentPlayer", () => {
  it("starts the first segment after the lead, not on arrival", () => {
    const { out, player, started } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    expect(out.scheduled[0]?.at).toBeCloseTo(0.05);
    expect(started).toEqual([]);
    expect(player.playing).toBe(false);
    vi.advanceTimersByTime(50);
    expect(started.map((s) => s.id)).toEqual([1]);
    expect(player.playing).toBe(true);
  });

  it("is pending from a segment's arrival until it drains or stops", () => {
    const { player } = setup();
    expect(player.pending).toBe(false);
    player.segment(seg(1));
    expect(player.pending).toBe(true);
    player.audio(pcm(0.5));
    player.segmentEnd(1);
    vi.advanceTimersByTime(549);
    expect(player.pending).toBe(true);
    vi.advanceTimersByTime(1);
    expect(player.pending).toBe(false);
    player.segment(seg(2));
    player.stop();
    expect(player.pending).toBe(false);
  });

  it("starts segment 2 only after segment 1's audio ends, even when it arrives early", () => {
    const { player, started } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    player.segmentEnd(1);
    player.segment(seg(2));
    player.audio(pcm(0.5));
    player.segmentEnd(2);
    vi.advanceTimersByTime(1049);
    expect(started.map((s) => s.id)).toEqual([1]);
    vi.advanceTimersByTime(1);
    expect(started.map((s) => s.id)).toEqual([1, 2]);
    expect(started[1]?.at).toBeCloseTo(1.05);
  });

  it("schedules chunk 2 of a segment at chunk 1's end time", () => {
    const { out, player } = setup();
    player.segment(seg(1));
    player.audio(pcm(0.5));
    vi.advanceTimersByTime(200);
    player.audio(pcm(0.5));
    expect(out.scheduled[1]?.at).toBeCloseTo(0.55);
    expect(out.scheduled[1]?.sampleRate).toBe(24000);
  });

  it("adds the lead again when audio arrives after the queue ran dry", () => {
    const { out, player } = setup();
    player.segment(seg(1));
    player.audio(pcm(0.5));
    vi.advanceTimersByTime(1000);
    player.audio(pcm(0.5));
    expect(out.scheduled[1]?.at).toBeCloseTo(1.05);
  });

  it("times an audio-less segment from its text length", () => {
    const { player, started, drained } = setup();
    player.segment(seg(1, "x".repeat(40), false));
    player.segmentEnd(1);
    player.segment(seg(2, "short", false));
    player.segmentEnd(2);
    vi.advanceTimersByTime(0);
    expect(started.map((s) => s.id)).toEqual([1]);
    vi.advanceTimersByTime(5000);
    expect(started[1]?.at).toBeCloseTo(2.2);
    expect(drained).toHaveLength(1);
    expect(drained[0]).toBeCloseTo(3.4);
  });

  it("starts an audio-less segment after the previous audio ends", () => {
    const { player, started } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    player.segmentEnd(1);
    player.segment(seg(2, "Caption only.", false));
    player.segmentEnd(2);
    vi.advanceTimersByTime(2000);
    expect(started[1]?.at).toBeCloseTo(1.05);
  });

  it("starts and ends an empty audio-less segment immediately", () => {
    const { player, started, drained } = setup();
    player.segment(seg(1, "", false));
    player.segmentEnd(1);
    vi.advanceTimersByTime(0);
    expect(started.map((s) => s.id)).toEqual([1]);
    expect(drained).toEqual([0]);
  });

  it("drops everything on stop and ignores binary until the next segment", () => {
    const { out, player, started, drained } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    player.segment(seg(2));
    player.audio(pcm(1));
    vi.advanceTimersByTime(100);
    player.stop();
    expect(out.stopAllCalls).toBe(1);
    expect(player.playing).toBe(false);
    player.audio(pcm(1));
    expect(out.scheduled).toHaveLength(2);
    vi.advanceTimersByTime(5000);
    expect(started.map((s) => s.id)).toEqual([1]);
    expect(drained).toEqual([]);

    player.segment(seg(3));
    player.audio(pcm(0.5));
    expect(out.scheduled).toHaveLength(3);
    expect(out.scheduled[2]?.at).toBeCloseTo(5.15);
  });

  it("ignores binary data before any segment", () => {
    const { out, player } = setup();
    player.audio(pcm(1));
    expect(out.scheduled).toEqual([]);
  });

  it("fires onDrained once, after the last end and segment_end", () => {
    const { player, drained } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    player.segmentEnd(1);
    player.segment(seg(2));
    player.audio(pcm(1));
    vi.advanceTimersByTime(3000);
    expect(drained).toEqual([]);
    expect(player.playing).toBe(true);
    player.segmentEnd(2);
    vi.advanceTimersByTime(0);
    expect(drained).toEqual([3]);
    expect(player.playing).toBe(false);
    vi.advanceTimersByTime(5000);
    expect(drained).toHaveLength(1);
  });

  it("waits for audio to finish before draining", () => {
    const { player, drained } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    player.segmentEnd(1);
    vi.advanceTimersByTime(1049);
    expect(drained).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(drained).toHaveLength(1);
    expect(drained[0]).toBeCloseTo(1.05);
  });

  it("starts a new cycle after a drain", () => {
    const { player, started, drained } = setup();
    player.segment(seg(1));
    player.audio(pcm(0.5));
    player.segmentEnd(1);
    vi.advanceTimersByTime(1000);
    expect(drained).toHaveLength(1);
    player.segment(seg(1));
    player.audio(pcm(0.5));
    player.segmentEnd(1);
    vi.advanceTimersByTime(1000);
    expect(started).toHaveLength(2);
    expect(drained).toHaveLength(2);
  });

  it("starts an audio segment that got no frames at its segment_end", () => {
    const { player, started, drained } = setup();
    player.segment(seg(1));
    player.segmentEnd(1);
    vi.advanceTimersByTime(0);
    expect(started.map((s) => s.id)).toEqual([1]);
    expect(drained).toHaveLength(1);
  });

  it("matches segment_end to the open segment when ids repeat across turns", () => {
    const { player, started, drained } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    player.segmentEnd(1);
    vi.advanceTimersByTime(100);
    player.segment(seg(1));
    player.audio(pcm(0.5));
    player.segmentEnd(1);
    vi.advanceTimersByTime(3000);
    expect(started.map((s) => s.id)).toEqual([1, 1]);
    expect(started[1]?.at).toBeCloseTo(1.05);
    expect(drained).toHaveLength(1);
    expect(drained[0]).toBeCloseTo(1.55);
    expect(player.playing).toBe(false);
  });

  it("holds cues until the audio clock reaches their time", () => {
    const { out, player, started } = setup();
    player.segment(seg(1));
    player.audio(pcm(1));
    out.lag = 0.5;
    vi.advanceTimersByTime(300);
    expect(started).toEqual([]);
    out.lag = 0;
    vi.advanceTimersByTime(300);
    expect(started.map((s) => s.id)).toEqual([1]);
  });

  it("ignores binary after a segment's segment_end", () => {
    const { out, player } = setup();
    player.segment(seg(1));
    player.segmentEnd(1);
    player.audio(pcm(1));
    expect(out.scheduled).toEqual([]);
  });

  it("ignores binary while the current segment has no audio", () => {
    const { out, player } = setup();
    player.segment(seg(1, "Caption only.", false));
    player.audio(pcm(1));
    expect(out.scheduled).toEqual([]);
  });

  it("calls the global timer functions unbound, as browsers require", () => {
    const realSet = setTimeout;
    const realClear = clearTimeout;
    // Browsers throw "Illegal invocation" when setTimeout runs with another object as this.
    vi.stubGlobal("setTimeout", function (this: unknown, fn: () => void, ms: number) {
      if (this !== undefined && this !== globalThis) throw new TypeError("Illegal invocation");
      return realSet(fn, ms);
    });
    vi.stubGlobal("clearTimeout", function (this: unknown, timer: ReturnType<typeof setTimeout>) {
      if (this !== undefined && this !== globalThis) throw new TypeError("Illegal invocation");
      realClear(timer);
    });
    try {
      const { player, started } = setup();
      player.segment(seg(1, "Hello there.", false));
      vi.advanceTimersByTime(0);
      expect(started.map((s) => s.id)).toEqual([1]);
      player.stop();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
