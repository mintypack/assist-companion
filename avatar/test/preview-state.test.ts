import { describe, expect, it } from "vitest";
import { type PreviewState, parseState, toSearch } from "../src/preview/state";
import type { CharacterInfo } from "../src/protocol";

function pack(id: string, emotions: string[]): CharacterInfo {
  return {
    id,
    name: id,
    emotions,
    wake: [],
    avatar: {
      kind: "sprites",
      sheet: `/characters/${id}/avatar/${id}.json`,
      framing: { landscape: "full", portrait: "full", knees: 0.8, bust: 0.55 },
    },
  };
}

const packs = [pack("default", ["joy", "surprise"]), pack("aemeath", ["joy"])];

const DEFAULTS: PreviewState = {
  pack: "default",
  state: "idle",
  mood: "neutral",
  mouth: 0,
  theme: "light",
  screen: "tablet-10",
  rotate: false,
  framing: "auto",
  card: false,
};

describe("parseState", () => {
  it("defaults with an empty query", () => {
    expect(parseState("", packs)).toEqual(DEFAULTS);
  });

  it("reads a full query", () => {
    const query =
      "?pack=aemeath&state=speaking&mood=joy&mouth=0.5&theme=dark&screen=phone&rotate=1&framing=bust&card=1";
    expect(parseState(query, packs)).toEqual({
      pack: "aemeath",
      state: "speaking",
      mood: "joy",
      mouth: 0.5,
      theme: "dark",
      screen: "phone",
      rotate: true,
      framing: "bust",
      card: true,
    });
  });

  it("falls back on unknown values", () => {
    const query = "?pack=nobody&state=flying&mood=angry&screen=tv&mouth=7&theme=blue&framing=feet";
    expect(parseState(query, packs)).toEqual({ ...DEFAULTS, mouth: 1 });
  });

  it("only allows moods the pack has", () => {
    expect(parseState("?pack=aemeath&mood=surprise", packs).mood).toBe("neutral");
  });
});

describe("toSearch", () => {
  it("omits defaults but always names the pack", () => {
    expect(toSearch(DEFAULTS)).toBe("?pack=default");
  });

  it("round trips", () => {
    const state: PreviewState = {
      pack: "aemeath",
      state: "thinking",
      mood: "joy",
      mouth: 0.25,
      theme: "dark",
      screen: "tablet-11",
      rotate: true,
      framing: "knees",
      card: true,
    };
    expect(parseState(toSearch(state), packs)).toEqual(state);
  });
});
