// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import type { LookEvent } from "../src/bridge";
import { type LookActions, LookOverlay } from "../src/ui/look";

let look: LookOverlay;
let actions: {
  rect: Mock<LookActions["rect"]>;
  switch: Mock<LookActions["switch"]>;
  cancel: Mock<LookActions["cancel"]>;
};

function state(over: Partial<Extract<LookEvent, { kind: "state" }>> = {}): LookEvent {
  return { kind: "state", id: "l1", camera: "front", countdownS: 3, switchMs: 10_000, ...over };
}

function find(selector: string): HTMLElement | null {
  return look.element.querySelector(selector);
}

function count(): string {
  return find(".look-count")?.textContent ?? "";
}

function switchButton(): HTMLButtonElement {
  return find(".look-switch") as HTMLButtonElement;
}

beforeEach(() => {
  vi.useFakeTimers();
  actions = {
    rect: vi.fn<LookActions["rect"]>(),
    switch: vi.fn<LookActions["switch"]>(),
    cancel: vi.fn<LookActions["cancel"]>(),
  };
  look = new LookOverlay(actions);
  document.body.append(look.element);
});

afterEach(() => {
  look.element.remove();
  vi.useRealTimers();
});

describe("LookOverlay", () => {
  it("state_shows_preview_box_chip_and_countdown", () => {
    expect(look.element.hidden).toBe(true);
    look.update(state());
    expect(look.element.hidden).toBe(false);
    expect(look.element.classList.contains("counting")).toBe(true);
    expect(look.element.textContent).toContain("Hold it up to the camera");
    expect(find(".look-camera")?.textContent).toBe("Front camera");
    expect(find(".look-preview")).not.toBeNull();
    expect(count()).toBe("3");
    vi.advanceTimersByTime(1000);
    expect(count()).toBe("2");
    vi.advanceTimersByTime(2000);
    expect(count()).toBe("");
  });

  it("back_camera_has_its_own_chip_and_label", () => {
    look.update(state({ camera: "back" }));
    expect(look.element.textContent).toContain("Point the back of the tablet at it");
    expect(find(".look-camera")?.textContent).toBe("Back camera");
    expect(switchButton().textContent).toBe("Switch to front camera");
  });

  it("reports_rect_on_state_and_again_on_resize", () => {
    look.update(state());
    expect(actions.rect).toHaveBeenCalledTimes(1);
    const call = actions.rect.mock.calls[0];
    expect(call?.[0]).toBe("l1");
    expect(Object.keys(call?.[1] ?? {}).sort()).toEqual(["height", "width", "x", "y"]);
    window.dispatchEvent(new Event("resize"));
    expect(actions.rect).toHaveBeenCalledTimes(2);
    look.clear();
    window.dispatchEvent(new Event("resize"));
    expect(actions.rect).toHaveBeenCalledTimes(2);
  });

  it("switch_shown_until_switch_ms_then_hidden", () => {
    look.update(state({ switchMs: 5_000 }));
    expect(switchButton().hidden).toBe(false);
    expect(switchButton().textContent).toBe("Switch to back camera");
    switchButton().click();
    expect(actions.switch).toHaveBeenCalledWith("l1");
    vi.advanceTimersByTime(5_000);
    expect(switchButton().hidden).toBe(true);
  });

  it("switch_never_shown_when_switch_ms_is_zero", () => {
    look.update(state({ switchMs: 0 }));
    expect(switchButton().hidden).toBe(true);
  });

  it("new_state_restarts_countdown", () => {
    look.update(state());
    vi.advanceTimersByTime(2000);
    expect(count()).toBe("1");
    look.update(state({ camera: "back" }));
    expect(count()).toBe("3");
    expect(find(".look-camera")?.textContent).toBe("Back camera");
  });

  it("cancel_button_calls_cancel", () => {
    look.update(state());
    (find(".look-cancel") as HTMLButtonElement).click();
    expect(actions.cancel).toHaveBeenCalledWith("l1");
  });

  it("captured_shows_sent_and_hides_buttons", () => {
    look.update(state());
    look.update({ kind: "captured", id: "l1" });
    expect(look.element.classList.contains("captured")).toBe(true);
    expect(look.element.classList.contains("counting")).toBe(false);
    expect(find(".look-sent")?.hidden).toBe(false);
    // The row keeps its space (hidden by CSS visibility), so the preview box does not move under
    // the frozen frame
    expect(find(".look-buttons")?.hidden).toBe(false);
    expect(count()).toBe("");
  });

  it("abort_cancels_the_running_look_and_clears", () => {
    look.update(state());
    look.abort();
    expect(actions.cancel).toHaveBeenCalledWith("l1");
    expect(look.element.hidden).toBe(true);
    look.abort();
    expect(actions.cancel).toHaveBeenCalledTimes(1);
  });

  it("look_end_clears", () => {
    look.update(state());
    look.update({ kind: "end", id: "l1" });
    expect(look.element.hidden).toBe(true);
    expect(look.element.classList.contains("counting")).toBe(false);
  });

  it("ignores_events_for_another_look", () => {
    look.update(state());
    look.update({ kind: "end", id: "other" });
    look.update({ kind: "captured", id: "other" });
    expect(look.element.hidden).toBe(false);
    expect(look.element.classList.contains("counting")).toBe(true);
  });

  it("clears_after_20_seconds_restarted_by_each_state", () => {
    look.update(state());
    vi.advanceTimersByTime(15_000);
    look.update(state({ camera: "back" }));
    vi.advanceTimersByTime(19_999);
    expect(look.element.hidden).toBe(false);
    vi.advanceTimersByTime(1);
    expect(look.element.hidden).toBe(true);
  });
});
