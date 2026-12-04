import { describe, expect, it } from "vitest";
import { DoubleTap } from "../src/ui/double-tap";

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
