import type { ClientMessage } from "./protocol";

// How the page talks to the backend: a browser WebSocket or the Android app's bridge.
export interface Transport {
  connect(): void;
  send(message: ClientMessage): void;
  sendBinary(data: ArrayBuffer): void;
  setDevice(device: string): void;
  setToken(token: string): void;
}
