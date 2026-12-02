// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MediaAction, MediaMessage, MediaPlayer } from "../src/protocol";
import { MusicPanel } from "../src/ui/music";

const START = Date.parse("2026-12-01T14:00:00Z");

let sent: MediaAction[];
let panel: MusicPanel;

function iso(ms: number): string {
  return new Date(ms).toISOString();
}

function playing(fields: Partial<MediaPlayer> = {}): MediaPlayer {
  return {
    type: "media",
    state: "playing",
    entity: "media_player.living_room",
    title: "Time Limit",
    artist: "Some Band",
    album: "Soundtrack",
    art: "/media/art/abc123",
    duration: 177,
    position: 72,
    position_at: iso(START),
    volume: 0.65,
    source: "Living room",
    can: { pause: true, next: true, previous: true, volume: true },
    ...fields,
  };
}

function paused(since: number): MediaMessage {
  return { ...playing(), state: "paused", paused_since: iso(since) };
}

function card(): HTMLElement | null {
  return panel.element.querySelector(".music-card");
}

function pill(): HTMLElement | null {
  return panel.element.querySelector(".music-pill");
}

function face(): HTMLElement {
  const node = panel.element.querySelector<HTMLElement>(".music-view.shown .music-face");
  if (node === null) throw new Error("no shown face");
  return node;
}

function pointer(target: EventTarget, type: string, x: number, y: number): void {
  const event = new Event(type, { bubbles: true });
  Object.assign(event, { clientX: x, clientY: y, pointerId: 1 });
  target.dispatchEvent(event);
}

function drag(dx: number, dy: number): void {
  const target = face();
  pointer(target, "pointerdown", 200, 200);
  pointer(target, "pointermove", 200 + dx / 2, 200 + dy / 2);
  pointer(target, "pointermove", 200 + dx, 200 + dy);
  pointer(target, "pointerup", 200 + dx, 200 + dy);
}

function volumePanel(): HTMLElement | null {
  return panel.element.querySelector(".music-volume");
}

function openVolume(): void {
  pointer(face(), "pointerdown", 200, 200);
  vi.advanceTimersByTime(600);
  pointer(face(), "pointerup", 200, 200);
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(START);
  sent = [];
  panel = new MusicPanel({ send: (m) => sent.push(m) });
  document.body.append(panel.element);
});

afterEach(() => {
  panel.element.remove();
  vi.useRealTimers();
});

