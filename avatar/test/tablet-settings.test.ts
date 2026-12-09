// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import type { TabletSettings } from "../src/bridge";
import { tabletSettingsForm } from "../src/ui/tablet-settings";

const BASE: TabletSettings = {
  backendUrl: "http://nas:8000",
  token: "t",
  followUpSeconds: 8,
  maxSpeechSeconds: 15,
  endSilenceMs: 1000,
  listenWhileTalking: false,
  sensitivity: "normal",
  screenOffMinutes: 10,
  kiosk: false,
  wakeChime: true,
  camera: false,
  cameraPermission: "unasked",
};

function setup(initial: TabletSettings = BASE) {
  const changes: TabletSettings[] = [];
  const form = tabletSettingsForm(initial, (next) => changes.push(next));
  const input = (label: string) =>
    Array.from(form.querySelectorAll("label")).find((l) => l.textContent?.startsWith(label))
      ?.lastElementChild as HTMLInputElement;
  const edit = (node: HTMLInputElement, value: string) => {
    node.value = value;
    node.dispatchEvent(new Event("change"));
  };
  return { form, changes, input, edit };
}

describe("tabletSettingsForm", () => {
  it("shows the field labels", () => {
    const { input } = setup();
    for (const label of [
      "Backend address",
      "Access token",
      "Follow-up window (seconds, 0 = off)",
      "Wake sensitivity",
      "Chime when listening",
      "Screen off after (minutes, empty = never)",
      "Start on boot (kiosk mode)",
      "Listen while talking",
    ]) {
      expect(input(label)).toBeDefined();
    }
    expect(input("Access token").type).toBe("password");
  });

  it("reports each edited field", () => {
    const { input, edit, changes } = setup();
    edit(input("Backend address"), " http://other:9 ");
    edit(input("Access token"), "secret");
    edit(input("Follow-up"), "12");
    edit(input("Wake sensitivity"), "high");
    edit(input("Screen off"), "30");
    const kiosk = input("Start on boot");
    kiosk.checked = true;
    kiosk.dispatchEvent(new Event("change"));
    const listen = input("Listen while talking");
    listen.checked = true;
    listen.dispatchEvent(new Event("change"));
    const chime = input("Chime when listening");
    chime.checked = false;
    chime.dispatchEvent(new Event("change"));
    expect(changes.at(-1)).toEqual({
      backendUrl: "http://other:9",
      token: "secret",
      followUpSeconds: 12,
      maxSpeechSeconds: 15,
      endSilenceMs: 1000,
      listenWhileTalking: true,
      sensitivity: "high",
      screenOffMinutes: 30,
      kiosk: true,
      wakeChime: false,
      camera: false,
      cameraPermission: "unasked",
    });
    expect(changes).toHaveLength(8);
  });

  it("places the chime checkbox after wake sensitivity", () => {
    const { form } = setup();
    const labels = Array.from(form.querySelectorAll("label span")).map((s) => s.textContent);
    expect(labels.indexOf("Chime when listening")).toBe(labels.indexOf("Wake sensitivity") + 1);
  });

  it("reports the chime checkbox alone", () => {
    const { input, changes } = setup();
    const chime = input("Chime when listening");
    expect(chime.checked).toBe(true);
    chime.checked = false;
    chime.dispatchEvent(new Event("change"));
    expect(changes).toEqual([{ ...BASE, wakeChime: false }]);
  });

  it("reports the camera switch and keeps the permission unchanged", () => {
    const { input, changes } = setup();
    const camera = input("Camera");
    camera.checked = true;
    camera.dispatchEvent(new Event("change"));
    expect(changes).toEqual([{ ...BASE, camera: true }]);
  });

  it("shows the permission line only when the camera is on and denied", () => {
    const note = (s: Partial<TabletSettings>) =>
      setup({ ...BASE, ...s }).form.querySelector(".field-note");
    expect(note({ camera: true, cameraPermission: "denied" })?.textContent).toBe(
      "Camera permission is off: allow it in Android settings for Companion.",
    );
    expect(note({ camera: false, cameraPermission: "denied" })).toBeNull();
    expect(note({ camera: true, cameraPermission: "granted" })).toBeNull();
    expect(note({ camera: true, cameraPermission: "unasked" })).toBeNull();
  });

  it("reverts invalid follow-up values", () => {
    const { input, edit, changes } = setup();
    for (const bad of ["-1", "abc", "", "31", "1.5"]) {
      const node = input("Follow-up");
      edit(node, bad);
      expect(node.value).toBe("8");
    }
    expect(changes).toEqual([]);
  });

  it("accepts zero to turn the follow-up window off", () => {
    const { input, edit, changes } = setup();
    edit(input("Follow-up"), "0");
    expect(changes[0]?.followUpSeconds).toBe(0);
  });

  it("reports the longest request and reverts invalid values", () => {
    const { input, edit, changes } = setup();
    const node = input("Longest request");
    for (const bad of ["4", "51", "20.5", ""]) {
      edit(node, bad);
      expect(node.value).toBe("15");
    }
    expect(changes).toEqual([]);
    edit(node, "40");
    expect(changes).toEqual([{ ...BASE, maxSpeechSeconds: 40 }]);
  });

  it("shows the ending pause in seconds and reports milliseconds", () => {
    const { input, edit, changes } = setup();
    const node = input("Pause that ends");
    expect(node.value).toBe("1");
    for (const bad of ["0.2", "3.1", "abc", ""]) {
      edit(node, bad);
      expect(node.value).toBe("1");
    }
    expect(changes).toEqual([]);
    edit(node, "1.5");
    expect(changes).toEqual([{ ...BASE, endSilenceMs: 1500 }]);
    edit(node, "9");
    expect(node.value).toBe("1.5");
  });

  it("gives null for an empty screen-off field and reverts invalid values", () => {
    const { input, edit, changes } = setup();
    const node = input("Screen off");
    edit(node, "0");
    expect(node.value).toBe("10");
    edit(node, "500");
    expect(node.value).toBe("10");
    expect(changes).toEqual([]);
    edit(node, "");
    expect(changes[0]?.screenOffMinutes).toBeNull();
  });

  it("reverts unparseable screen-off text instead of clearing it", () => {
    const { input, changes } = setup();
    const node = input("Screen off");
    // A number input reports text such as "1e" as bad input with an empty value.
    Object.defineProperty(node, "validity", { value: { badInput: true } });
    node.value = "";
    node.dispatchEvent(new Event("change"));
    expect(node.value).toBe("10");
    expect(changes).toEqual([]);
  });
});
