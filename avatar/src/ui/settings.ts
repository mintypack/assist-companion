import { el } from "../dom";
import type { CharacterInfo, FramingName } from "../protocol";

export type Theme = "auto" | "dark" | "light";

export interface DeviceSettings {
  device: string;
  framing: { landscape: FramingName; portrait: FramingName };
  cardTimeout: number;
  theme: Theme;
}

const STORAGE_KEY = "companion-stage-settings";
const FRAMINGS: FramingName[] = ["full", "knees", "bust"];
const THEMES: Theme[] = ["auto", "dark", "light"];
const LONG_PRESS_MS = 1000;
// Pointer travel that turns a press into a drag.
const LONG_PRESS_SLOP = 10;

export function defaultSettings(info: CharacterInfo | null): DeviceSettings {
  const framing = info?.avatar?.framing;
  return {
    device: "Stage",
    framing: { landscape: framing?.landscape ?? "full", portrait: framing?.portrait ?? "full" },
    cardTimeout: 60,
    theme: "auto",
  };
}

// Stored settings over the defaults, ignoring fields that are missing or invalid.
export function loadSettings(info: CharacterInfo | null): DeviceSettings {
  const settings = defaultSettings(info);
  let stored: Partial<DeviceSettings>;
  try {
    stored = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") as Partial<DeviceSettings>;
  } catch {
    return settings;
  }
  if (typeof stored.device === "string" && stored.device.trim() !== "") {
    settings.device = stored.device;
  }
  if (FRAMINGS.includes(stored.framing?.landscape as FramingName)) {
    settings.framing.landscape = stored.framing?.landscape as FramingName;
  }
  if (FRAMINGS.includes(stored.framing?.portrait as FramingName)) {
    settings.framing.portrait = stored.framing?.portrait as FramingName;
  }
  if (typeof stored.cardTimeout === "number" && stored.cardTimeout > 0) {
    settings.cardTimeout = stored.cardTimeout;
  }
  if (THEMES.includes(stored.theme as Theme)) settings.theme = stored.theme as Theme;
  return settings;
}

export function saveSettings(settings: DeviceSettings): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
  } catch {
    // Storage can be unavailable; the settings still apply until the page reloads.
  }
}

// "auto" follows prefers-color-scheme through the stylesheet.
export function applyTheme(theme: Theme): void {
  if (theme === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}

// Form fields for the device settings; onChange gets a full copy after every edit.
export function settingsForm(
  initial: DeviceSettings,
  onChange: (settings: DeviceSettings) => void,
): HTMLElement {
  const settings: DeviceSettings = { ...initial, framing: { ...initial.framing } };
  const changed = () => onChange({ ...settings, framing: { ...settings.framing } });

  const device = el("input", { type: "text", value: settings.device });
  device.addEventListener("change", () => {
    const name = device.value.trim();
    if (name === "") {
      device.value = settings.device;
      return;
    }
    settings.device = name;
    changed();
  });

  const landscape = select(FRAMINGS, settings.framing.landscape, (value) => {
    settings.framing.landscape = value;
    changed();
  });
  const portrait = select(FRAMINGS, settings.framing.portrait, (value) => {
    settings.framing.portrait = value;
    changed();
  });

  const timeout = el("input", { type: "number", min: 1, step: 1, value: settings.cardTimeout });
  timeout.addEventListener("change", () => {
    const seconds = Number(timeout.value);
    if (!Number.isFinite(seconds) || seconds <= 0) {
      timeout.value = String(settings.cardTimeout);
      return;
    }
    settings.cardTimeout = seconds;
    changed();
  });

  const theme = select(THEMES, settings.theme, (value) => {
    settings.theme = value;
    changed();
  });

  return el(
    "div",
    { class: "settings" },
    field("Device name", device),
    field("Framing, landscape", landscape),
    field("Framing, portrait", portrait),
    field("Card timeout (seconds)", timeout),
    field("Theme", theme),
  );
}

// A sheet over the stage holding the settings form, opened by a long press anywhere on root and
// closed with Done or a tap on the backdrop.
// A press released before LONG_PRESS_MS without a drag calls onShortTap.
export function attachSettingsSheet(
  root: HTMLElement,
  form: HTMLElement,
  onShortTap?: (event: PointerEvent) => void,
): void {
  const sheet = el(
    "div",
    { class: "sheet", hidden: true },
    el(
      "div",
      { class: "sheet-body" },
      el("h2", { text: "Device settings" }),
      form,
      el("button", { type: "button", text: "Done", onclick: () => close() }),
    ),
  );
  const close = () => {
    sheet.hidden = true;
  };
  // A tap on the dimmed backdrop closes the sheet. It must start there too: the long press that
  // opened the sheet can end over the backdrop, and that must not close it again.
  let pressOnBackdrop = false;
  sheet.addEventListener("pointerdown", (event) => {
    pressOnBackdrop = event.target === sheet;
  });
  sheet.addEventListener("click", (event) => {
    if (event.target === sheet && pressOnBackdrop) close();
    pressOnBackdrop = false;
  });
  root.append(sheet);

  let timer: ReturnType<typeof setTimeout> | null = null;
  let startX = 0;
  let startY = 0;
  let pressing = false;
  const cancel = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    pressing = false;
  };
  root.addEventListener("pointerdown", (event) => {
    if (!sheet.hidden) return;
    startX = event.clientX;
    startY = event.clientY;
    cancel();
    // Presses on form controls (such as the token prompt) are not taps on the stage.
    pressing = !(event.target as Element).closest("input, button, select, textarea");
    timer = setTimeout(() => {
      cancel();
      sheet.hidden = false;
    }, LONG_PRESS_MS);
  });
  root.addEventListener("pointermove", (event) => {
    if (Math.hypot(event.clientX - startX, event.clientY - startY) > LONG_PRESS_SLOP) cancel();
  });
  root.addEventListener("pointerup", (event) => {
    const shortTap = pressing;
    cancel();
    if (shortTap) onShortTap?.(event);
  });
  root.addEventListener("pointercancel", cancel);
}

function field(label: string, input: HTMLElement): HTMLElement {
  return el("label", { class: "field" }, el("span", { text: label }), input);
}

function select<T extends string>(
  options: T[],
  value: T,
  onChange: (value: T) => void,
): HTMLSelectElement {
  const node = el(
    "select",
    {},
    ...options.map((option) => el("option", { value: option, text: option })),
  );
  node.value = value;
  node.addEventListener("change", () => onChange(node.value as T));
  return node;
}
