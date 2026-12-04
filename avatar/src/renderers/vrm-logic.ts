import { placement, type Size } from "../layout";
import type { VisualState, VrmAction, VrmAvatar } from "../protocol";
import type { Area, Framing } from "./types";

// VRM expression shown for an emotion when the pack does not name one.
export const DEFAULT_EMOTION_EXPRESSIONS: Record<string, string> = {
  joy: "happy",
  surprise: "surprised",
  sad: "sad",
  angry: "angry",
  embarrassed: "relaxed",
};

const BLINK_MS = 150;
const BLINK_GAP_MIN_MS = 2000;
const BLINK_GAP_MAX_MS = 6000;
export const MOUTH_OPEN = 0.05;
// Weight of the light expression shown during replies without an emotion.
const TALK_WEIGHT = 0.3;
const EMOTION_WHILE_TALKING = 0.4;
const MIN_PLAY_S = 8;

function actionFor(map: Partial<Record<string, VrmAction>>, key: string): VrmAction | undefined {
  return map[key] ?? (key === "working" ? map.thinking : undefined);
}

// The expression to show and its weight: the emotion's (pack entry, then default), else
// the state's; speaking falls back to a light relaxed face. neutral turns either off.
export function expressionFor(
  avatar: VrmAvatar,
  state: VisualState,
  emotion: string,
): { name: string; weight: number } | null {
  let name: string | null = null;
  if (emotion !== "neutral") {
    name = avatar.emotions[emotion]?.expression ?? DEFAULT_EMOTION_EXPRESSIONS[emotion] ?? null;
  }
  if (name === null) {
    name = actionFor(avatar.states, state)?.expression ?? null;
    if (name === null && state === "speaking") return { name: "relaxed", weight: TALK_WEIGHT };
  }
  return name === null || name === "neutral" ? null : { name, weight: 1 };
}

// The animation clip URLs for a state or emotion; working falls back to thinking.
export function animationsFor(map: Partial<Record<string, VrmAction>>, key: string): string[] {
  return actionFor(map, key)?.animations ?? [];
}

// A random clip, never the last one again while there are others.
export function chooseClip<T>(clips: readonly T[], last: T | null, rand: () => number): T | null {
  const options = clips.length > 1 ? clips.filter((clip) => clip !== last) : clips;
  if (options.length === 0) return null;
  return options[Math.min(options.length - 1, Math.floor(rand() * options.length))] ?? null;
}

// Whole cycles of a looping clip that last at least MIN_PLAY_S.
export function cyclesFor(durationS: number): number {
  return Math.max(1, Math.ceil(MIN_PLAY_S / durationS));
}

// Knee and bust cut lines as fractions of the model's height from its top.
export function cutLines(
  bounds: { top: number; bottom: number },
  bones: { knee: number | null; chest: number | null },
): { knees: number; bust: number } | null {
  const height = bounds.top - bounds.bottom;
  if (bones.knee === null || bones.chest === null || height <= 0) return null;
  return {
    knees: (bounds.top - bones.knee) / height,
    bust: (bounds.top - bones.chest) / height,
  };
}

export interface Span {
  minX: number;
  maxX: number;
}

// The model's height and, per framing, the width of the part that framing shows.
export interface ModelExtents {
  top: number;
  bottom: number;
  spans: Record<Framing, Span>;
}

