// The preview page's settings, kept in the URL query so a view can be linked and reopened.
import type { CharacterInfo, FramingName, VisualState } from "../protocol";

export interface PreviewState {
  pack: string;
  state: VisualState;
  mood: string;
  mouth: number;
  theme: "light" | "dark";
  screen: string;
  rotate: boolean;
  framing: FramingName | "auto";
  card: boolean;
}

// Screen sizes in CSS pixels, landscape; rotate swaps them for portrait.
export const SCREENS: Record<string, { width: number; height: number }> = {
  "tablet-10": { width: 1280, height: 800 },
  "tablet-11": { width: 1600, height: 1000 },
  phone: { width: 915, height: 412 },
};

export const STATES: VisualState[] = ["idle", "listening", "thinking", "working", "speaking"];
const FRAMINGS: PreviewState["framing"][] = ["auto", "full", "knees", "bust"];
const THEMES: PreviewState["theme"][] = ["light", "dark"];

function defaults(packs: CharacterInfo[]): PreviewState {
  return {
    pack: packs[0]?.id ?? "",
    state: "idle",
    mood: "neutral",
    mouth: 0,
    theme: "light",
    screen: "tablet-10",
    rotate: false,
    framing: "auto",
    card: false,
  };
}

function oneOf<T extends string>(value: string | null, allowed: readonly T[], fallback: T): T {
  return value !== null && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

export function parseState(search: string, packs: CharacterInfo[]): PreviewState {
  const query = new URLSearchParams(search);
  const base = defaults(packs);
  const pack = packs.find((p) => p.id === query.get("pack")) ?? packs[0];
  const moods = ["neutral", ...(pack?.emotions ?? [])];
  const mouth = Number(query.get("mouth") ?? base.mouth);
  return {
    pack: pack?.id ?? base.pack,
    state: oneOf(query.get("state"), STATES, base.state),
    mood: oneOf(query.get("mood"), moods, base.mood),
    mouth: Number.isFinite(mouth) ? Math.min(1, Math.max(0, mouth)) : base.mouth,
    theme: oneOf(query.get("theme"), THEMES, base.theme),
    screen: oneOf(query.get("screen"), Object.keys(SCREENS), base.screen),
    rotate: query.get("rotate") === "1",
    framing: oneOf(query.get("framing"), FRAMINGS, base.framing),
    card: query.get("card") === "1",
  };
}

// The query for a state, leaving out every value that equals its default; the pack is always kept.
export function toSearch(s: PreviewState): string {
  const base = defaults([]);
  const query = new URLSearchParams();
  if (s.pack !== "") query.set("pack", s.pack);
  if (s.state !== base.state) query.set("state", s.state);
  if (s.mood !== base.mood) query.set("mood", s.mood);
  if (s.mouth !== base.mouth) query.set("mouth", String(s.mouth));
  if (s.theme !== base.theme) query.set("theme", s.theme);
  if (s.screen !== base.screen) query.set("screen", s.screen);
  if (s.rotate) query.set("rotate", "1");
  if (s.framing !== base.framing) query.set("framing", s.framing);
  if (s.card) query.set("card", "1");
  const text = query.toString();
  return text === "" ? "" : `?${text}`;
}
