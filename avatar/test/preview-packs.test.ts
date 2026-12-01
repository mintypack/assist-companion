import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { listSpritePacks, resolvePackFile } from "../scripts/preview-packs.ts";

let dir = "";

function pack(id: string, yaml: string, files: string[]): void {
  mkdirSync(join(dir, id, "avatar"), { recursive: true });
  writeFileSync(join(dir, id, "character.yaml"), yaml);
  for (const file of files) writeFileSync(join(dir, id, "avatar", file), "{}");
}

beforeAll(() => {
  dir = mkdtempSync(join(tmpdir(), "packs-"));
  pack(
    "alpha",
    "name: Alpha\nemotions: [joy]\navatar:\n  kind: sprites\n  sheet: alpha.json\n  framing:\n    knees: 0.9\n",
    ["alpha.json"],
  );
  pack("beta", "name: Beta\navatar:\n  kind: live2d\n  model: beta.model3.json\n", [
    "beta.model3.json",
  ]);
  pack("broken", "name: [unclosed\n", []);
  pack("nosheet", "name: No Sheet\navatar:\n  kind: sprites\n  sheet: missing.json\n", []);
});

describe("listSpritePacks", () => {
  it("lists only valid sprite packs", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(listSpritePacks(dir).map((p) => p.id)).toEqual(["alpha"]);
    warn.mockRestore();
  });

  it("builds the stage payload", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const [alpha] = listSpritePacks(dir);
    warn.mockRestore();
    expect(alpha).toEqual({
      id: "alpha",
      name: "Alpha",
      emotions: ["joy"],
      wake: [],
      avatar: {
        kind: "sprites",
        sheet: "/characters/alpha/avatar/alpha.json",
        framing: { landscape: "full", portrait: "full", knees: 0.9, bust: 0.55 },
      },
    });
  });
});

describe("resolvePackFile", () => {
  it("resolves files inside the pack avatar folder", () => {
    expect(resolvePackFile(dir, "alpha", "alpha.json")).toMatch(
      /alpha[\\/]avatar[\\/]alpha\.json$/,
    );
  });

  it("refuses paths outside the avatar folder", () => {
    expect(resolvePackFile(dir, "alpha", "../character.yaml")).toBeNull();
    expect(resolvePackFile(dir, "alpha", "%2e%2e/character.yaml")).toBeNull();
    expect(resolvePackFile(dir, "alpha", "/etc/passwd")).toBeNull();
    expect(resolvePackFile(dir, "..", "alpha/avatar/alpha.json")).toBeNull();
    expect(resolvePackFile(dir, "alpha", "missing.json")).toBeNull();
  });
});
