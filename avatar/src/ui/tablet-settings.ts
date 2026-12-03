import type { TabletSettings } from "../bridge";
import { el } from "../dom";

const SENSITIVITIES: TabletSettings["sensitivity"][] = ["low", "normal", "high"];
const MAX_FOLLOW_UP_SECONDS = 30;
const MAX_SCREEN_OFF_MINUTES = 240;

// Form fields for the tablet settings kept by the Android app; onChange gets a full copy after every edit.
export function tabletSettingsForm(
  initial: TabletSettings,
  onChange: (settings: TabletSettings) => void,
): HTMLElement {
  const settings: TabletSettings = { ...initial };
  const changed = () => onChange({ ...settings });

  const backend = el("input", { type: "text", value: settings.backendUrl });
  backend.addEventListener("change", () => {
    settings.backendUrl = backend.value.trim();
    changed();
  });

  const token = el("input", { type: "password", value: settings.token });
  token.addEventListener("change", () => {
    settings.token = token.value.trim();
    changed();
  });

  const followUp = el("input", {
    type: "number",
    min: 0,
    max: MAX_FOLLOW_UP_SECONDS,
    step: 1,
    value: settings.followUpSeconds,
  });
  followUp.addEventListener("change", () => {
    const seconds = Number(followUp.value);
    if (
      followUp.value.trim() === "" ||
      !Number.isInteger(seconds) ||
      seconds < 0 ||
      seconds > MAX_FOLLOW_UP_SECONDS
    ) {
      followUp.value = String(settings.followUpSeconds);
      return;
    }
    settings.followUpSeconds = seconds;
    changed();
  });

  const sensitivity = el(
    "select",
    {},
    ...SENSITIVITIES.map((option) => el("option", { value: option, text: option })),
  );
  sensitivity.value = settings.sensitivity;
  sensitivity.addEventListener("change", () => {
    settings.sensitivity = sensitivity.value as TabletSettings["sensitivity"];
    changed();
  });

  const wakeChime = checkbox(settings.wakeChime, (value) => {
    settings.wakeChime = value;
    changed();
  });

  const screenOff = el("input", {
    type: "number",
    min: 1,
    max: MAX_SCREEN_OFF_MINUTES,
    step: 1,
    value: settings.screenOffMinutes,
  });
  screenOff.addEventListener("change", () => {
    if (screenOff.value.trim() === "" && !screenOff.validity.badInput) {
      settings.screenOffMinutes = null;
      changed();
      return;
    }
    const minutes = Number(screenOff.value);
    if (
      screenOff.validity.badInput ||
      !Number.isInteger(minutes) ||
      minutes < 1 ||
      minutes > MAX_SCREEN_OFF_MINUTES
    ) {
      screenOff.value = settings.screenOffMinutes === null ? "" : String(settings.screenOffMinutes);
      return;
    }
    settings.screenOffMinutes = minutes;
    changed();
  });

  const kiosk = checkbox(settings.kiosk, (value) => {
    settings.kiosk = value;
    changed();
  });
  const camera = checkbox(settings.camera, (value) => {
    settings.camera = value;
    changed();
  });
  const listenWhileTalking = checkbox(settings.listenWhileTalking, (value) => {
    settings.listenWhileTalking = value;
    changed();
  });

  return el(
    "div",
    { class: "settings" },
    field("Backend address", backend),
    field("Access token", token),
    field("Follow-up window (seconds, 0 = off)", followUp),
    field("Wake sensitivity", sensitivity),
    field("Chime when listening", wakeChime),
    field("Screen off after (minutes, empty = never)", screenOff),
    field("Start on boot (kiosk mode)", kiosk),
    field("Camera (lets Nova look when you ask)", camera),
    settings.camera && settings.cameraPermission === "denied"
      ? el("p", {
          class: "field-note",
          text: "Camera permission is off: allow it in Android settings for Companion.",
        })
      : null,
    field(
      "Listen while talking (experimental: may play at call volume, untested on this tablet)",
      listenWhileTalking,
    ),
  );
}

function checkbox(checked: boolean, onChange: (value: boolean) => void): HTMLInputElement {
  const input = el("input", { type: "checkbox" });
  input.checked = checked;
  input.addEventListener("change", () => onChange(input.checked));
  return input;
}

function field(label: string, input: HTMLElement): HTMLElement {
  return el("label", { class: "field" }, el("span", { text: label }), input);
}
