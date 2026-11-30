import type { ClientMessage, ServerMessage } from "./protocol";

export type SocketStatus = "open" | "closed" | "unauthorized";

export interface StageSocketOptions {
  url: string;
  device: string;
  onMessage(message: ServerMessage): void;
  onBinary(data: ArrayBuffer): void;
  onStatus(status: SocketStatus): void;
  WebSocketImpl?: typeof WebSocket;
}

export const TOKEN_KEY = "companion-token";
const UNAUTHORIZED = 4401;
const RECONNECT_MS = 2000;

export class StageSocket {
  private socket: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly opts: StageSocketOptions) {}

  connect(): void {
    const Impl = this.opts.WebSocketImpl ?? WebSocket;
    const socket = new Impl(this.opts.url);
    socket.binaryType = "arraybuffer";
    this.socket = socket;
    socket.onopen = () => {
      const hello: ClientMessage = { type: "hello", stage: true, device: this.opts.device };
      const token = readToken();
      if (token !== null) hello.token = token;
      this.send(hello);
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
        this.opts.onStatus("unauthorized");
        return;
      }
      this.opts.onStatus("closed");
      this.reconnectTimer = setTimeout(() => this.connect(), RECONNECT_MS);
    };
  }

  send(message: ClientMessage): void {
    if (this.socket?.readyState === 1) this.socket.send(JSON.stringify(message));
  }

  sendBinary(data: ArrayBuffer): void {
    if (this.socket?.readyState === 1) this.socket.send(data);
  }

  // Store a new token and reconnect after an unauthorized close
  setToken(token: string): void {
    localStorage.setItem(TOKEN_KEY, token);
    if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this.connect();
  }
}

function readToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}
