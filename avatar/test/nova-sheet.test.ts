import { readFileSync } from "node:fs";
import { inflateSync } from "node:zlib";
import { describe, expect, it } from "vitest";
import { encodePng } from "../scripts/png.ts";
import { parseSheet } from "../src/renderers/aseprite";

const avatarDir = new URL("../../examples/characters/default/avatar/", import.meta.url);
const json = JSON.parse(new TextDecoder().decode(readFileSync(new URL("nova.json", avatarDir))));
const png = readFileSync(new URL("nova.png", avatarDir));

const TAGS = [
  "idle",
  "idle-look",
  "idle-stretch",
  "listening",
  "thinking",
  "working",
  "speaking",
  "speaking.joy",
  "speaking.surprise",
  "idle.joy",
  "idle.surprise",
];

function readUint32(bytes: Uint8Array, offset: number): number {
  return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength).getUint32(offset);
}

describe("Nova sprite sheet", () => {
  it("parses with every tag and three-frame speaking tags", () => {
    const sheet = parseSheet(json);
    expect(sheet.image).toBe("nova.png");
    for (const name of TAGS) expect(sheet.tags.has(name), name).toBe(true);
    for (const name of ["speaking", "speaking.joy", "speaking.surprise"]) {
      expect(sheet.tags.get(name)?.length, name).toBe(3);
    }
  });

  it("keeps frames within the grid plus outline, with positive durations", () => {
    const sheet = parseSheet(json);
    expect(sheet.frames.length).toBeGreaterThan(0);
    for (const frame of sheet.frames) {
      expect(frame.w).toBeLessThanOrEqual(34);
      expect(frame.h).toBeLessThanOrEqual(38);
      expect(frame.duration).toBeGreaterThan(0);
    }
  });

  it("has a PNG whose header size matches meta.size", () => {
    expect([...png.subarray(0, 8)]).toEqual([137, 80, 78, 71, 13, 10, 26, 10]);
    expect(new TextDecoder().decode(png.subarray(12, 16))).toBe("IHDR");
    expect(readUint32(png, 16)).toBe(json.meta.size.w);
    expect(readUint32(png, 20)).toBe(json.meta.size.h);
  });
});

describe("encodePng", () => {
  it("writes RGBA scanlines with a filter byte per row", () => {
    const rgba = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]);
    const out = encodePng(2, 2, rgba);
    expect(readUint32(out, 16)).toBe(2);
    expect(readUint32(out, 20)).toBe(2);
    expect([...out.subarray(24, 29)]).toEqual([8, 6, 0, 0, 0]);
    const idatLength = readUint32(out, 33);
    expect(new TextDecoder().decode(out.subarray(37, 41))).toBe("IDAT");
    const raw = inflateSync(out.subarray(41, 41 + idatLength));
    expect([...raw]).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8, 0, 9, 10, 11, 12, 13, 14, 15, 16]);
    expect(new TextDecoder().decode(out.subarray(out.length - 8, out.length - 4))).toBe("IEND");
  });
});
