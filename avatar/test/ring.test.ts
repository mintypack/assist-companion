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

describe("Ring in quiet mode", () => {
  let heard: number[];
  let quietOut: ToneOut;

  beforeEach(() => {
    heard = [];
    quietOut = { now: () => 10, tone: (frequency) => heard.push(frequency) };
  });

  it("chimes once when quiet and does not beep", async () => {
    const ring = new Ring(quietOut, async () => []);
    ring.setQuiet(true);
    ring.start(true);
    await vi.advanceTimersByTimeAsync(3000);
    expect(heard).toEqual([784, 523]);
    ring.stop();
  });

  it("quiet start without chime is silent", async () => {
    const ring = new Ring(quietOut, async () => []);
    ring.setQuiet(true);
    ring.start(false);
    await vi.advanceTimersByTimeAsync(3000);
    expect(heard).toEqual([]);
    ring.stop();
  });

  it("leaving quiet while running starts the beep", async () => {
    const ring = new Ring(quietOut, async () => []);
    ring.setQuiet(true);
    ring.start(false);
    await vi.advanceTimersByTimeAsync(0);
    ring.setQuiet(false);
    await vi.advanceTimersByTimeAsync(0);
    expect(heard).toEqual([880, 880]);
    ring.stop();
  });

  it("entering quiet while running stops the beep without a chime", async () => {
    const ring = new Ring(quietOut, async () => []);
    ring.start(true);
    await vi.advanceTimersByTimeAsync(0);
    expect(heard).toEqual([880, 880]);
    ring.setQuiet(true);
    await vi.advanceTimersByTimeAsync(3000);
    expect(heard).toEqual([880, 880]);
    ring.stop();
  });

  it("quiet media starts muted and unmutes when quiet ends", async () => {
    const played: HTMLMediaElement[] = [];
    vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (
      this: HTMLMediaElement,
    ) {
      played.push(this);
      return Promise.resolve();
    });
    const ring = new Ring(quietOut, async () => ["/media/alarm.mp4"]);
    ring.setQuiet(true);
    ring.start(true);
    await vi.advanceTimersByTimeAsync(0);
    const [video] = played;
    expect(video?.muted).toBe(true);
    ring.setQuiet(false);
    expect(video?.muted).toBe(false);
    ring.stop();
  });

  it("failing media stays silent while quiet", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(() =>
      Promise.reject(new Error("blocked")),
    );
    const ring = new Ring(quietOut, async () => ["/media/alarm.mp4"]);
    ring.setQuiet(true);
    ring.start(false);
    await vi.advanceTimersByTimeAsync(3000);
    expect(heard).toEqual([]);
    ring.stop();
  });
});
