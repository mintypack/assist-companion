// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { BridgeTransport, findBridge, type LookPhoto, type TabletSettings } from "../src/bridge";
import type { ServerMessage } from "../src/protocol";
import type { SocketStatus } from "../src/socket";

const TABLET: TabletSettings = {
  backendUrl: "http://nas:8000",
  token: "t",
  followUpSeconds: 8,
  listenWhileTalking: false,
  sensitivity: "normal",
  screenOffMinutes: null,
  kiosk: false,
  wakeChime: true,
  camera: false,
  cameraPermission: "unasked",
};

interface Receiver {
  receive(json: string): void;
}

function setup() {
  const posted: Record<string, unknown>[] = [];
  const messages: ServerMessage[] = [];
  const binaries: ArrayBuffer[] = [];
  const statuses: SocketStatus[] = [];
  const settings: TabletSettings[] = [];
  const levels: (number | null)[] = [];
  const looks: { id: string; photos: LookPhoto[] }[] = [];
  const transport = new BridgeTransport(
    { post: (json) => posted.push(JSON.parse(json) as Record<string, unknown>) },
    {
      device: "Desk",
      onMessage: (m) => messages.push(m),
      onBinary: (b) => binaries.push(b),
      onStatus: (s) => statuses.push(s),
      onSettings: (s) => settings.push(s),
      onMicLevel: (l) => levels.push(l),
      onLookPhotos: (id, photos) => looks.push({ id, photos }),
    },
  );
  transport.connect();
  const receive = (envelope: unknown) =>
    (window as unknown as { companionBridge: Receiver }).companionBridge.receive(
      typeof envelope === "string" ? envelope : JSON.stringify(envelope),
    );
  return { transport, posted, messages, binaries, statuses, settings, levels, looks, receive };
}

beforeEach(() => {
  delete (window as unknown as { companionBridge?: unknown }).companionBridge;
});

afterEach(() => {
  delete (window as unknown as { CompanionApp?: unknown }).CompanionApp;
});

describe("findBridge", () => {
  it("returns the injected bridge or null", () => {
    expect(findBridge(window)).toBeNull();
    const bridge = { post: () => {} };
    (window as unknown as { CompanionApp: unknown }).CompanionApp = bridge;
    expect(findBridge(window)).toBe(bridge);
  });
});

describe("BridgeTransport", () => {
  it("installs the receiver and posts ready on connect", () => {
    const { posted } = setup();
    expect(posted).toContainEqual({ kind: "ready" });
    expect(
      typeof (window as unknown as { companionBridge: Receiver }).companionBridge.receive,
    ).toBe("function");
  });

  it("posts a wake for a double tap", () => {
    const { transport, posted } = setup();
    transport.wake();
    expect(posted.at(-1)).toEqual({ kind: "wake" });
  });

  it("delivers server messages", () => {
    const { receive, messages } = setup();
    receive({ kind: "server", message: { type: "state", state: "idle" } });
    expect(messages).toEqual([{ type: "state", state: "idle" }]);
  });

  it("decodes audio envelopes to bytes", () => {
    const { receive, binaries } = setup();
    receive({ kind: "audio", data: "AQID" });
    expect(Array.from(new Uint8Array(binaries[0] as ArrayBuffer))).toEqual([1, 2, 3]);
  });

  it("delivers status, mic and settings envelopes", () => {
    const { receive, statuses, levels, settings } = setup();
    receive({ kind: "status", status: "unauthorized" });
    receive({ kind: "mic", level: 0.5 });
    receive({ kind: "mic", level: null });
    receive({ kind: "settings", settings: TABLET });
    expect(statuses).toEqual(["unauthorized"]);
    expect(levels).toEqual([0.5, null]);
    expect(settings).toEqual([TABLET]);
  });

  it("posts outgoing envelopes", () => {
    const { transport, posted } = setup();
    posted.length = 0;
    transport.send({ type: "cancel" });
    transport.setDevice("Desk");
    transport.playback("started");
    transport.saveSettings(TABLET);
    expect(posted).toEqual([
      { kind: "send", message: { type: "cancel" } },
      { kind: "device", name: "Desk" },
      { kind: "playback", event: "started" },
      { kind: "saveSettings", settings: TABLET },
    ]);
  });

  it("delivers look photos and ignores malformed ones", () => {
    const { receive, looks } = setup();
    const photos = [{ camera: "front", jpeg: "QUJD" }];
    receive({ kind: "look_photos", id: "l1", photos });
    receive({ kind: "look_photos", id: 3, photos });
    receive({ kind: "look_photos", id: "l2", photos: "x" });
    expect(looks).toEqual([{ id: "l1", photos }]);
  });

  it("saves a token over the last received settings", () => {
    const { transport, receive, posted } = setup();
    receive({ kind: "settings", settings: TABLET });
    posted.length = 0;
    transport.setToken("new");
    expect(posted).toEqual([{ kind: "saveSettings", settings: { ...TABLET, token: "new" } }]);
  });

  it("ignores malformed envelopes", () => {
    const { receive, messages, binaries, statuses, levels, settings } = setup();
    for (const bad of [
      "not json",
      "null",
      "42",
      { kind: "unknown" },
      { kind: "server" },
      { kind: "audio", data: "***" },
      { kind: "audio", data: 5 },
      { kind: "status", status: "weird" },
      { kind: "mic", level: "loud" },
      { kind: "settings", settings: "x" },
    ]) {
      expect(() => receive(bad)).not.toThrow();
    }
    expect([messages, binaries, statuses, levels, settings].map((l) => l.length)).toEqual([
      0, 0, 0, 0, 0,
    ]);
  });
});
