import { describe, expect, it } from "vitest";
import { parseSheet, resolveTags } from "../src/renderers/aseprite";
import { isMouthDriven, mouthFrameIndex, snapScale } from "../src/renderers/sprites";

const frameA = { frame: { x: 0, y: 0, w: 32, h: 36 }, duration: 100 };
const frameB = { frame: { x: 32, y: 0, w: 32, h: 36 }, duration: 200 };
const tags = [
  { name: "idle", from: 0, to: 1, direction: "forward" },
  { name: "speaking", from: 1, to: 1, direction: "forward" },
];

describe("parseSheet", () => {
  it("parses array and hash frames to the same sheet", () => {
    const meta = { image: "nova.png", frameTags: tags };
    const fromArray = parseSheet({ frames: [frameA, frameB], meta });
    const fromHash = parseSheet({
      frames: { "nova 0.aseprite": frameA, "nova 1.aseprite": frameB },
      meta,
    });
    expect(fromHash).toEqual(fromArray);
    expect(fromArray.image).toBe("nova.png");
    expect(fromArray.frames[1]).toEqual({ x: 32, y: 0, w: 32, h: 36, duration: 200 });
    expect(fromArray.tags.get("idle")).toEqual([0, 1]);
  });

  it("orders frames for each direction", () => {
    const frames = [0, 1, 2, 3, 4, 5].map(() => frameA);
    const sheet = parseSheet({
      frames,
      meta: {
        image: "a.png",
        frameTags: [
          { name: "f", from: 3, to: 5, direction: "forward" },
          { name: "r", from: 3, to: 5, direction: "reverse" },
          { name: "p", from: 3, to: 5, direction: "pingpong" },
          { name: "pr", from: 3, to: 5, direction: "pingpong_reverse" },
          { name: "single", from: 2, to: 2, direction: "pingpong" },
        ],
      },
    });
    expect(sheet.tags.get("f")).toEqual([3, 4, 5]);
    expect(sheet.tags.get("r")).toEqual([5, 4, 3]);
    expect(sheet.tags.get("p")).toEqual([3, 4, 5, 4]);
    expect(sheet.tags.get("pr")).toEqual([5, 4, 3, 4]);
    expect(sheet.tags.get("single")).toEqual([2]);
  });

  it("rejects a tag range outside the frames", () => {
    const meta = { image: "a.png", frameTags: [{ name: "idle", from: 0, to: 2 }] };
    expect(() => parseSheet({ frames: [frameA, frameB], meta })).toThrow(/range 0-2/);
  });

  it("rejects a non-numeric duration", () => {
    const bad = { frame: { x: 0, y: 0, w: 1, h: 1 }, duration: "100" };
    expect(() => parseSheet({ frames: [bad], meta: { image: "a.png" } })).toThrow(/duration/);
  });

  it("rejects input that is not an Aseprite export", () => {
    expect(() => parseSheet({})).toThrow();
  });
});

describe("resolveTags", () => {
  it("falls back from an emotion variant to the state tag", () => {
    expect(resolveTags(new Set(["speaking", "idle"]), "speaking", "joy")).toEqual(["speaking"]);
  });

  it("falls back from working to thinking", () => {
    expect(resolveTags(new Set(["thinking", "idle"]), "working", "neutral")).toEqual(["thinking"]);
  });

  it("returns idle and its variants for idle", () => {
    const set = new Set(["idle", "idle-look", "idle-stretch", "speaking"]);
    expect(resolveTags(set, "idle", "neutral")).toEqual(["idle", "idle-look", "idle-stretch"]);
  });

  it("prefers the emotion variant", () => {
    expect(resolveTags(new Set(["idle", "idle.joy"]), "idle", "joy")).toEqual(["idle.joy"]);
  });

  it("falls back to the idle set for a state with no tag", () => {
    const set = new Set(["idle", "idle-look"]);
    expect(resolveTags(set, "listening", "neutral")).toEqual(["idle", "idle-look"]);
  });

  it("returns nothing when no tag matches", () => {
    expect(resolveTags(new Set(["speaking"]), "idle", "neutral")).toEqual([]);
  });
});

describe("mouthFrameIndex", () => {
  it("maps levels to closed, half and open", () => {
    expect(mouthFrameIndex(0)).toBe(0);
    expect(mouthFrameIndex(0.14)).toBe(0);
    expect(mouthFrameIndex(0.15)).toBe(1);
    expect(mouthFrameIndex(0.44)).toBe(1);
    expect(mouthFrameIndex(0.45)).toBe(2);
    expect(mouthFrameIndex(1)).toBe(2);
  });
});

describe("snapScale", () => {
  it("floors scales of at least 1 and keeps smaller ones", () => {
    expect(snapScale(2.79)).toBe(2);
    expect(snapScale(1)).toBe(1);
    expect(snapScale(0.6)).toBe(0.6);
  });
});

describe("isMouthDriven", () => {
  it("applies to speaking tags with exactly three frames", () => {
    expect(isMouthDriven("speaking", 3)).toBe(true);
    expect(isMouthDriven("speaking.joy", 3)).toBe(true);
    expect(isMouthDriven("speaking", 4)).toBe(false);
    expect(isMouthDriven("idle", 3)).toBe(false);
    expect(isMouthDriven(undefined, 3)).toBe(false);
  });
});
