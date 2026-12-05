// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CharacterInfo, ServerMessage } from "../src/protocol";
import type { Renderer } from "../src/renderers/types";
import { Ring } from "../src/ring";
import { Stage } from "../src/stage";
import type { DeviceSettings } from "../src/ui/settings";

const emotions: string[] = [];
const states: string[] = [];

vi.mock("../src/renderers/index", () => ({
  createRenderer: async (): Promise<Renderer> => ({
    load: async () => ({ width: 10, height: 20 }),
    setState: (s: string) => states.push(s),
    setEmotion: (e: string) => emotions.push(e),
    setMouth: () => {},
    setFrame: () => {},
    destroy: () => {},
  }),
}));

// Just enough of the Web Audio API for WebAudioOut; the clock follows the (fake) wall clock.
class FakeAudioContext {
  destination = {};
  outputLatency = 0;
  get currentTime(): number {
    return Date.now() / 1000;
  }
  createGain() {
    return { connect: () => {} };
  }
  createAnalyser() {
    return { fftSize: 0, connect: () => {}, getFloatTimeDomainData: () => {} };
  }
  resume() {
    return Promise.resolve();
  }
}

class FakeResizeObserver {
  observe(): void {}
}

const info: CharacterInfo = {
  id: "nova",
  name: "Nova",
  emotions: ["joy"],
  wake: [],
  avatar: {
    kind: "sprites",
    sheet: "nova.json",
    framing: { landscape: "full", portrait: "full", knees: 0.8, bust: 0.55 },
  },
};

const settings: DeviceSettings = {
  device: "Desk",
  framing: { landscape: "full", portrait: "full" },
  cardTimeout: 5,
  theme: "auto",
};

const CARD: ServerMessage = {
  type: "card",
  id: "c1",
  card_type: "table",
  title: "Today",
  subtitle: null,
  text: "plain",
  data: { columns: ["A"], rows: [["1"]] },
};

let host: HTMLElement;
let stage: Stage;

function shownCard(): Element | null {
  return host.querySelector(".card:not(.leaving)");
}

function caption(): string {
  return host.querySelector(".caption")?.textContent ?? "";
}

// Play one silent segment that reveals the card, through to the end of the turn.
async function speakWithCard(): Promise<void> {
  stage.handle({ type: "state", state: "thinking" });
  stage.handle(CARD);
  stage.handle({
    type: "segment",
    id: 1,
    text: "Here it is.",
    emotion: "joy",
    cards: ["c1"],
    sample_rate: 24000,
    audio: false,
  });
  await vi.advanceTimersByTimeAsync(10);
}

beforeEach(async () => {
  vi.useFakeTimers();
  vi.setSystemTime(1_000_000);
  vi.stubGlobal("AudioContext", FakeAudioContext);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  emotions.length = 0;
  states.length = 0;
  host = document.createElement("div");
  document.body.append(host);
  stage = new Stage(host, info, settings);
  // Let the renderer load.
  await vi.advanceTimersByTimeAsync(0);
});

