import { describe, expect, it } from "vitest";
import type { VrmAvatar } from "../src/protocol";
import {
  animationsFor,
  BlinkTimer,
  cameraFit,
  chooseClip,
  cutLines,
  cyclesFor,
  emotionWeight,
  expressionFor,
  extents,
  framingSpans,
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
  const full = (name: string) => ({ name, weight: 1 });

  it("uses the default for a known emotion", () => {
    expect(expressionFor(avatar(), "speaking", "joy")).toEqual(full("happy"));
    expect(expressionFor(avatar(), "speaking", "embarrassed")).toEqual(full("relaxed"));
  });

  it("lets a pack replace one emotion", () => {
    const a = avatar({ emotions: { joy: { expression: "smile", animations: [] } } });
    expect(expressionFor(a, "speaking", "joy")).toEqual(full("smile"));
    expect(expressionFor(a, "speaking", "sad")).toEqual(full("sad"));
  });

  it("keeps the default when the entry only has an animation", () => {
    const a = avatar({ emotions: { joy: { expression: null, animations: ["/w.vrma"] } } });
    expect(expressionFor(a, "speaking", "joy")).toEqual(full("happy"));
  });

  it("turns an emotion off with neutral", () => {
    const a = avatar({ emotions: { joy: { expression: "neutral", animations: [] } } });
    expect(expressionFor(a, "speaking", "joy")).toBeNull();
  });

  it("falls back to the state, working to thinking", () => {
    const a = avatar({ states: { thinking: { expression: "relaxed", animations: [] } } });
    expect(expressionFor(a, "working", "confused")).toEqual(full("relaxed"));
    expect(expressionFor(a, "working", "neutral")).toEqual(full("relaxed"));
  });

  it("is null with nothing mapped", () => {
    expect(expressionFor(avatar(), "idle", "neutral")).toBeNull();
    expect(expressionFor(avatar(), "idle", "confused")).toBeNull();
  });

  it("shows a light talking face during neutral replies", () => {
    expect(expressionFor(avatar(), "speaking", "neutral")).toEqual({
      name: "relaxed",
      weight: 0.3,
    });
  });

  it("lets a pack replace or turn off the talking face", () => {
    const smile = avatar({ states: { speaking: { expression: "smile", animations: [] } } });
    expect(expressionFor(smile, "speaking", "neutral")).toEqual(full("smile"));
    const off = avatar({ states: { speaking: { expression: "neutral", animations: [] } } });
    expect(expressionFor(off, "speaking", "neutral")).toBeNull();
  });
});

describe("animationsFor", () => {
  const map = { thinking: { expression: null, animations: ["/t.vrma", "/u.vrma"] } };

  it("returns the mapped clips and falls back from working to thinking", () => {
    expect(animationsFor(map, "thinking")).toEqual(["/t.vrma", "/u.vrma"]);
    expect(animationsFor(map, "working")).toEqual(["/t.vrma", "/u.vrma"]);
  });

  it("is empty when missing", () => {
    expect(animationsFor(map, "idle")).toEqual([]);
    expect(animationsFor({ idle: { expression: "x", animations: [] } }, "idle")).toEqual([]);
  });
});

describe("chooseClip", () => {
  it("is null without clips", () => {
    expect(chooseClip([], null, () => 0)).toBeNull();
  });

  it("repeats the only clip", () => {
    expect(chooseClip(["a"], "a", () => 0.5)).toBe("a");
  });

  it("never picks the last clip again when there are others", () => {
    for (const r of [0, 0.5, 0.999]) {
      expect(chooseClip(["a", "b", "c"], "b", () => r)).not.toBe("b");
    }
  });

  it("covers every other clip across the random range", () => {
    const picks = [0, 0.5, 0.999].map((r) => chooseClip(["a", "b", "c"], "b", () => r));
    expect(new Set(picks)).toEqual(new Set(["a", "c"]));
  });
});

