import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ClientMessage, ServerMessage } from "../src/protocol";
import { StageSocket } from "../src/socket";

class FakeSocket {
  static instances: FakeSocket[] = [];
  binaryType = "blob";
  readyState = 0;
  sent: (string | ArrayBuffer)[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string | ArrayBuffer }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;

  constructor(readonly url: string) {
    FakeSocket.instances.push(this);
  }

  send(data: string | ArrayBuffer): void {
    this.sent.push(data);
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.();
  }

  close(code: number): void {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}

function setup() {
  const messages: ServerMessage[] = [];
  const binaries: ArrayBuffer[] = [];
  const statuses: string[] = [];
  const sent: (ClientMessage | ArrayBuffer)[] = [];
  const socket = new StageSocket({
    url: "ws://host/ws",
    device: "Desk",
    onMessage: (m) => messages.push(m),
    onBinary: (b) => binaries.push(b),
    onStatus: (s) => statuses.push(s),
    onSend: (data) => sent.push(data),
    WebSocketImpl: FakeSocket as unknown as typeof WebSocket,
  });
  return { socket, messages, binaries, statuses, sent };
}

beforeEach(() => {
  FakeSocket.instances = [];
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => store.set(key, value),
  });
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("StageSocket", () => {
  it("sends hello with stage, device and stored token on open", () => {
    localStorage.setItem("companion-token", "secret");
    const { socket, statuses } = setup();
    socket.connect();
    const fake = FakeSocket.instances[0] as FakeSocket;
    expect(fake.binaryType).toBe("arraybuffer");
    fake.open();
    expect(JSON.parse(fake.sent[0] as string)).toEqual({
      type: "hello",
      stage: true,
      device: "Desk",
      token: "secret",
    });
    expect(statuses).toEqual(["open"]);
  });

  it("omits the token when none is stored", () => {
    const { socket } = setup();
    socket.connect();
    const fake = FakeSocket.instances[0] as FakeSocket;
    fake.open();
    expect(JSON.parse(fake.sent[0] as string)).toEqual({
      type: "hello",
      stage: true,
      device: "Desk",
    });
  });

  it("reconnects 2000 ms after an ordinary close", () => {
    const { socket, statuses } = setup();
    socket.connect();
    (FakeSocket.instances[0] as FakeSocket).close(1006);
    expect(statuses).toEqual(["closed"]);
    vi.advanceTimersByTime(1999);
    expect(FakeSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeSocket.instances).toHaveLength(2);
  });

  it("reports unauthorized on 4401 and reconnects only after setToken", () => {
    const { socket, statuses } = setup();
    socket.connect();
    (FakeSocket.instances[0] as FakeSocket).close(4401);
    expect(statuses).toEqual(["unauthorized"]);
    vi.advanceTimersByTime(10000);
    expect(FakeSocket.instances).toHaveLength(1);
    socket.setToken("new");
    expect(FakeSocket.instances).toHaveLength(2);
    expect(localStorage.getItem("companion-token")).toBe("new");
  });

  it("routes binary frames to onBinary and JSON to onMessage", () => {
    const { socket, messages, binaries } = setup();
    socket.connect();
    const fake = FakeSocket.instances[0] as FakeSocket;
    fake.open();
    const buffer = new ArrayBuffer(4);
    fake.onmessage?.({ data: buffer });
    fake.onmessage?.({ data: JSON.stringify({ type: "state", state: "idle" }) });
    expect(binaries).toEqual([buffer]);
    expect(messages).toEqual([{ type: "state", state: "idle" }]);
  });

  it("sends JSON and binary frames only while open", () => {
    const { socket } = setup();
    socket.connect();
    const fake = FakeSocket.instances[0] as FakeSocket;
    socket.send({ type: "cancel" });
    expect(fake.sent).toHaveLength(0);
    fake.open();
    socket.send({ type: "cancel" });
    const buffer = new ArrayBuffer(2);
    socket.sendBinary(buffer);
    expect(fake.sent.slice(1)).toEqual([JSON.stringify({ type: "cancel" }), buffer]);
  });

  it("ignores setToken unless the last close was unauthorized", () => {
    const { socket } = setup();
    socket.connect();
    socket.setToken("early");
    expect(FakeSocket.instances).toHaveLength(1);
    (FakeSocket.instances[0] as FakeSocket).open();
    socket.setToken("open");
    expect(FakeSocket.instances).toHaveLength(1);
    expect(localStorage.getItem("companion-token")).toBeNull();
    (FakeSocket.instances[0] as FakeSocket).close(4401);
    socket.setToken("first");
    socket.setToken("second");
    expect(FakeSocket.instances).toHaveLength(2);
    expect(localStorage.getItem("companion-token")).toBe("first");
  });

  it("re-sends hello with the new device name", () => {
    localStorage.setItem("companion-token", "secret");
    const { socket } = setup();
    socket.connect();
    const fake = FakeSocket.instances[0] as FakeSocket;
    fake.open();
    socket.setDevice("Kitchen");
    expect(JSON.parse(fake.sent[1] as string)).toEqual({
      type: "hello",
      stage: true,
      device: "Kitchen",
      token: "secret",
    });
    fake.close(1006);
    vi.advanceTimersByTime(2000);
    const next = FakeSocket.instances[1] as FakeSocket;
    next.open();
    expect(JSON.parse(next.sent[0] as string).device).toBe("Kitchen");
  });

  it("reports what it sends, and only what it sends", () => {
    const { socket, sent } = setup();
    socket.connect();
    const fake = FakeSocket.instances[0] as FakeSocket;
    socket.send({ type: "cancel" });
    fake.open();
    const buffer = new ArrayBuffer(2);
    socket.sendBinary(buffer);
    expect(sent).toEqual([{ type: "hello", stage: true, device: "Desk" }, buffer]);
  });
});
