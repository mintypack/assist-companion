import type { TabletSettings } from "../bridge";
import { el } from "../dom";

const SENSITIVITIES: TabletSettings["sensitivity"][] = ["low", "normal", "high"];
const MAX_FOLLOW_UP_SECONDS = 30;
// Same ranges as the app's TabletSettings
const MIN_MAX_SPEECH_SECONDS = 5;
const MAX_MAX_SPEECH_SECONDS = 50;
const MIN_END_SILENCE_MS = 300;
const MAX_END_SILENCE_MS = 3000;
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

  const followUp = numberInput(
    settings.followUpSeconds,
    { min: 0, max: MAX_FOLLOW_UP_SECONDS, step: 1 },
    (value) => wholeInRange(value, 0, MAX_FOLLOW_UP_SECONDS),
    (seconds) => {
      settings.followUpSeconds = seconds;
      changed();
    },
  );

  const maxSpeech = numberInput(
    settings.maxSpeechSeconds,
    { min: MIN_MAX_SPEECH_SECONDS, max: MAX_MAX_SPEECH_SECONDS, step: 1 },
    (value) => wholeInRange(value, MIN_MAX_SPEECH_SECONDS, MAX_MAX_SPEECH_SECONDS),
    (seconds) => {
      settings.maxSpeechSeconds = seconds;
      changed();
    },
  );

  // Shown in seconds, kept in milliseconds
  const endSilence = numberInput(
    settings.endSilenceMs,
    { min: MIN_END_SILENCE_MS / 1000, max: MAX_END_SILENCE_MS / 1000, step: 0.1 },
    (value) => {
      const ms = Math.round(Number(value) * 1000);
      if (value.trim() === "" || !Number.isFinite(ms)) return null;
      return ms >= MIN_END_SILENCE_MS && ms <= MAX_END_SILENCE_MS ? ms : null;
    },
    (ms) => {
      settings.endSilenceMs = ms;
      changed();
    },
    (ms) => String(ms / 1000),
  );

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
    field("Longest request (seconds, 5 to 50)", maxSpeech),
    field("Pause that ends a request (seconds, 0.3 to 3)", endSilence),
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

// A number field that reverts to the last valid value when parse returns null.
function numberInput(
  initial: number,
  bounds: { min: number; max: number; step: number },
  parse: (value: string) => number | null,
  onValid: (value: number) => void,
  show: (value: number) => string = String,
): HTMLInputElement {
  let current = initial;
  const input = el("input", { type: "number", ...bounds, value: show(initial) });
  input.addEventListener("change", () => {
    const parsed = input.validity.badInput ? null : parse(input.value);
    if (parsed === null) {
      input.value = show(current);
      return;
    }
    current = parsed;
    onValid(parsed);
  });
  return input;
}

function wholeInRange(value: string, min: number, max: number): number | null {
  const n = Number(value);
  if (value.trim() === "" || !Number.isInteger(n) || n < min || n > max) return null;
  return n;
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
