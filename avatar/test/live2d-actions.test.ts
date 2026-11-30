import { describe, expect, it } from "vitest";
import type { Live2DAction } from "../src/protocol";
import { actionFor, horizontalSpan } from "../src/renderers/live2d";

const thinking: Live2DAction = { motion: "Think", expression: "puzzled" };
const speaking: Live2DAction = { motion: null, expression: "smile" };

describe("actionFor", () => {
  it("returns the mapped action", () => {
    expect(actionFor({ thinking, speaking }, "speaking")).toEqual(speaking);
  });

  it("falls back from working to thinking", () => {
    expect(actionFor({ thinking }, "working")).toEqual(thinking);
  });

  it("prefers a mapped working action over thinking", () => {
    const working: Live2DAction = { motion: "Work", expression: null };
    expect(actionFor({ thinking, working }, "working")).toEqual(working);
  });

  it("returns null for an unmapped state", () => {
    expect(actionFor({ thinking }, "listening")).toBeNull();
    expect(actionFor({}, "working")).toBeNull();
  });
});

describe("horizontalSpan", () => {
  it("covers every drawable as fractions of the canvas width", () => {
    const bounds = [
      { x: 300, width: 200 },
      { x: 250, width: 100 },
      { x: 400, width: 350 },
    ];
    expect(horizontalSpan(bounds, 1000)).toEqual({ left: 0.25, right: 0.75 });
  });

  it("falls back to the whole canvas without drawables", () => {
    expect(horizontalSpan([], 1000)).toEqual({ left: 0, right: 1 });
  });
});
