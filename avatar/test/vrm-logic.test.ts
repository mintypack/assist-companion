import { describe, expect, it } from "vitest";
import type { VrmAvatar } from "../src/protocol";
import {
  animationFor,
  BlinkTimer,
  cameraFit,
  cutLines,
  expressionFor,
  mouthWeights,
  nextAnimation,
  smooth,
} from "../src/renderers/vrm-logic";

function avatar(parts: Partial<VrmAvatar> = {}): VrmAvatar {
  return {
    kind: "vrm",
    model: "/m.vrm",
    states: {},
    emotions: {},
    framing: { landscape: "full", portrait: "full" },
    ...parts,
  };
}

describe("expressionFor", () => {
  it("uses the default for a known emotion", () => {
    expect(expressionFor(avatar(), "speaking", "joy")).toBe("happy");
    expect(expressionFor(avatar(), "speaking", "embarrassed")).toBe("relaxed");
  });

  it("lets a pack replace one emotion", () => {
    const a = avatar({ emotions: { joy: { expression: "smile", animation: null } } });
    expect(expressionFor(a, "speaking", "joy")).toBe("smile");
    expect(expressionFor(a, "speaking", "sad")).toBe("sad");
  });

  it("keeps the default when the entry only has an animation", () => {
    const a = avatar({ emotions: { joy: { expression: null, animation: "/w.vrma" } } });
    expect(expressionFor(a, "speaking", "joy")).toBe("happy");
  });

  it("turns an emotion off with neutral", () => {
    const a = avatar({ emotions: { joy: { expression: "neutral", animation: null } } });
    expect(expressionFor(a, "speaking", "joy")).toBeNull();
  });

  it("falls back to the state, working to thinking", () => {
    const a = avatar({ states: { thinking: { expression: "relaxed", animation: null } } });
    expect(expressionFor(a, "working", "confused")).toBe("relaxed");
    expect(expressionFor(a, "working", "neutral")).toBe("relaxed");
  });

  it("is null with nothing mapped", () => {
    expect(expressionFor(avatar(), "idle", "neutral")).toBeNull();
    expect(expressionFor(avatar(), "idle", "confused")).toBeNull();
  });
});

describe("animationFor", () => {
  const map = { thinking: { expression: null, animation: "/t.vrma" } };

  it("returns the mapped clip and falls back from working to thinking", () => {
    expect(animationFor(map, "thinking")).toBe("/t.vrma");
    expect(animationFor(map, "working")).toBe("/t.vrma");
  });

  it("is null when missing", () => {
    expect(animationFor(map, "idle")).toBeNull();
    expect(animationFor({ idle: { expression: "x", animation: null } }, "idle")).toBeNull();
  });
});

describe("cutLines", () => {
  it("measures from the top for a normal model", () => {
    const cuts = cutLines({ top: 1.55, bottom: 0 }, { knee: 0.541, chest: 1.127 });
    expect(cuts?.knees).toBeCloseTo((1.55 - 0.541) / 1.55);
    expect(cuts?.bust).toBeCloseTo((1.55 - 1.127) / 1.55);
  });

  it("keeps a chibi head in the bust cut", () => {
    const cuts = cutLines({ top: 0.5, bottom: 0 }, { knee: 0.092, chest: 0.205 });
    expect(cuts?.bust).toBeCloseTo(0.59);
  });

  it("is null when a bone is missing", () => {
    expect(cutLines({ top: 1, bottom: 0 }, { knee: null, chest: 0.5 })).toBeNull();
    expect(cutLines({ top: 1, bottom: 0 }, { knee: 0.3, chest: null })).toBeNull();
  });
});

describe("cameraFit", () => {
  const view = { width: 1000, height: 800 };
  const area = { x: 0, y: 0, width: 1000, height: 800 };
  const fov = 20;

  // Screen position of a world point on the model plane for a camera fit.
  function project(fit: { x: number; y: number; distance: number }, wx: number, wy: number) {
    const visible = 2 * fit.distance * Math.tan((fov * Math.PI) / 360);
    const scale = view.height / visible;
    return { x: view.width / 2 + (wx - fit.x) * scale, y: view.height / 2 - (wy - fit.y) * scale };
  }

  it("hangs a full model below the top margin, centred", () => {
    const model = { minX: -0.25, maxX: 0.25, top: 1.6, bottom: 0 };
    const fit = cameraFit(area, "full", null, model, view, fov);
    expect(project(fit, 0, model.top).y).toBeCloseTo(0.04 * 800);
    expect(project(fit, 0, model.bottom).y).toBeCloseTo(800 - 0.03 * 800);
    expect(fit.x).toBeCloseTo(0);
  });

  it("fills more of the area for a chibi bust, keeping the top margin", () => {
    const model = { minX: -0.15, maxX: 0.15, top: 0.5, bottom: 0 };
    const cuts = { knees: 0.82, bust: 0.59 };
    const full = cameraFit(area, "full", cuts, model, view, fov);
    const bust = cameraFit(area, "bust", cuts, model, view, fov);
    expect(project(bust, 0, model.top).y).toBeCloseTo(0.04 * 800);
    expect(bust.distance).toBeLessThan(full.distance);
  });

  it("shows the full body when the cuts are unknown", () => {
    const model = { minX: -0.25, maxX: 0.25, top: 1.6, bottom: 0 };
    expect(cameraFit(area, "bust", null, model, view, fov)).toEqual(
      cameraFit(area, "full", null, model, view, fov),
    );
  });
});

describe("BlinkTimer", () => {
  it("blinks after the shortest gap with rand 0", () => {
    const blink = new BlinkTimer(() => 0);
    expect(blink.next(0)).toBe(0);
    expect(blink.next(1999)).toBe(0);
    expect(blink.next(2075)).toBeCloseTo(1);
    expect(blink.next(2150)).toBe(0);
    expect(blink.next(2200)).toBe(0);
  });

  it("waits the longest gap with rand 1", () => {
    const blink = new BlinkTimer(() => 1);
    blink.next(0);
    expect(blink.next(5999)).toBe(0);
    expect(blink.next(6075)).toBeCloseTo(1);
  });
});

describe("smooth", () => {
  it("covers half the distance in one half-life", () => {
    expect(smooth(0, 1, 100, 100)).toBeCloseTo(0.5);
  });

  it("does not move without time", () => {
    expect(smooth(0.3, 1, 0, 100)).toBe(0.3);
  });
});

describe("mouthWeights", () => {
  it("lowers a mouth-overriding emotion while talking", () => {
    expect(mouthWeights(0.8, 1, true)).toEqual({ aa: 0.8, emotion: 0.4 });
  });

  it("keeps the emotion when it leaves the mouth alone or the mouth is shut", () => {
    expect(mouthWeights(0.8, 1, false)).toEqual({ aa: 0.8, emotion: 1 });
    expect(mouthWeights(0, 1, true)).toEqual({ aa: 0, emotion: 1 });
  });
});

describe("nextAnimation", () => {
  it("plays an unfinished emotion clip once", () => {
    expect(nextAnimation("/lean.vrma", "/wave.vrma", false)).toEqual({
      clip: "/wave.vrma",
      loop: false,
    });
  });

  it("loops the state clip after the emotion clip", () => {
    expect(nextAnimation("/lean.vrma", "/wave.vrma", true)).toEqual({
      clip: "/lean.vrma",
      loop: true,
    });
  });

  it("plays nothing without clips", () => {
    expect(nextAnimation(null, null, false)).toEqual({ clip: null, loop: false });
  });
});
