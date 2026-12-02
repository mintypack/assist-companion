import { describe, expect, it } from "vitest";
import { characterArea, effectiveFraming, orientation, placement } from "../src/layout";

describe("orientation", () => {
  it("is landscape when width is at least height", () => {
    expect(orientation(1000, 600)).toBe("landscape");
    expect(orientation(600, 600)).toBe("landscape");
    expect(orientation(600, 1000)).toBe("portrait");
  });
});

describe("characterArea", () => {
  it("fills the view without a card", () => {
    expect(characterArea({ width: 1000, height: 600 }, false)).toEqual({
      x: 0,
      y: 0,
      width: 1000,
      height: 600,
    });
  });

  it("leaves the right 56 percent to a card in landscape", () => {
    expect(characterArea({ width: 1000, height: 600 }, true)).toEqual({
      x: 0,
      y: 0,
      width: 440,
      height: 600,
    });
  });

  it("leaves the bottom 58 percent to a card in portrait", () => {
    expect(characterArea({ width: 600, height: 1000 }, true)).toEqual({
      x: 0,
      y: 0,
      width: 600,
      height: 420,
    });
  });
});

describe("effectiveFraming", () => {
  it("forces bust in portrait with a card", () => {
    expect(effectiveFraming("portrait", true, "full")).toBe("bust");
  });

  it("keeps the device framing otherwise", () => {
    expect(effectiveFraming("portrait", false, "full")).toBe("full");
    expect(effectiveFraming("landscape", true, "knees")).toBe("knees");
  });
});

describe("placement", () => {
  const cuts = { knees: 0.7, bust: 0.5 };
  const area = { x: 0, y: 0, width: 1000, height: 600 };

  it("fits a full body with padding below the feet", () => {
    const p = placement(area, "full", cuts, { width: 100, height: 200 });
    expect(p.scale).toBeCloseTo((600 - 24 - 18) / 200);
    expect(p.x).toBeCloseTo((1000 - 100 * p.scale) / 2);
    expect(p.y).toBeCloseTo(24);
  });

  it("limits the scale by width when the model would overflow", () => {
    const narrow = { x: 100, y: 50, width: 200, height: 600 };
    const p = placement(narrow, "bust", cuts, { width: 100, height: 200 });
    expect(p.scale).toBeCloseTo((0.96 * 200) / 100);
    expect(p.x).toBeCloseTo(100 + (200 - 100 * p.scale) / 2);
    // The whole model fits at this scale, so it is centred vertically
    expect(p.y).toBeCloseTo(50 + 24 + (600 - 24 - 18 - 200 * p.scale) / 2);
  });

  it("enlarges the model so only the visible fraction fills the height", () => {
    const p = placement(area, "bust", cuts, { width: 100, height: 200 });
    expect(p.scale).toBeCloseTo((600 - 24) / (200 * 0.5));
  });

  it("limits the scale by the drawn content width, not the canvas width", () => {
    const narrow = { x: 0, y: 0, width: 200, height: 600 };
    const p = placement(
      narrow,
      "bust",
      cuts,
      { width: 100, height: 200 },
      { left: 0.3, right: 0.7 },
    );
    expect(p.scale).toBeCloseTo(4.8);
  });

  it("centres a full body vertically when the width limits the scale", () => {
    const portrait = { x: 0, y: 100, width: 600, height: 1000 };
    const p = placement(portrait, "full", cuts, { width: 100, height: 100 });
    expect(p.scale).toBeCloseTo(5.76);
    // The spare height is split evenly above and below the padded body
    expect(p.y).toBeCloseTo(100 + 40 + (1000 - 40 - 30 - 100 * p.scale) / 2);
  });

  it("centres a width-limited bust whose whole model fits, like a full body", () => {
    const portrait = { x: 0, y: 0, width: 600, height: 1000 };
    const p = placement(portrait, "bust", cuts, { width: 100, height: 100 });
    expect(p.scale).toBeCloseTo(5.76);
    expect(p.y).toBeCloseTo(40 + (1000 - 40 - 30 - 576) / 2);
  });

  it("keeps a bust hanging from the top when the whole model does not fit", () => {
    const portrait = { x: 0, y: 0, width: 600, height: 1000 };
    const p = placement(portrait, "bust", cuts, { width: 100, height: 400 });
    expect(p.scale).toBeCloseTo(4.8);
    expect(p.y).toBeCloseTo(40);
  });

  it("places with the snapped scale", () => {
    const portrait = { x: 0, y: 0, width: 600, height: 1000 };
    const p = placement(portrait, "full", cuts, { width: 100, height: 100 }, undefined, Math.floor);
    expect(p.scale).toBe(5);
    expect(p.x).toBeCloseTo((600 - 500) / 2);
    expect(p.y).toBeCloseTo(40 + (1000 - 40 - 30 - 500) / 2);
  });

  it("centres the drawn content in the area", () => {
    const p = placement(area, "full", cuts, { width: 100, height: 200 }, { left: 0.1, right: 0.5 });
    const contentCentre = p.x + 0.3 * 100 * p.scale;
    expect(contentCentre).toBeCloseTo(500);
  });
});
