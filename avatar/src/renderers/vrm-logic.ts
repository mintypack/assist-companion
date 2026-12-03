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
const MOUTH_OPEN = 0.05;
const EMOTION_WHILE_TALKING = 0.4;

function actionFor(map: Partial<Record<string, VrmAction>>, key: string): VrmAction | undefined {
  return map[key] ?? (key === "working" ? map.thinking : undefined);
}

// The expression to show: the emotion's (pack entry, then default), else the state's.
export function expressionFor(
  avatar: VrmAvatar,
  state: VisualState,
  emotion: string,
): string | null {
  let name: string | null = null;
  if (emotion !== "neutral") {
    name = avatar.emotions[emotion]?.expression ?? DEFAULT_EMOTION_EXPRESSIONS[emotion] ?? null;
  }
  name ??= actionFor(avatar.states, state)?.expression ?? null;
  return name === "neutral" ? null : name;
}

// The animation clip URL for a state or emotion; working falls back to thinking.
export function animationFor(map: Partial<Record<string, VrmAction>>, key: string): string | null {
  return actionFor(map, key)?.animation ?? null;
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

// Camera centre and distance that place the model in the area the way layout.ts places
// a flat model. Without cut lines every framing shows the full body.
export function cameraFit(
  area: Area,
  framing: Framing,
  cuts: { knees: number; bust: number } | null,
  model: { minX: number; maxX: number; top: number; bottom: number },
  view: Size,
  fovDeg: number,
): { x: number; y: number; distance: number } {
  const effective: Framing = cuts === null ? "full" : framing;
  const size = { width: model.maxX - model.minX, height: model.top - model.bottom };
  const p = placement(area, effective, cuts ?? { knees: 1, bust: 1 }, size);
  const visibleHeight = view.height / p.scale;
  return {
    x: model.minX + (view.width / 2 - p.x) / p.scale,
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
