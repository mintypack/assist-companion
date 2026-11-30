import { describe, expect, it } from "vitest";
import { downsampleTo16k } from "../src/resample";

describe("downsampleTo16k", () => {
  it("gives a third of the samples from 48 kHz", () => {
    expect(downsampleTo16k(new Float32Array(480), 48000)).toHaveLength(160);
  });

  it("scales a constant 0.5 to about 16384", () => {
    const out = downsampleTo16k(new Float32Array(480).fill(0.5), 48000);
    for (const value of out) {
      expect(Math.abs(value - 16384)).toBeLessThanOrEqual(1);
    }
  });

  it("clamps values above 1 to 32767 and below -1 to -32767", () => {
    expect(Array.from(downsampleTo16k(new Float32Array(3).fill(1.7), 48000))).toEqual([32767]);
    expect(Array.from(downsampleTo16k(new Float32Array(3).fill(-2), 48000))).toEqual([-32767]);
  });

  it("averages each block", () => {
    const input = new Float32Array([0, 0.5, 1, 1, 1, 1]);
    expect(Array.from(downsampleTo16k(input, 48000))).toEqual([16384, 32767]);
  });

  it("handles a rate that is not a whole multiple", () => {
    expect(downsampleTo16k(new Float32Array(4410), 44100)).toHaveLength(1600);
  });

  it("passes 16 kHz through", () => {
    expect(Array.from(downsampleTo16k(new Float32Array([0.25, -0.25]), 16000))).toEqual([
      8192, -8192,
    ]);
  });
});
