import type { ClientMessage, ServerMessage } from "./protocol";
import type { SocketStatus } from "./socket";
import type { Transport } from "./transport";

// The object the Android app injects as window.CompanionApp.
export interface NativeBridge {
  post(json: string): void;
}

export interface TabletSettings {
  backendUrl: string;
  token: string;
  followUpSeconds: number;
  maxSpeechSeconds: number;
  endSilenceMs: number;
  listenWhileTalking: boolean;
  sensitivity: "low" | "normal" | "high";
  screenOffMinutes: number | null;
  kiosk: boolean;
  wakeChime: boolean;
  camera: boolean;
  // Read-only: the app reports it and the page sends it back unchanged.
  cameraPermission: "granted" | "denied" | "unasked";
}

export type LookCamera = "front" | "back";

// What the app tells the page about the running look. "state" comes at the start and after every
// camera switch; Switch may be offered for switchMs from then.
export type LookEvent =
  | { kind: "state"; id: string; camera: LookCamera; countdownS: number; switchMs: number }
  | { kind: "captured"; id: string }
  | { kind: "end"; id: string };

// Where the page drew the preview box, in CSS pixels.
export interface LookRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface BridgeTransportOptions {
  onMessage(message: ServerMessage): void;
  onBinary(data: ArrayBuffer): void;
  onStatus(status: SocketStatus): void;
  onSettings(settings: TabletSettings): void;
  onMicLevel(level: number | null): void;
  onLook(event: LookEvent): void;
  device: string;
}

const STATUSES: SocketStatus[] = ["open", "closed", "unauthorized"];

export function findBridge(w: Window): NativeBridge | null {
  const candidate = (w as unknown as { CompanionApp?: NativeBridge }).CompanionApp;
  return typeof candidate?.post === "function" ? candidate : null;
}

// Relays through the native app, which owns the WebSocket and the microphone.
export class BridgeTransport implements Transport {
  private settings: TabletSettings | null = null;

  constructor(
    private readonly bridge: NativeBridge,
    private readonly opts: BridgeTransportOptions,
  ) {}

  // Install the receiver the native side calls, name this device, then tell the app the page is ready.
  connect(): void {
    (window as unknown as { companionBridge: unknown }).companionBridge = {
      receive: (json: string) => this.receive(json),
    };
    this.post({ kind: "device", name: this.opts.device });
    this.post({ kind: "ready" });
  }

  send(message: ClientMessage): void {
    this.post({ kind: "send", message });
  }

  // The native side captures the microphone itself, so the page has no audio to send.
  sendBinary(_data: ArrayBuffer): void {}

  setDevice(device: string): void {
    this.post({ kind: "device", name: device });
  }

  // Save the token into the tablet settings last received from the app.
  setToken(token: string): void {
    if (this.settings === null) return;
    this.saveSettings({ ...this.settings, token });
  }

  // A double tap on the stage: the app treats it as the wake phrase.
  wake(): void {
    this.post({ kind: "wake" });
  }

  lookRect(id: string, rect: LookRect): void {
    this.post({ kind: "look_rect", id, ...rect });
  }

  lookSwitch(id: string): void {
    this.post({ kind: "look_switch", id });
  }

  lookCancel(id: string): void {
    this.post({ kind: "look_cancel", id });
  }

  playback(event: "started" | "drained"): void {
    this.post({ kind: "playback", event });
  }

  saveSettings(settings: TabletSettings): void {
    this.settings = settings;
    this.post({ kind: "saveSettings", settings });
  }

  private post(envelope: object): void {
    this.bridge.post(JSON.stringify(envelope));
  }

  private receive(json: string): void {
    let envelope: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(json);
      if (typeof parsed !== "object" || parsed === null) return;
      envelope = parsed as Record<string, unknown>;
    } catch {
      return;
    }
    switch (envelope.kind) {
      case "server":
        if (typeof envelope.message === "object" && envelope.message !== null) {
          this.opts.onMessage(envelope.message as ServerMessage);
        }
        break;
      case "audio":
        if (typeof envelope.data === "string") {
          const bytes = decodeBase64(envelope.data);
          if (bytes !== null) this.opts.onBinary(bytes);
        }
        break;
      case "status":
        if (STATUSES.includes(envelope.status as SocketStatus)) {
          this.opts.onStatus(envelope.status as SocketStatus);
        }
        break;
      case "mic":
        if (envelope.level === null || typeof envelope.level === "number") {
          this.opts.onMicLevel(envelope.level);
        }
        break;
      case "look_state":
      case "look_captured":
      case "look_end": {
        const event = parseLookEvent(envelope);
        if (event !== null) this.opts.onLook(event);
        break;
      }
      case "settings":
        if (typeof envelope.settings === "object" && envelope.settings !== null) {
          this.settings = envelope.settings as TabletSettings;
          this.opts.onSettings(this.settings);
        }
        break;
    }
  }
}

function parseLookEvent(envelope: Record<string, unknown>): LookEvent | null {
  const id = envelope.id;
  if (typeof id !== "string") return null;
  if (envelope.kind === "look_captured") return { kind: "captured", id };
  if (envelope.kind === "look_end") return { kind: "end", id };
  const { camera, countdown_s: countdownS, switch_ms: switchMs } = envelope;
  if (camera !== "front" && camera !== "back") return null;
  if (typeof countdownS !== "number" || typeof switchMs !== "number") return null;
  return { kind: "state", id, camera, countdownS, switchMs };
}

function decodeBase64(data: string): ArrayBuffer | null {
  try {
    const binary = atob(data);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes.buffer;
  } catch {
    return null;
  }
}
