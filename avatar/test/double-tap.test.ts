// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { DoubleTap, stageTaps } from "../src/ui/double-tap";

describe("DoubleTap", () => {
  it("fires on a second tap close in time and place", () => {
    const d = new DoubleTap();
    expect(d.tap(100, 100, 0)).toBe(false);
    expect(d.tap(110, 100, 200)).toBe(true);
  });

  it("starts a new pair with a slow second tap", () => {
    const d = new DoubleTap();
    d.tap(100, 100, 0);
    expect(d.tap(100, 100, 400)).toBe(false);
    expect(d.tap(100, 100, 600)).toBe(true);
  });

  it("does not fire for taps far apart", () => {
    const d = new DoubleTap();
    d.tap(100, 100, 0);
    expect(d.tap(160, 100, 100)).toBe(false);
  });

  it("fires once for a triple tap", () => {
    const d = new DoubleTap();
    expect([d.tap(0, 0, 0), d.tap(0, 0, 100), d.tap(0, 0, 200)]).toEqual([false, true, false]);
  });

  it("forgets a pending tap on reset", () => {
    const d = new DoubleTap();
    d.tap(0, 0, 0);
    d.reset();
    expect(d.tap(0, 0, 100)).toBe(false);
  });
});

describe("stageTaps", () => {
  // A stage whose interrupt succeeds while anything is going on, here once a wake fired
  function setup() {
    let clock = 0;
    let busy = false;
    const calls: string[] = [];
    const onTap = stageTaps({
      interrupt: () => busy,
      cancel: () => calls.push("cancel"),
      wake: () => {
        calls.push("wake");
        busy = true;
      },
      now: () => clock,
    });
    const stage = document.createElement("div");
    const widget = document.createElement("div");
    widget.className = "music";
    const tapAt = (target: Element, at: number) => {
      clock = at;
      onTap(target, 10, 10);
    };
    return { calls, stage, widget, tapAt };
  }

  it("wakes on a double tap on the stage", () => {
    const { calls, stage, tapAt } = setup();
    tapAt(stage, 0);
    tapAt(stage, 200);
    expect(calls).toEqual(["wake"]);
  });

  it("ignores a third quick tap instead of cancelling the listening it started", () => {
    const { calls, stage, tapAt } = setup();
    tapAt(stage, 0);
    tapAt(stage, 150);
    tapAt(stage, 300);
    expect(calls).toEqual(["wake"]);
  });

  it("cancels again with a tap after the quiet window", () => {
    const { calls, stage, tapAt } = setup();
    tapAt(stage, 0);
    tapAt(stage, 150);
    tapAt(stage, 1000);
    expect(calls).toEqual(["wake", "cancel"]);
  });

  it("does not pair a widget tap with a stage tap", () => {
    const { calls, stage, widget, tapAt } = setup();
    tapAt(widget, 0);
    tapAt(stage, 150);
    expect(calls).toEqual([]);
  });
});
