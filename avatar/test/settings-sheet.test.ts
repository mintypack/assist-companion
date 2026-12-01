// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { attachSettingsSheet } from "../src/ui/settings";

let root: HTMLElement;
let taps: number;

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
  attachSettingsSheet(root, document.createElement("div"), () => {
    taps += 1;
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