// Measure points given as x, y pairs: the overall height, and the width of everything
// above each cut line, so a framing fits only what it shows.
export function extents(
  points: ArrayLike<number>,
  lines: { knee: number | null; chest: number | null },
): ModelExtents {
  const full = { minX: Infinity, maxX: -Infinity };
  const knees = { minX: Infinity, maxX: -Infinity };
  const bust = { minX: Infinity, maxX: -Infinity };
  let top = -Infinity;
  let bottom = Infinity;
  const widen = (span: Span, x: number) => {
    span.minX = Math.min(span.minX, x);
    span.maxX = Math.max(span.maxX, x);
  };
  for (let i = 0; i + 1 < points.length; i += 2) {
    const x = points[i] as number;
    const y = points[i + 1] as number;
    top = Math.max(top, y);
    bottom = Math.min(bottom, y);
    widen(full, x);
    if (lines.knee !== null && y >= lines.knee) widen(knees, x);
    if (lines.chest !== null && y >= lines.chest) widen(bust, x);
  }
  const or = (span: Span) => (Number.isFinite(span.minX) ? span : { ...full });
  return { top, bottom, spans: { full, knees: or(knees), bust: or(bust) } };
}

// Widths to fit per framing: full fits the whole mesh, hair included; knees and bust fit
// only the vertices that follow humanoid bones, so long hair spreading out to the sides is
// cropped instead of shrinking the character, while a round mascot keeps its whole body.
export function framingSpans(mesh: ModelExtents, body: ModelExtents): Record<Framing, Span> {
  if (!Number.isFinite(body.spans.full.minX)) return mesh.spans;
  return { full: mesh.spans.full, knees: body.spans.knees, bust: body.spans.bust };
}

// Camera centre and distance that place the model in the area the way layout.ts places
// a flat model. Without cut lines every framing shows the full body.
export function cameraFit(
  area: Area,
  framing: Framing,
  cuts: { knees: number; bust: number } | null,
  model: ModelExtents,
  view: Size,
  fovDeg: number,
): { x: number; y: number; distance: number } {
  const effective: Framing = cuts === null ? "full" : framing;
  const span = model.spans[effective];
  const size = { width: span.maxX - span.minX, height: model.top - model.bottom };
  const p = placement(area, effective, cuts ?? { knees: 1, bust: 1 }, size);
  const visibleHeight = view.height / p.scale;
  return {
    x: span.minX + (view.width / 2 - p.x) / p.scale,
    y: model.top - (view.height / 2 - p.y) / p.scale,
    distance: visibleHeight / 2 / Math.tan((fovDeg * Math.PI) / 360),
  };
}

// Eyelid closure over time: a short blink after a random gap of 2 to 6 seconds.
export class BlinkTimer {
  private start: number | null = null;

  constructor(private readonly rand: () => number) {}

  next(now: number): number {
    if (this.start === null) this.start = now + this.gap();
    if (now < this.start) return 0;
    const t = (now - this.start) / BLINK_MS;
    if (t >= 1) {
      this.start = now + this.gap();
      return 0;
    }
    return 1 - Math.abs(2 * t - 1);
  }

  private gap(): number {
    return BLINK_GAP_MIN_MS + this.rand() * (BLINK_GAP_MAX_MS - BLINK_GAP_MIN_MS);
  }
}

// Move current toward target, covering half the distance every halfLifeMs.
export function smooth(current: number, target: number, dtMs: number, halfLifeMs: number): number {
  if (dtMs <= 0) return current;
  return target + (current - target) * 0.5 ** (dtMs / halfLifeMs);
}

// Mouth and emotion weights; an emotion that overrides the mouth is lowered while talking.
export function mouthWeights(
  mouth: number,
  emotionWeight: number,
  overridesMouth: boolean,
): { aa: number; emotion: number } {
  const talking = overridesMouth && mouth > MOUTH_OPEN;
  return {
    aa: mouth,
    emotion: talking ? Math.min(emotionWeight, EMOTION_WHILE_TALKING) : emotionWeight,
  };
}

// The clip to play: an unfinished emotion clip once, else the state's clip on a loop.
export function nextAnimation(
  stateClip: string | null,
  emotionClip: string | null,
  emotionDone: boolean,
): { clip: string | null; loop: boolean } {
  if (emotionClip !== null && !emotionDone) return { clip: emotionClip, loop: false };
  return { clip: stateClip, loop: stateClip !== null };
}
