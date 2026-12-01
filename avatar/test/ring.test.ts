// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Ring, type ToneOut } from "../src/ring";

let tones: number[];
let out: ToneOut;

beforeEach(() => {
  vi.useFakeTimers();
  tones = [];
  out = { now: () => 10, tone: (_frequency, at) => tones.push(at) };
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("Ring", () => {
  it("beeps twice a second when there is no alarm media", async () => {
    const ring = new Ring(out, async () => []);
    ring.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(tones).toEqual([10, 10.25]);
    await vi.advanceTimersByTimeAsync(1000);
    expect(tones).toHaveLength(4);
    ring.stop();
    await vi.advanceTimersByTimeAsync(3000);
    expect(tones).toHaveLength(4);
  });

  it("skips beeps while paused and resumes after", async () => {
    const ring = new Ring(out, async () => []);
    ring.pause(true);
    ring.start();
    await vi.advanceTimersByTimeAsync(2000);
    expect(tones).toEqual([]);
    ring.pause(false);
    await vi.advanceTimersByTimeAsync(1000);
    expect(tones).toHaveLength(2);
    ring.stop();
  });

  it("ignores a media list that arrives after stop", async () => {
    let resolve: (files: string[]) => void = () => {};
    const ring = new Ring(out, () => new Promise((r) => (resolve = r)));
    ring.start();
    ring.stop();
    resolve([]);
    await vi.advanceTimersByTimeAsync(2000);
    expect(tones).toEqual([]);
    expect(ring.videoElement()).toBeNull();
  });

  it("shows the ring video only once it is playing", async () => {
    const played: HTMLMediaElement[] = [];
    vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (
      this: HTMLMediaElement,
    ) {
      played.push(this);
      return Promise.resolve();
    });
    const ring = new Ring(out, async () => ["/media/alarm.mp4"]);
    ring.start();
    await vi.advanceTimersByTimeAsync(0);
    const [video] = played;
    expect(video).toBeInstanceOf(HTMLVideoElement);
    // A transparent poster hides the Android WebView default play icon before the first frame.
    expect((video as HTMLVideoElement).poster).toMatch(/^data:image\/gif;base64,/);
    expect(ring.videoElement()).toBeNull();
    video?.dispatchEvent(new Event("playing"));
    expect(ring.videoElement()).toBe(video);
    ring.stop();
    expect(ring.videoElement()).toBeNull();
  });
});
