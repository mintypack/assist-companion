import type { ClientMessage, ServerMessage } from "./protocol";
import type { Transport } from "./transport";

export type SocketStatus = "open" | "closed" | "unauthorized";

export interface StageSocketOptions {
  url: string;
  device: string;
  onMessage(message: ServerMessage): void;
  onBinary(data: ArrayBuffer): void;
  onStatus(status: SocketStatus): void;
  // Called with each message or binary frame actually sent.
  onSend?(data: ClientMessage | ArrayBuffer): void;
  WebSocketImpl?: typeof WebSocket;
}

export const TOKEN_KEY = "companion-token";
const UNAUTHORIZED = 4401;
const RECONNECT_MS = 2000;

export class StageSocket implements Transport {
  private socket: WebSocket | null = null;
  private unauthorized = false;
  private device: string;

  constructor(private readonly opts: StageSocketOptions) {
    this.device = opts.device;
  }

  connect(): void {
    this.unauthorized = false;
    const Impl = this.opts.WebSocketImpl ?? WebSocket;
    const socket = new Impl(this.opts.url);
    socket.binaryType = "arraybuffer";
    this.socket = socket;
    socket.onopen = () => {
      this.sendHello();
      this.opts.onStatus("open");
    };
    socket.onmessage = (event: MessageEvent) => {
      if (typeof event.data === "string") {
        this.opts.onMessage(JSON.parse(event.data) as ServerMessage);
      } else {
        this.opts.onBinary(event.data as ArrayBuffer);
      }
    };
    socket.onclose = (event: CloseEvent) => {
      this.socket = null;
      if (event.code === UNAUTHORIZED) {
        this.unauthorized = true;
        this.opts.onStatus("unauthorized");
        return;
      }
      this.opts.onStatus("closed");
      setTimeout(() => this.connect(), RECONNECT_MS);
    };
  }

  send(message: ClientMessage): void {
    if (this.socket?.readyState !== 1) return;
    this.socket.send(JSON.stringify(message));
    this.opts.onSend?.(message);
  }

  sendBinary(data: ArrayBuffer): void {
    if (this.socket?.readyState !== 1) return;
    this.socket.send(data);
    this.opts.onSend?.(data);
  }

  // Rename this device and tell the server when connected
  setDevice(device: string): void {
    this.device = device;
    this.sendHello();
  }

  // Store a new token and reconnect, only after an unauthorized close
  setToken(token: string): void {
    if (!this.unauthorized) return;
    localStorage.setItem(TOKEN_KEY, token);
    this.connect();
  }

  private sendHello(): void {
    const hello: ClientMessage = { type: "hello", stage: true, device: this.device };
    const token = readToken();
    if (token !== null) hello.token = token;
    this.send(hello);
  }
}

function readToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}
