import "./styles.css";
import { el } from "./dom";
import type { CharacterInfo } from "./protocol";
import { type SocketStatus, StageSocket } from "./socket";

type Layout = "app" | "desktop";

const layout: Layout =
  new URLSearchParams(location.search).get("client") === "app" ? "app" : "desktop";
const root = document.getElementById("stage") as HTMLElement;
root.classList.add(layout);

const nameLabel = el("div", { class: "name", text: "..." });
const statusLabel = el("div", { class: "status", text: "connecting" });
root.append(nameLabel, statusLabel);

const STATUS_TEXT: Record<SocketStatus, string> = {
  open: "connected",
  closed: "disconnected",
  unauthorized: "token required",
};

async function loadCharacter(): Promise<void> {
  const response = await fetch("/api/stage/character");
  if (!response.ok) {
    nameLabel.textContent = "No character";
    return;
  }
  const character = (await response.json()) as CharacterInfo;
  nameLabel.textContent = character.name;
}

const scheme = location.protocol === "https:" ? "wss://" : "ws://";
const socket = new StageSocket({
  url: `${scheme}${location.host}/ws`,
  device: layout === "app" ? "Tablet" : "Desktop",
  onMessage: () => {},
  onBinary: () => {},
  onStatus: (status) => {
    statusLabel.textContent = STATUS_TEXT[status];
    if (status === "unauthorized") {
      const token = prompt("Access token");
      if (token) socket.setToken(token);
    }
  },
});

void loadCharacter();
socket.connect();