describe("MusicPanel", () => {
  it("shows full card when idle", () => {
    panel.update(playing());
    expect(panel.element.hidden).toBe(false);
    expect(card()?.classList.contains("shown")).toBe(true);
    expect(pill()?.classList.contains("shown")).toBe(false);
    expect(card()?.querySelector(".music-title")?.textContent).toBe("Time Limit");
    expect(card()?.querySelector(".music-artist")?.textContent).toBe("Some Band");
    expect(card()?.querySelector(".music-album")?.textContent).toBe("Soundtrack");
    expect(card()?.querySelector<HTMLImageElement>(".music-art")?.getAttribute("src")).toBe(
      "/media/art/abc123",
    );
  });

  it("switches to pill when busy and back 3 s after idle", () => {
    panel.update(playing());
    panel.setBusy(true);
    expect(pill()?.classList.contains("shown")).toBe(true);
    expect(card()?.classList.contains("shown")).toBe(false);
    panel.setBusy(false);
    vi.advanceTimersByTime(2_999);
    expect(pill()?.classList.contains("shown")).toBe(true);
    panel.setBusy(true);
    panel.setBusy(false);
    vi.advanceTimersByTime(2_999);
    expect(pill()?.classList.contains("shown")).toBe(true);
    vi.advanceTimersByTime(1);
    expect(card()?.classList.contains("shown")).toBe(true);
    expect(pill()?.classList.contains("shown")).toBe(false);
  });

  it("tap sends play_pause", () => {
    panel.update(playing());
    pointer(face(), "pointerdown", 100, 100);
    vi.advanceTimersByTime(200);
    pointer(face(), "pointerup", 104, 103);
    expect(sent).toEqual([{ type: "media_action", action: "play_pause" }]);
  });

  it("swipe left sends next and right sends previous", () => {
    panel.update(playing());
    drag(-80, 10);
    drag(80, -10);
    expect(sent).toEqual([
      { type: "media_action", action: "next" },
      { type: "media_action", action: "previous" },
    ]);
  });

  it("shows the hint behind the card while swiping", () => {
    panel.update(playing());
    const target = face();
    pointer(target, "pointerdown", 200, 200);
    pointer(target, "pointermove", 150, 200);
    expect(panel.element.querySelector(".music-view.shown .music-hint")?.textContent).toBe("Next");
    expect(target.style.transform).toBe("translateX(-50px)");
    pointer(target, "pointermove", 250, 200);
    expect(panel.element.querySelector(".music-view.shown .music-hint")?.textContent).toBe(
      "Previous",
    );
    pointer(target, "pointerup", 250, 200);
    expect(target.style.transform).toBe("");
  });

  it("vertical drag sends nothing", () => {
    panel.update(playing());
    drag(70, 100);
    drag(0, -120);
    expect(sent).toEqual([]);
  });

  it("long press opens volume and minus sends level - 0.05", () => {
    panel.update(playing());
    openVolume();
    expect(sent).toEqual([]);
    const shown = volumePanel();
    expect(shown).not.toBeNull();
    expect(shown?.querySelector(".music-volume-value")?.textContent).toBe("65%");
    expect(shown?.textContent).toContain("Living room");
    shown?.querySelector<HTMLButtonElement>(".music-volume-down")?.click();
    expect(sent).toEqual([{ type: "media_action", action: "volume", level: 0.6 }]);
    shown?.querySelector<HTMLButtonElement>(".music-volume-up")?.click();
    shown?.querySelector<HTMLButtonElement>(".music-volume-up")?.click();
    expect(sent.at(-1)).toEqual({ type: "media_action", action: "volume", level: 0.7 });
    expect(volumePanel()?.querySelector(".music-volume-value")?.textContent).toBe("70%");
  });

  it("volume panel closes after 5 s", () => {
    panel.update(playing());
    openVolume();
    vi.advanceTimersByTime(4_000);
    const shown = volumePanel();
    if (shown === null) throw new Error("no volume panel");
    pointer(shown, "pointerdown", 0, 0);
    vi.advanceTimersByTime(4_999);
    expect(volumePanel()).not.toBeNull();
    vi.advanceTimersByTime(1);
    expect(volumePanel()).toBeNull();
  });

  it("volume panel closes on a tap outside", () => {
    panel.update(playing());
    openVolume();
    panel.element.querySelector<HTMLElement>(".music-scrim")?.click();
    expect(volumePanel()).toBeNull();
  });

  it("a tap on the card while the volume panel is open only closes it", () => {
    panel.update(playing());
    openVolume();
    pointer(face(), "pointerdown", 200, 200);
    pointer(face(), "pointerup", 200, 200);
    expect(volumePanel()).toBeNull();
    expect(sent).toEqual([]);
  });

  it("no long-press volume panel when the player reports no volume", () => {
    panel.update(playing({ volume: null }));
    openVolume();
    expect(volumePanel()).toBeNull();
    expect(sent).toEqual([]);
  });

  it("dragging the volume slider sends at most one level per 150 ms", () => {
    panel.update(playing());
    openVolume();
    const slider = volumePanel()?.querySelector<HTMLElement>(".music-slider");
    if (slider === undefined || slider === null) throw new Error("no slider");
    slider.getBoundingClientRect = () => ({ left: 100, width: 200 }) as DOMRect;
    pointer(slider, "pointerdown", 140, 0);
    pointer(slider, "pointermove", 160, 0);
    pointer(slider, "pointermove", 180, 0);
    expect(sent).toEqual([{ type: "media_action", action: "volume", level: 0.2 }]);
    vi.advanceTimersByTime(150);
    expect(sent.at(-1)).toEqual({ type: "media_action", action: "volume", level: 0.4 });
    pointer(slider, "pointermove", 300, 0);
    pointer(slider, "pointerup", 300, 0);
    vi.advanceTimersByTime(150);
    expect(sent.at(-1)).toEqual({ type: "media_action", action: "volume", level: 1 });
    expect(sent).toHaveLength(3);
  });

  it("swipe ignored when can.next is false", () => {
    panel.update(playing({ can: { pause: true, next: false, previous: true, volume: false } }));
    drag(-80, 0);
    openVolume();
    expect(sent).toEqual([]);
    expect(volumePanel()).toBeNull();
    expect(face().style.transform).toBe("");
  });

  it("paused hides after 10 minutes", () => {
    panel.update(paused(START));
    expect(panel.element.hidden).toBe(false);
    expect(panel.element.classList.contains("paused")).toBe(true);
    vi.setSystemTime(START + 9 * 60_000);
    panel.tick();
    expect(panel.element.hidden).toBe(false);
    vi.setSystemTime(START + 10 * 60_000);
    panel.tick();
    expect(panel.element.hidden).toBe(true);
  });

  it("missing artist and art render no null text", () => {
    panel.update(playing({ artist: null, album: null, art: null, duration: null }));
    const view = card();
    expect(view?.textContent).not.toContain("null");
    expect(view?.querySelector(".music-artist")).toBeNull();
    expect(view?.querySelector(".music-album")).toBeNull();
    expect(view?.querySelector(".music-art")).toBeNull();
    expect(view?.querySelector(".music-progress")).toBeNull();
    expect(view?.querySelector(".music-cover")).not.toBeNull();
  });

  it("hides the art when it fails to load", () => {
    panel.update(playing());
    const art = card()?.querySelector<HTMLImageElement>(".music-art");
    art?.dispatchEvent(new Event("error"));
    expect(art?.hidden).toBe(true);
  });

  it("state none hides", () => {
    expect(panel.element.hidden).toBe(true);
    panel.update(playing());
    expect(panel.element.hidden).toBe(false);
    panel.update({ type: "media", state: "none" });
    expect(panel.element.hidden).toBe(true);
    panel.update(playing());
    panel.disconnected();
    expect(panel.element.hidden).toBe(true);
  });

  it("progress counts forward while playing", () => {
    panel.update(playing());
    const elapsed = () => card()?.querySelector(".music-elapsed")?.textContent;
    expect(elapsed()).toBe("1:12");
    expect(card()?.querySelector(".music-total")?.textContent).toBe("2:57");
    vi.setSystemTime(START + 10_000);
    panel.tick();
    expect(elapsed()).toBe("1:22");
    vi.setSystemTime(START + 600_000);
    panel.tick();
    expect(elapsed()).toBe("2:57");
    panel.update(paused(START));
    vi.setSystemTime(START + 300_000);
    panel.tick();
    expect(elapsed()).toBe("1:12");
  });

  it("gestures do not bubble to the stage", () => {
    const parent = document.createElement("div");
    parent.append(panel.element);
    const bubbled: string[] = [];
    for (const type of ["pointerdown", "pointermove", "pointerup", "click"]) {
      parent.addEventListener(type, () => bubbled.push(type));
    }
    panel.update(playing());
    drag(-80, 0);
    face().click();
    openVolume();
    panel.element.querySelector<HTMLElement>(".music-scrim")?.click();
    expect(bubbled).toEqual([]);
  });
});
