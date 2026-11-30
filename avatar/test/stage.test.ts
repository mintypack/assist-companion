// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CharacterInfo, ServerMessage } from "../src/protocol";
import type { Renderer } from "../src/renderers/types";
import { Stage } from "../src/stage";
import type { DeviceSettings } from "../src/ui/settings";

const emotions: string[] = [];

vi.mock("../src/renderers/index", () => ({
  createRenderer: async (): Promise<Renderer> => ({
    load: async () => ({ width: 10, height: 20 }),
    setState: () => {},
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
});
