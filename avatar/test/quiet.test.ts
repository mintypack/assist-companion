// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { QuietMessage, QuietSet } from "../src/protocol";
import { QuietPanel } from "../src/ui/quiet";

let sent: QuietSet[];
let panel: QuietPanel;
let host: HTMLElement;

function quiet(on: boolean, until: string | null = null): QuietMessage {
  return { type: "quiet", on, until };
}

function find(selector: string): HTMLElement | null {
  return panel.element.querySelector<HTMLElement>(selector);
}

function shown(selector: string): boolean {
  const node = find(selector);
  return node !== null && !node.hidden;
}

function pointer(target: EventTarget, type: string, x: number, y = 300): void {
  const event = new Event(type, { bubbles: true });
  Object.assign(event, { clientX: x, clientY: y, pointerId: 1 });
  target.dispatchEvent(event);
}

function swipe(target: EventTarget, fromX: number, toX: number): void {
  pointer(target, "pointerdown", fromX);
  pointer(target, "pointermove", (fromX + toX) / 2);
  pointer(target, "pointermove", toX);
  pointer(target, "pointerup", toX);
}

function edge(): HTMLElement {
  const node = find(".quiet-edge");
  if (node === null) throw new Error("no edge zone");
  return node;
}

function open(): void {
  swipe(edge(), 790, 700);
}

function click(selector: string): void {
  const node = find(selector);
  if (node === null) throw new Error(`no ${selector}`);
  node.click();
}

function chip(label: string): HTMLElement {
  const node = [...panel.element.querySelectorAll<HTMLElement>(".quiet-chip")].find(
    (button) => button.textContent === label,
  );
  if (node === undefined) throw new Error(`no chip ${label}`);
  return node;
}

beforeEach(() => {
  vi.useFakeTimers();
  sent = [];
  host = document.createElement("div");
  panel = new QuietPanel({ send: (m) => sent.push(m) });
  host.append(panel.element);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("QuietPanel pill", () => {
  it("shows the end time", () => {
    panel.update(quiet(true, "2026-12-02T15:00:00+07:00"));
    expect(shown(".quiet-pill")).toBe(true);
    expect(find(".quiet-pill")?.textContent).toBe("Quiet until 15:00");
  });

  it("without an end says Quiet", () => {
    panel.update(quiet(true));
    expect(find(".quiet-pill")?.textContent).toBe("Quiet");
  });

  it("is hidden while off", () => {
    panel.update(quiet(true));
    panel.update(quiet(false));
    expect(shown(".quiet-pill")).toBe(false);
  });

  it("is hidden while disconnected", () => {
    panel.update(quiet(true));
    panel.disconnected();
    expect(shown(".quiet-pill")).toBe(false);
    panel.update(quiet(true));
    expect(shown(".quiet-pill")).toBe(true);
  });

  it("opens the sidebar on tap", () => {
    panel.update(quiet(true));
    click(".quiet-pill");
    expect(shown(".quiet-sidebar")).toBe(true);
  });
});

describe("QuietPanel sidebar", () => {
  it("is closed at first, with the handle showing", () => {
    panel.update(quiet(false));
    expect(shown(".quiet-sidebar")).toBe(false);
    expect(shown(".quiet-handle")).toBe(true);
  });

  it("hides the handle while quiet", () => {
    panel.update(quiet(true));
    expect(shown(".quiet-handle")).toBe(false);
  });

  it("opens on a left swipe from the edge", () => {
    panel.update(quiet(false));
    open();
    expect(shown(".quiet-sidebar")).toBe(true);
  });

  it("stays closed on a short move", () => {
    swipe(edge(), 790, 780);
    expect(shown(".quiet-sidebar")).toBe(false);
  });

  it("opens on a click on the edge", () => {
    click(".quiet-edge");
    expect(shown(".quiet-sidebar")).toBe(true);
  });

  it("keeps edge presses from the stage", () => {
    const seen: string[] = [];
    host.addEventListener("pointerdown", () => seen.push("down"));
    pointer(edge(), "pointerdown", 790);
    expect(seen).toEqual([]);
  });

  it("chips send quiet_set with their length", () => {
    panel.update(quiet(false));
    open();
    chip("30 min").click();
    chip("1 hour").click();
    chip("2 hours").click();
    chip("Until I turn it off").click();
    expect(sent).toEqual([
      { type: "quiet_set", on: true, minutes: 30 },
      { type: "quiet_set", on: true, minutes: 60 },
      { type: "quiet_set", on: true, minutes: 120 },
      { type: "quiet_set", on: true },
    ]);
  });

  it("the switch turns quiet mode on and off", () => {
    panel.update(quiet(false));
    open();
    click(".quiet-switch");
    panel.update(quiet(true));
    click(".quiet-switch");
    expect(sent).toEqual([
      { type: "quiet_set", on: true },
      { type: "quiet_set", on: false },
    ]);
    expect(find(".quiet-switch")?.getAttribute("aria-checked")).toBe("true");
  });

  it("taps change nothing until the next quiet message", () => {
    panel.update(quiet(false));
    open();
    click(".quiet-switch");
    expect(find(".quiet-switch")?.getAttribute("aria-checked")).toBe("false");
  });

  it("states the current mode", () => {
    open();
    panel.update(quiet(false));
    expect(find(".quiet-state")?.textContent).toBe("Nova speaks reminders aloud");
    panel.update(quiet(true));
    expect(find(".quiet-state")?.textContent).toBe("Until you turn it off");
    panel.update(quiet(true, "2026-12-02T15:00:00+07:00"));
    expect(find(".quiet-state")?.textContent).toBe("Until 15:00");
  });

  it("closes on a tap on the scrim", () => {
    open();
    click(".quiet-scrim");
    expect(shown(".quiet-sidebar")).toBe(false);
  });

  it("closes on a right swipe", () => {
    open();
    const sidebar = find(".quiet-panel");
    if (sidebar === null) throw new Error("no panel");
    swipe(sidebar, 600, 700);
    expect(shown(".quiet-sidebar")).toBe(false);
  });

  it("closes after 20 s without a touch", () => {
    open();
    vi.advanceTimersByTime(19_000);
    expect(shown(".quiet-sidebar")).toBe(true);
    vi.advanceTimersByTime(1_000);
    expect(shown(".quiet-sidebar")).toBe(false);
  });

  it("a touch inside restarts the 20 s", () => {
    open();
    vi.advanceTimersByTime(15_000);
    const sidebar = find(".quiet-panel");
    if (sidebar === null) throw new Error("no panel");
    pointer(sidebar, "pointerdown", 700);
    vi.advanceTimersByTime(15_000);
    expect(shown(".quiet-sidebar")).toBe(true);
  });
});

describe("QuietPanel layout", () => {
  it("keeps quiet mode in its own section", () => {
    const section = find(".quick-section");
    expect(section?.querySelector(".quiet-switch")).not.toBeNull();
    expect(section?.querySelectorAll(".quiet-chip")).toHaveLength(4);
  });
});
