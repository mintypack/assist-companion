import { describe, expect, it } from "vitest";
import { visualState } from "../src/visual-state";

describe("visualState", () => {
  it("is speaking while playing", () => {
    expect(visualState("idle", true)).toBe("speaking");
    expect(visualState("thinking", true)).toBe("speaking");
  });

  it("follows the server state otherwise", () => {
    expect(visualState("thinking", false)).toBe("thinking");
    expect(visualState("idle", false)).toBe("idle");
  });
});
