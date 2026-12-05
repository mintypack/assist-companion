import "./styles.css";
import { BridgeTransport, findBridge, type TabletSettings } from "./bridge";
import { el } from "./dom";
import type { CharacterInfo, ServerMessage } from "./protocol";
import { type SocketStatus, StageSocket } from "./socket";
import { Stage } from "./stage";
import type { Transport } from "./transport";
import { DesktopPanel } from "./ui/desktop";
import { stageTaps } from "./ui/double-tap";
import {
  applyTheme,
  attachSettingsSheet,
  type DeviceSettings,
  loadSettings,
  saveSettings,
  settingsForm,
} from "./ui/settings";
import { tabletSettingsForm } from "./ui/tablet-settings";

type Layout = "app" | "desktop";

const CHARACTER_RETRY_MS = 5000;

const STATUS_TEXT: Record<SocketStatus, string> = {
  open: "connected",
  closed: "disconnected",
  unauthorized: "token required",
};

const layout: Layout =
  new URLSearchParams(location.search).get("client") === "app" ? "app" : "desktop";
const root = document.getElementById("stage") as HTMLElement;
root.classList.add(layout);

const waiting = el("div", { class: "waiting", text: "Loading the character..." });
root.append(waiting);

// Fetch the active character, retrying while the backend is not ready.
async function fetchCharacter(): Promise<CharacterInfo> {
  for (;;) {
    try {
      const response = await fetch("/api/stage/character");
      if (response.ok) return (await response.json()) as CharacterInfo;
      const body = (await response.json().catch(() => null)) as { error?: string } | null;
      waiting.textContent = body?.error ?? `Character request failed: ${response.status}`;
    } catch {
      waiting.textContent = "Cannot reach the backend";
    }
    await new Promise((resolve) => setTimeout(resolve, CHARACTER_RETRY_MS));
  }
}

// An in-page token field shown after the server closes with 4401.
function tokenPrompt(onToken: (token: string) => void): { show(): void } {
  const input = el("input", { type: "password", placeholder: "Access token" });
  const form = el(
    "form",
    { class: "token-form", hidden: true },
    el("label", { text: "This backend needs an access token." }),
    input,
    el("button", { type: "submit", text: "Connect" }),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const token = input.value.trim();
    if (token === "") return;
    form.hidden = true;
    input.value = "";
    onToken(token);
  });
  root.append(form);
  return {
    show() {
      form.hidden = false;
      input.focus();
    },
  };
}

// The app layout waits for one tap before playing audio (WebView autoplay policy).
function tapToStart(onTap: () => void): void {
  const overlay = el("button", { type: "button", class: "tap-to-start", text: "Tap to start" });
  overlay.addEventListener("click", () => {
    onTap();
    overlay.remove();
  });
  root.append(overlay);
}

async function boot(): Promise<void> {
  const info = await fetchCharacter();
  waiting.remove();
  let settings: DeviceSettings = loadSettings(info);
  applyTheme(settings.theme);

  const frame = el("div", { class: "stage-frame" });
  // The transport and the app bridge are set up below; Done, Snooze and the look buttons only
  // fire once the page is running.
  const stage = new Stage(frame, info, settings, {
    send: (m) => transport.send(m),
    look: {
      rect: (id, rect) => app?.lookRect(id, rect),
      switch: (id) => app?.lookSwitch(id),
      cancel: (id) => app?.lookCancel(id),
    },
  });
  const resumeAudio = () => void stage.resumeAudio();
  let panel: DesktopPanel | null = null;
  const connection = el("div", { class: "connection", text: "connecting" });

  const handlers = {
    onMessage: (m: ServerMessage) => {
      // The settings page switched characters: load the page again to show the new one.
      if (m.type === "character" && m.id !== info.id) {
        location.reload();
        return;
      }
      panel?.logIn(m);
      stage.handle(m);
      panel?.handle(m);
    },
    onBinary: (data: ArrayBuffer) => {
      panel?.logIn(data);
      stage.binary(data);
    },
    onStatus: (status: SocketStatus) => {
      connection.textContent = STATUS_TEXT[status];
      connection.hidden = status === "open";
      panel?.setStatus(STATUS_TEXT[status]);
      if (status !== "open") stage.disconnected();
      if (status === "unauthorized") token.show();
    },
  };

  const bridge = findBridge(window);
  const tabletSection = el("div", { class: "tablet-settings", hidden: true });
  let tablet: TabletSettings | null = null;
  let transport: Transport;
  let app: BridgeTransport | null = null;
  if (bridge !== null) {
    const bridged = new BridgeTransport(bridge, {
      ...handlers,
      device: settings.device,
      onMicLevel: (level) => stage.setMicLevel(level),
      onLook: (event) => stage.lookEvent(event),
      onSettings: (next) => {
        if (JSON.stringify(next) === JSON.stringify(tablet)) return;
        tablet = next;
        tabletSection.replaceChildren(
          el("h2", { text: "Tablet" }),
          tabletSettingsForm(next, (edited) => {
            tablet = edited;
            bridged.saveSettings(edited);
          }),
        );
        tabletSection.hidden = false;
      },
    });
    stage.onPlayback((event) => bridged.playback(event));
    transport = bridged;
    app = bridged;
  } else {
    transport = new StageSocket({
      ...handlers,
      url: `${location.protocol === "https:" ? "wss://" : "ws://"}${location.host}/ws`,
      device: settings.device,
      onSend: (data) => panel?.logOut(data),
    });
  }
  const token = tokenPrompt((value) => transport.setToken(value));

  const form = settingsForm(settings, (next) => {
    const renamed = next.device !== settings.device;
    settings = next;
    saveSettings(settings);
    applyTheme(settings.theme);
    stage.setSettings(settings);
    if (renamed) transport.setDevice(settings.device);
  });

  if (layout === "app") {
    root.append(frame, connection);
    const sheetForm = el("div", {}, form, tabletSection);
    // A tap while the character is busy or still speaking cancels the turn, and a double tap on
    // the stage starts listening like the wake phrase (bridge only).
    const onTap = stageTaps({
      interrupt: () => stage.interrupt(),
      cancel: () => transport.send({ type: "cancel" }),
      wake: () => app?.wake(),
      now: () => performance.now(),
    });
    const onShortTap = (event: PointerEvent) =>
      onTap(event.target as Element, event.clientX, event.clientY);
    attachSettingsSheet(root, sheetForm, bridge === null ? undefined : onShortTap);
    if (bridge === null) tapToStart(resumeAudio);
  } else {
    panel = new DesktopPanel({
      frame,
      settings: form,
      send: (message) => transport.send(message),
      sendBinary: (data) => transport.sendBinary(data),
      resumeAudio,
      onMicLevel: (level) => stage.setMicLevel(level),
    });
    root.append(el("div", { class: "frame-area" }, frame), panel.element);
    document.addEventListener("pointerdown", resumeAudio, { once: true });
    document.addEventListener("keydown", resumeAudio, { once: true });
  }
  transport.connect();
}

void boot();
