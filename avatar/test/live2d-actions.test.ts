import { describe, expect, it } from "vitest";
import type { Live2DAction } from "../src/protocol";
import { actionFor } from "../src/renderers/live2d";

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