describe("cyclesFor", () => {
  it("plays whole cycles for at least eight seconds", () => {
    expect(cyclesFor(10)).toBe(1);
    expect(cyclesFor(2)).toBe(4);
    expect(cyclesFor(3)).toBe(3);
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

  // A model whose every framing has the same width.
  function box(minX: number, maxX: number, top: number, bottom: number) {
    const span = { minX, maxX };
    return { top, bottom, spans: { full: span, knees: span, bust: span } };
  }

  // Screen position of a world point on the model plane for a camera fit.
  function project(
    fit: { x: number; y: number; distance: number },
    wx: number,
    wy: number,
    size = view,
  ) {
    const visible = 2 * fit.distance * Math.tan((fov * Math.PI) / 360);
    const scale = size.height / visible;
    return { x: size.width / 2 + (wx - fit.x) * scale, y: size.height / 2 - (wy - fit.y) * scale };
  }

  it("hangs a full model below the top margin, centred", () => {
    const model = box(-0.25, 0.25, 1.6, 0);
    const fit = cameraFit(area, "full", null, model, view, fov);
    expect(project(fit, 0, model.top).y).toBeCloseTo(0.04 * 800);
    expect(project(fit, 0, model.bottom).y).toBeCloseTo(800 - 0.03 * 800);
    expect(fit.x).toBeCloseTo(0);
  });

  it("fills more of the area for a chibi bust, keeping the top margin", () => {
    const model = box(-0.15, 0.15, 0.5, 0);
    const cuts = { knees: 0.82, bust: 0.59 };
    const full = cameraFit(area, "full", cuts, model, view, fov);
    const bust = cameraFit(area, "bust", cuts, model, view, fov);
    expect(project(bust, 0, model.top).y).toBeCloseTo(0.04 * 800);
    expect(bust.distance).toBeLessThan(full.distance);
  });

  it("shows the full body when the cuts are unknown", () => {
    const model = box(-0.25, 0.25, 1.6, 0);
    expect(cameraFit(area, "bust", null, model, view, fov)).toEqual(
      cameraFit(area, "full", null, model, view, fov),
    );
  });

  it("fits only the width of the part a portrait bust shows", () => {
    const portrait = { width: 800, height: 1280 };
    const tall = { x: 0, y: 0, width: 800, height: 1280 };
    // Hair flares wide near the knees but the head and shoulders are narrow.
    const model = {
      top: 1.6,
      bottom: 0,
      spans: {
        full: { minX: -0.6, maxX: 0.6 },
        knees: { minX: -0.5, maxX: 0.5 },
        bust: { minX: -0.12, maxX: 0.12 },
      },
    };
    const cuts = { knees: 0.66, bust: 0.3 };
    const full = cameraFit(tall, "full", cuts, model, portrait, fov);
    const bust = cameraFit(tall, "bust", cuts, model, portrait, fov);
    expect(bust.distance).toBeLessThan(full.distance / 2);
    expect(project(bust, 0, model.top, portrait).y).toBeCloseTo(0.04 * 1280);
    expect(project(bust, 0, model.top - 0.3 * 1.6, portrait).y).toBeCloseTo(1280);
  });
});

describe("extents", () => {
  const points = [-0.6, 0.2, 0.6, 0.3, -0.2, 1.5, 0.25, 1.2, 0, 1.6];

  it("measures each framing above its cut line", () => {
    expect(extents(points, { knee: 0.5, chest: 1.3 })).toEqual({
      top: 1.6,
      bottom: 0.2,
      spans: {
        full: { minX: -0.6, maxX: 0.6 },
        knees: { minX: -0.2, maxX: 0.25 },
        bust: { minX: -0.2, maxX: 0 },
      },
    });
  });

  it("uses the full width without cut lines", () => {
    const result = extents(points, { knee: null, chest: null });
    expect(result.spans.bust).toEqual(result.spans.full);
    expect(result.spans.knees).toEqual(result.spans.full);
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

describe("emotionWeight", () => {
  it("lowers a mouth-overriding emotion for the whole reply, not per syllable", () => {
    expect(emotionWeight(1, true, true)).toBe(0.4);
  });

  it("keeps the emotion when it leaves the mouth alone or she is not speaking", () => {
    expect(emotionWeight(1, true, false)).toBe(1);
    expect(emotionWeight(1, false, true)).toBe(1);
    expect(emotionWeight(0.3, true, true)).toBe(0.3);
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

describe("framingSpans", () => {
  const mesh = {
    top: 1.6,
    bottom: 0,
    spans: {
      full: { minX: -0.6, maxX: 0.6 },
      knees: { minX: -0.55, maxX: 0.55 },
      bust: { minX: -0.45, maxX: 0.45 },
    },
  };
  // The part driven by humanoid bones: no hair.
  const body = {
    top: 1.6,
    bottom: 0,
    spans: {
      full: { minX: -0.3, maxX: 0.3 },
      knees: { minX: -0.25, maxX: 0.27 },
      bust: { minX: -0.15, maxX: 0.16 },
    },
  };

  it("fits the whole mesh for full and the body for knees and bust", () => {
    expect(framingSpans(mesh, body)).toEqual({
      full: mesh.spans.full,
      knees: body.spans.knees,
      bust: body.spans.bust,
    });
  });

  it("uses the mesh when no vertex follows a humanoid bone", () => {
    const empty = {
      top: -Infinity,
      bottom: Infinity,
      spans: extents([], { knee: 1, chest: 1 }).spans,
    };
    expect(framingSpans(mesh, empty)).toEqual(mesh.spans);
  });
});
