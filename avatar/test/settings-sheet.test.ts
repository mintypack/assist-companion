// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { attachSettingsSheet } from "../src/ui/settings";

let root: HTMLElement;
let taps: number;
let lastTap: PointerEvent | null;

function pointer(type: string, x: number, y: number): void {
  const event = new Event(type, { bubbles: true });
  Object.assign(event, { clientX: x, clientY: y });
  root.dispatchEvent(event);
}

beforeEach(() => {
  vi.useFakeTimers();
  root = document.createElement("div");
  document.body.append(root);
  taps = 0;
  lastTap = null;
  attachSettingsSheet(root, document.createElement("div"), (event) => {
    taps += 1;
    lastTap = event;
  });
});

afterEach(() => {
  root.remove();
  vi.useRealTimers();
});

describe("attachSettingsSheet short tap", () => {
  it("calls onShortTap on a quick press", () => {
    pointer("pointerdown", 5, 5);
    vi.advanceTimersByTime(200);
    pointer("pointerup", 5, 5);
    expect(taps).toBe(1);
  });

  it("passes the release event to onShortTap", () => {
    pointer("pointerdown", 5, 5);
    pointer("pointerup", 7, 6);
    expect(lastTap?.clientX).toBe(7);
  });

  it("does not call it after a long press, which opens the sheet", () => {
    pointer("pointerdown", 5, 5);
    vi.advanceTimersByTime(1000);
    pointer("pointerup", 5, 5);
    expect(taps).toBe(0);
    expect(root.querySelector(".sheet")?.hasAttribute("hidden")).toBe(false);
  });

  it("does not call it after a drag", () => {
    pointer("pointerdown", 5, 5);
    pointer("pointermove", 50, 5);
    pointer("pointerup", 50, 5);
    expect(taps).toBe(0);
  });

  it("does not count a press on a form control as a tap", () => {
    const input = document.createElement("input");
    root.append(input);
    input.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    input.dispatchEvent(new Event("pointerup", { bubbles: true }));
    expect(taps).toBe(0);
  });
});

describe("attachSettingsSheet closing", () => {
  function open(): HTMLElement {
    pointer("pointerdown", 5, 5);
    vi.advanceTimersByTime(1000);
    pointer("pointerup", 5, 5);
    const sheet = root.querySelector<HTMLElement>(".sheet");
    if (sheet === null) throw new Error("no sheet");
    return sheet;
  }

  function tap(target: Element): void {
    target.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    target.dispatchEvent(new Event("click", { bubbles: true }));
  }

  it("closes on a tap on the backdrop", () => {
    const sheet = open();
    tap(sheet);
    expect(sheet.hidden).toBe(true);
  });

  it("stays open on a tap inside the panel", () => {
    const sheet = open();
    const body = sheet.querySelector(".sheet-body");
    if (body === null) throw new Error("no body");
    tap(body);
    expect(sheet.hidden).toBe(false);
  });

  it("stays open when the long press that opened it ends over the backdrop", () => {
    const sheet = open();
    // The press started on the stage, so its click does not count as a backdrop tap
    sheet.dispatchEvent(new Event("click", { bubbles: true }));
    expect(sheet.hidden).toBe(false);
  });
});
