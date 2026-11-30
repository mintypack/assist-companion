import type { ServerState, VisualState } from "./protocol";

// The server never sends "speaking"; the page shows it while reply audio plays.
export function visualState(server: ServerState, playing: boolean): VisualState {
  return playing ? "speaking" : server;
}