afterEach(() => {
  host.remove();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("Stage turn boundaries", () => {
  it("shows the caption and card when the segment starts", async () => {
    await speakWithCard();
    expect(caption()).toBe("Here it is.");
    expect(shownCard()).not.toBeNull();
    expect(emotions.at(-1)).toBe("joy");
  });

  it("clears cards and captions and resets the emotion on a new turn", async () => {
    await speakWithCard();
    stage.handle({ type: "state", state: "idle" });
    stage.handle({ type: "state", state: "listening" });
    await vi.advanceTimersByTimeAsync(200);
    expect(shownCard()).toBeNull();
    expect(caption()).toBe("");
    expect(emotions.at(-1)).toBe("neutral");
  });

  it("does not treat thinking after working as a new turn", async () => {
    await speakWithCard();
    stage.handle({ type: "state", state: "working" });
    stage.handle({ type: "state", state: "thinking" });
    expect(shownCard()).not.toBeNull();
  });

  it("starts the card timeout and resets the emotion on stop", async () => {
    await speakWithCard();
    stage.handle({ type: "stop" });
    stage.handle({ type: "state", state: "idle" });
    expect(emotions.at(-1)).toBe("neutral");
    await vi.advanceTimersByTimeAsync(4900);
    expect(shownCard()).not.toBeNull();
    await vi.advanceTimersByTimeAsync(100);
    expect(shownCard()).toBeNull();
  });

  it("leaves a finished card's timeout alone on a stop with nothing playing", async () => {
    await speakWithCard();
    stage.handle({ type: "segment_end", id: 1 });
    stage.handle({ type: "state", state: "idle" });
    // The silent segment drains after 1.2 s, which starts the 5 s card timeout.
    await vi.advanceTimersByTimeAsync(2000);
    stage.handle({ type: "stop" });
    await vi.advanceTimersByTimeAsync(4000);
    expect(shownCard()).not.toBeNull();
    await vi.advanceTimersByTimeAsync(300);
    expect(shownCard()).toBeNull();
  });

  it("resets a turn cut off by a dropped socket", async () => {
    await speakWithCard();
    expect(states.at(-1)).toBe("speaking");
    stage.disconnected();
    expect(states.at(-1)).toBe("idle");
    expect(emotions.at(-1)).toBe("neutral");
    await vi.advanceTimersByTimeAsync(200);
    expect(caption()).toBe("");
    // The reconnect idle and the next turn start cleanly.
    stage.handle({ type: "state", state: "idle" });
    stage.handle({ type: "state", state: "listening" });
    expect(states.at(-1)).toBe("listening");
    expect(shownCard()).toBeNull();
  });

  it("starts the card timeout when the socket drops mid-reply", async () => {
    await speakWithCard();
    stage.disconnected();
    await vi.advanceTimersByTimeAsync(4900);
    expect(shownCard()).not.toBeNull();
    await vi.advanceTimersByTimeAsync(100);
    expect(shownCard()).toBeNull();
  });
});

describe("Stage playback events", () => {
  function segment(id: number, text: string): ServerMessage {
    return {
      type: "segment",
      id,
      text,
      emotion: "joy",
      cards: [],
      sample_rate: 24000,
      audio: false,
    };
  }

  it("reports started for each segment and drained once for a gapless two-segment turn", async () => {
    const events: string[] = [];
    stage.onPlayback((e) => events.push(e));
    stage.handle({ type: "state", state: "thinking" });
    stage.handle(segment(1, "One."));
    stage.handle(segment(2, "Two."));
    stage.handle({ type: "segment_end", id: 1 });
    stage.handle({ type: "segment_end", id: 2 });
    await vi.advanceTimersByTimeAsync(5000);
    expect(events).toEqual(["started", "started", "drained"]);
  });

  it("reports started again when a segment arrives after the player drained", async () => {
    const events: string[] = [];
    stage.onPlayback((e) => events.push(e));
    stage.handle({ type: "state", state: "thinking" });
    stage.handle(segment(1, "One."));
    stage.handle({ type: "segment_end", id: 1 });
    await vi.advanceTimersByTimeAsync(5000);
    stage.handle(segment(2, "Two."));
    stage.handle({ type: "segment_end", id: 2 });
    await vi.advanceTimersByTimeAsync(5000);
    expect(events).toEqual(["started", "drained", "started", "drained"]);
  });

  it("reports drained when a stop cuts playback off", async () => {
    const events: string[] = [];
    stage.onPlayback((e) => events.push(e));
    stage.handle({ type: "state", state: "thinking" });
    stage.handle(segment(1, "One."));
    await vi.advanceTimersByTimeAsync(10);
    stage.handle({ type: "stop" });
    expect(events).toEqual(["started", "drained"]);
  });
});

describe("Stage interrupt", () => {
  const segment: ServerMessage = {
    type: "segment",
    id: 1,
    text: "One.",
    emotion: "joy",
    cards: [],
    sample_rate: 24000,
    audio: false,
  };

  it("stops playback and reports drained when the server is idle but audio plays", async () => {
    const events: string[] = [];
    stage.onPlayback((e) => events.push(e));
    stage.handle({ type: "state", state: "thinking" });
    stage.handle(segment);
    await vi.advanceTimersByTimeAsync(10);
    stage.handle({ type: "state", state: "idle" });
    expect(stage.interrupt()).toBe(true);
    expect(events).toEqual(["started", "drained"]);
  });

  it("does nothing when idle with nothing playing", () => {
    const events: string[] = [];
    stage.onPlayback((e) => events.push(e));
    expect(stage.interrupt()).toBe(false);
    expect(events).toEqual([]);
  });

  it("closes the follow-up window: idle with a mic level shown", () => {
    const events: string[] = [];
    stage.onPlayback((e) => events.push(e));
    stage.setMicLevel(0.4);
    const bars = host.querySelector(".bars");
    expect(bars?.classList.contains("on")).toBe(true);
    expect(stage.interrupt()).toBe(true);
    expect(bars?.classList.contains("on")).toBe(false);
    expect(events).toEqual([]);
    // A second tap has nothing left to close
    expect(stage.interrupt()).toBe(false);
  });

  it("interrupts while the server is thinking", () => {
    stage.handle({ type: "state", state: "thinking" });
    expect(stage.interrupt()).toBe(true);
  });
});

describe("Stage errors", () => {
  it("shows an error in the caption area for about four seconds", async () => {
    stage.handle({ type: "error", message: "Speech to text failed: HTTP 500" });
    const line = host.querySelector(".caption");
    expect(caption()).toBe("Speech to text failed: HTTP 500");
    expect(line?.classList.contains("error")).toBe(true);
    expect(line?.classList.contains("visible")).toBe(true);
    await vi.advanceTimersByTimeAsync(3900);
    expect(line?.classList.contains("visible")).toBe(true);
    await vi.advanceTimersByTimeAsync(400);
    expect(caption()).toBe("");
    expect(line?.classList.contains("error")).toBe(false);
  });

  it("lets the next caption replace an error", async () => {
    stage.handle({ type: "error", message: "boom" });
    await speakWithCard();
    await vi.advanceTimersByTimeAsync(200);
    expect(caption()).toBe("Here it is.");
    expect(host.querySelector(".caption")?.classList.contains("error")).toBe(false);
    await vi.advanceTimersByTimeAsync(5000);
    expect(caption()).toBe("Here it is.");
  });
});

describe("Stage notices", () => {
  it("shows a setup notice calmly, not as an error, for about eight seconds", async () => {
    stage.handle({ type: "notice", message: "Voice input is not set up yet." });
    const line = host.querySelector(".caption");
    expect(caption()).toBe("Voice input is not set up yet.");
    expect(line?.classList.contains("notice")).toBe(true);
    expect(line?.classList.contains("error")).toBe(false);
    await vi.advanceTimersByTimeAsync(7900);
    expect(line?.classList.contains("visible")).toBe(true);
    await vi.advanceTimersByTimeAsync(400);
    expect(caption()).toBe("");
    expect(line?.classList.contains("notice")).toBe(false);
  });
});

describe("Stage reminders", () => {
  it("routes reminders to the board, ignores alarm, and sends Done", async () => {
    // The ring's media list never arrives, so it stays silent.
    vi.stubGlobal("fetch", () => new Promise(() => {}));
    const sent: unknown[] = [];
    host.replaceChildren();
    stage = new Stage(host, info, settings, { send: (m) => sent.push(m) });
    const now = new Date(Date.now()).toISOString();
    stage.handle({
      type: "reminders",
      now,
      items: [
        {
          id: "t1",
          kind: "timer",
          text: "Tea",
          due: new Date(Date.now() + 65_000).toISOString(),
          repeat: null,
          important: true,
          status: "pending",
          created: now,
          delivering: false,
        },
        {
          id: "t2",
          kind: "timer",
          text: "Stove",
          due: now,
          repeat: null,
          important: true,
          status: "ringing",
          created: now,
          delivering: false,
        },
      ],
    });
    stage.handle({ type: "alarm", id: "t2" });
    await vi.advanceTimersByTimeAsync(2000);
    expect(host.querySelector(".timer-time")?.textContent).toBe("1:03");
    (host.querySelector(".alarm-done") as HTMLButtonElement).click();
    expect(sent).toEqual([{ type: "reminder_action", id: "t2", action: "done" }]);
  });

  it("keeps the ring paused while the mic listens", () => {
    const pauses: boolean[] = [];
    vi.spyOn(Ring.prototype, "pause").mockImplementation((paused: boolean) => {
      pauses.push(paused);
    });
    stage.setMicLevel(0.3);
    stage.setMicLevel(0.5);
    stage.setMicLevel(null);
    expect(pauses).toEqual([true, false]);
  });

  it("routes media to the music widget, shrinks it while busy, and hides it on disconnect", () => {
    const music = () => host.querySelector<HTMLElement>(".music");
    const shown = () => host.querySelector(".music-view.shown")?.classList.contains("music-card");
    stage.handle({
      type: "media",
      state: "playing",
      entity: "media_player.den",
      title: "Song",
      artist: null,
      album: null,
      art: null,
      duration: null,
      position: null,
      position_at: null,
      volume: null,
      source: null,
      can: { pause: true, next: true, previous: true, volume: true },
    });
    expect(music()?.hidden).toBe(false);
    expect(shown()).toBe(true);
    stage.handle({ type: "state", state: "thinking" });
    expect(shown()).toBe(false);
    stage.handle({ type: "state", state: "idle" });
    stage.setMicLevel(0.3);
    vi.advanceTimersByTime(3_000);
    expect(shown()).toBe(false);
    stage.setMicLevel(null);
    vi.advanceTimersByTime(3_000);
    expect(shown()).toBe(true);
    stage.disconnected();
    expect(music()?.hidden).toBe(true);
  });
});

describe("Stage ring pause", () => {
  const segment = (id: number): ServerMessage => ({
    type: "segment",
    id,
    text: "Tea timer is done.",
    emotion: "neutral",
    cards: [],
    sample_rate: 24000,
    audio: false,
  });

  it("pauses the ring while a segment plays and resumes on drain and stop", async () => {
    const pause = vi.spyOn(Ring.prototype, "pause");
    stage.handle({ type: "state", state: "thinking" });
    stage.handle(segment(1));
    stage.handle({ type: "segment_end", id: 1 });
    stage.handle({ type: "state", state: "idle" });
    await vi.advanceTimersByTimeAsync(10);
    expect(pause.mock.calls).toEqual([[true]]);
    await vi.advanceTimersByTimeAsync(5000);
    expect(pause.mock.calls).toEqual([[true], [false]]);
    stage.handle(segment(2));
    await vi.advanceTimersByTimeAsync(10);
    stage.handle({ type: "stop" });
    expect(pause.mock.calls).toEqual([[true], [false], [true], [false]]);
    pause.mockRestore();
  });

  it("pauses the ring while the owner talks and the turn runs, resumes when idle", async () => {
    const pause = vi.spyOn(Ring.prototype, "pause");
    stage.handle({ type: "state", state: "listening" });
    expect(pause.mock.calls).toEqual([[true]]);
    stage.handle({ type: "state", state: "thinking" });
    stage.handle({ type: "state", state: "working" });
    stage.handle({ type: "state", state: "thinking" });
    expect(pause.mock.calls).toEqual([[true]]);
    stage.handle({ type: "state", state: "idle" });
    expect(pause.mock.calls).toEqual([[true], [false]]);
    stage.handle({ type: "state", state: "listening" });
    stage.disconnected();
    expect(pause.mock.calls).toEqual([[true], [false], [true], [false]]);
    pause.mockRestore();
  });
});

describe("Stage look overlay", () => {
  const look = () => host.querySelector(".look") as HTMLElement;
  const started = { kind: "state", id: "l1", camera: "front", countdownS: 3, switchMs: 0 } as const;

  it("counts down on look_state and clears on look_end", () => {
    stage.lookEvent(started);
    expect(look().hidden).toBe(false);
    expect(look().querySelector(".look-count")?.textContent).toBe("3");
    stage.lookEvent({ kind: "end", id: "l1" });
    expect(look().hidden).toBe(true);
  });

  it("keeps the look on idle, since the app ends it", () => {
    stage.lookEvent(started);
    stage.handle({ type: "state", state: "idle" });
    expect(look().hidden).toBe(false);
  });

  it("cancels the look in the app on disconnect", () => {
    host.replaceChildren();
    const cancelled: string[] = [];
    stage = new Stage(host, info, settings, {
      look: { rect: () => {}, switch: () => {}, cancel: (id) => cancelled.push(id) },
    });
    stage.lookEvent(started);
    stage.disconnected();
    expect(cancelled).toEqual(["l1"]);
    expect(look().hidden).toBe(true);
  });

  it("sends look controls through the stage options", () => {
    host.replaceChildren();
    const switched: string[] = [];
    stage = new Stage(host, info, settings, {
      look: { rect: () => {}, switch: (id) => switched.push(id), cancel: () => {} },
    });
    stage.lookEvent({ ...started, switchMs: 5000 });
    (look().querySelector(".look-switch") as HTMLButtonElement).click();
    expect(switched).toEqual(["l1"]);
  });
});
