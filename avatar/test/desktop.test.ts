// @vitest-environment jsdom
import { afterAll, beforeAll, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import type { ClientMessage } from "../src/protocol";
import { DesktopPanel } from "../src/ui/desktop";

interface PendingMic {
  resolve(mic: { stop(): void }): void;
  stop: Mock<() => void>;
}

const starts: PendingMic[] = [];

vi.mock("../src/mic", () => ({
  micUnavailableReason: () => null,
  startMic: () =>
    new Promise((resolve) => {
      starts.push({ resolve, stop: vi.fn<() => void>() });
    }),
}));

class FakeResizeObserver {
  observe(): void {}
}

const sent: ClientMessage[] = [];
const levels: (number | null)[] = [];

function key(type: "keydown" | "keyup"): void {
  document.dispatchEvent(new KeyboardEvent(type, { code: "Space", bubbles: true }));
}

// Resolve the nth pending mic start with its own stop spy.
async function resolveStart(n: number): Promise<PendingMic> {
  const start = starts[n] as PendingMic;
  start.resolve({ stop: start.stop });
  await Promise.resolve();
  await Promise.resolve();
  return start;
}

// One panel for the file: its key listeners live on document and cannot be removed.
beforeAll(() => {
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  const panel = new DesktopPanel({
    frame: document.createElement("div"),
    settings: document.createElement("div"),
    send: (m) => sent.push(m),
    sendBinary: () => {},
    resumeAudio: () => {},
    onMicLevel: (l) => levels.push(l),
  });
  document.body.append(panel.element);
});

afterAll(() => {
  vi.unstubAllGlobals();
});

beforeEach(() => {
  starts.length = 0;
  sent.length = 0;
  levels.length = 0;
});

describe("DesktopPanel push-to-talk", () => {
  it("sends audio_start once the mic runs, and audio_end on release", async () => {
    key("keydown");
    expect(sent).toEqual([]);
    const mic = await resolveStart(0);
    expect(sent).toEqual([{ type: "audio_start", sample_rate: 16000 }]);
    key("keyup");
    expect(mic.stop).toHaveBeenCalledTimes(1);
    expect(sent.at(-1)).toEqual({ type: "audio_end" });
  });

  it("stops a mic whose press ended before it started", async () => {
    key("keydown");
    key("keyup");
    const mic = await resolveStart(0);
    expect(mic.stop).toHaveBeenCalledTimes(1);
    expect(sent).toEqual([]);
    expect(levels.at(-1)).toBeNull();
  });

  it("keeps only the mic of the latest press after a quick release and press", async () => {
    key("keydown");
    key("keyup");
    key("keydown");
    const first = await resolveStart(0);
    const second = await resolveStart(1);
    expect(first.stop).toHaveBeenCalledTimes(1);
    expect(second.stop).not.toHaveBeenCalled();
    expect(sent).toEqual([{ type: "audio_start", sample_rate: 16000 }]);
    key("keyup");
    expect(second.stop).toHaveBeenCalledTimes(1);
  });

  it("releases on window blur", async () => {
    key("keydown");
    const mic = await resolveStart(0);
    window.dispatchEvent(new Event("blur"));
    expect(mic.stop).toHaveBeenCalledTimes(1);
    expect(sent.at(-1)).toEqual({ type: "audio_end" });
  });
});
