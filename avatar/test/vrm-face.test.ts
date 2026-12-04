import { describe, expect, it } from "vitest";
import { blendMouthOverrides, IdleFace, MouthShapes } from "../src/renderers/vrm-face";

describe("MouthShapes", () => {
  it("keeps one shape while the mouth stays open", () => {
    let r = 0;
    const mouth = new MouthShapes(() => r);
    const first = mouth.next(0.5);
    r = 0.99;
    expect(mouth.next(0.5)).toBe(first);
    expect(mouth.next(0.6)).toBe(first);
  });

  it("picks again at each new opening, weighted toward aa", () => {
    let r = 0;
    const mouth = new MouthShapes(() => r);
    expect(mouth.next(0.5)).toBe("aa");
    mouth.next(0);
    r = 0.99;
    expect(mouth.next(0.5)).toBe("ih");
    mouth.next(0.01);
    r = 0.5;
    expect(mouth.next(0.5)).toBe("oh");
  });
});

describe("IdleFace", () => {
  it("waits at least ten seconds, then shows a short smile", () => {
    const face = new IdleFace(() => 0);
    expect(face.next(0, true)).toBeNull();
    expect(face.next(9999, true)).toBeNull();
    expect(face.next(10000, true)).toEqual({ expression: "happy", weight: 0.35 });
    expect(face.next(11999, true)).toEqual({ expression: "happy", weight: 0.35 });
    expect(face.next(12000, true)).toBeNull();
  });

  it("can look aside instead", () => {
    const face = new IdleFace(() => 0.99);
    face.next(0, true);
    expect(face.next(25000, true)).toEqual({ lookAside: true });
    expect(face.next(26499, true)).toEqual({ lookAside: true });
    expect(face.next(26500, true)).toBeNull();
  });

  it("stops at once when no longer idle and waits again after", () => {
    const face = new IdleFace(() => 0);
    face.next(0, true);
    expect(face.next(10500, true)).not.toBeNull();
    expect(face.next(11000, false)).toBeNull();
    expect(face.next(11100, true)).toBeNull();
    expect(face.next(21099, true)).toBeNull();
    expect(face.next(21100, true)).not.toBeNull();
  });
});

describe("blendMouthOverrides", () => {
  it("lets talking show through expressions that would block the mouth", () => {
    const expressions = [
      { overrideMouth: "block" as const },
      { overrideMouth: "none" as const },
      { overrideMouth: "blend" as const },
    ];
    blendMouthOverrides(expressions);
    expect(expressions.map((e) => e.overrideMouth)).toEqual(["blend", "none", "blend"]);
  });
});
