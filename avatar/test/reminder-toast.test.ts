// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { NotifyMessage } from "../src/protocol";
import { ReminderToast } from "../src/ui/reminder-toast";

let host: HTMLElement;
let toast: ReminderToast;

function notify(ids: string[], texts: string[], kind: "reminder" | "timer" = "reminder") {
  const message: NotifyMessage = { type: "notify", kind, ids, texts };
  toast.notify(message);
}

// Toasts in the DOM that are not on their way out.
function shown(): HTMLElement[] {
  return [...host.querySelectorAll<HTMLElement>(".reminder-toast:not(.leaving)")];
}

function lines(): string[] {
  return [...host.querySelectorAll(".reminder-toast:not(.leaving) p")].map(
    (p) => p.textContent ?? "",
  );
}

beforeEach(() => {
  vi.useFakeTimers();
  host = document.createElement("div");
  toast = new ReminderToast(host);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("ReminderToast", () => {
  it("shows the toast on a stage that does not speak after 1500 ms", () => {
    notify(["r1", "r2"], ["Call mum", "Water the plants"]);
    vi.advanceTimersByTime(1400);
    expect(shown()).toEqual([]);
    vi.advanceTimersByTime(100);
    expect(lines()).toEqual(["Reminder: Call mum", "Reminder: Water the plants"]);
  });

  it("shows nothing when thinking arrives within 1500 ms", () => {
    notify(["r1"], ["Call mum"]);
    vi.advanceTimersByTime(800);
    toast.thinking();
    vi.advanceTimersByTime(2000);
    expect(shown()).toEqual([]);
  });

  it("ignores timers", () => {
    notify(["t1"], ["Tea"], "timer");
    vi.advanceTimersByTime(2000);
    expect(shown()).toEqual([]);
  });

  it("fades out after 60 s", () => {
    notify(["r1"], ["Call mum"]);
    vi.advanceTimersByTime(1500);
    vi.advanceTimersByTime(59_900);
    expect(shown()).toHaveLength(1);
    vi.advanceTimersByTime(100);
    expect(shown()).toEqual([]);
    vi.advanceTimersByTime(1000);
    expect(host.querySelector(".reminder-toast")).toBeNull();
  });

  it("dismisses on tap without the tap reaching the page", () => {
    const parent = document.createElement("div");
    parent.append(host);
    const bubbled: string[] = [];
    for (const type of ["pointerdown", "pointerup", "click"]) {
      parent.addEventListener(type, () => bubbled.push(type));
    }
    notify(["r1"], ["Call mum"]);
    vi.advanceTimersByTime(1500);
    const node = shown()[0] as HTMLElement;
    node.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    node.dispatchEvent(new Event("pointerup", { bubbles: true }));
    node.click();
    expect(shown()).toEqual([]);
    expect(bubbled).toEqual([]);
  });

  it("does not stack a repeated notify, and new ids replace the content", () => {
    notify(["r1"], ["Call mum"]);
    vi.advanceTimersByTime(1500);
    notify(["r1"], ["Call mum"]);
    vi.advanceTimersByTime(1500);
    expect(shown()).toHaveLength(1);
    expect(lines()).toEqual(["Reminder: Call mum"]);
    notify(["r2"], ["Bins"]);
    vi.advanceTimersByTime(1500);
    expect(shown()).toHaveLength(1);
    expect(lines()).toEqual(["Reminder: Bins"]);
  });
});
