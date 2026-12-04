import { MOUTH_OPEN } from "./vrm-logic";

// Mouth shapes for talking, with how often each is picked.
export const MOUTH_SHAPES = ["aa", "oh", "ou", "ee", "ih"] as const;
export type MouthShape = (typeof MOUTH_SHAPES)[number];
const SHAPE_WEIGHTS = [0.35, 0.25, 0.15, 0.15, 0.1];

// Picks a new mouth shape each time the mouth opens, so talking does not repeat one shape.
export class MouthShapes {
  private shape: MouthShape = "aa";
  private open = false;

  constructor(private readonly rand: () => number) {}

  next(level: number): MouthShape {
    const open = level > MOUTH_OPEN;
    if (open && !this.open) this.shape = this.pick();
    this.open = open;
    return this.shape;
  }

  private pick(): MouthShape {
    let r = this.rand();
    for (let i = 0; i < MOUTH_SHAPES.length; i++) {
      r -= SHAPE_WEIGHTS[i] ?? 0;
      if (r < 0) return MOUTH_SHAPES[i] ?? "aa";
    }
    return "ih";
  }
}

// Expressions set to block the mouth would stop lip sync whenever they show at all;
// blending lowers the mouth only as much as the expression shows.
export function blendMouthOverrides(expressions: { overrideMouth: string }[]): void {
  for (const expression of expressions) {
    if (expression.overrideMouth === "block") expression.overrideMouth = "blend";
  }
}

export type IdleFaceEvent =
  | { expression: "happy" | "relaxed"; weight: number }
  | { lookAside: true };

const GAP_MIN_MS = 10000;
const GAP_MAX_MS = 25000;
const LOOK_ASIDE_MS = 1500;

// Small things the face does now and then while idle: a soft smile, a relaxed look, or a
// glance aside. Events stop as soon as the character is no longer idle.
export class IdleFace {
  private start: number | null = null;
  private event: { value: IdleFaceEvent; until: number } | null = null;

  constructor(private readonly rand: () => number) {}

  next(now: number, active: boolean): IdleFaceEvent | null {
    if (!active) {
      this.start = null;
      this.event = null;
      return null;
    }
    if (this.event) {
      if (now < this.event.until) return this.event.value;
      this.event = null;
      this.start = now + this.gap();
      return null;
    }
    if (this.start === null) {
      this.start = now + this.gap();
      return null;
    }
    if (now < this.start) return null;
    this.event = this.pick(now);
    return this.event.value;
  }

  private gap(): number {
    return GAP_MIN_MS + this.rand() * (GAP_MAX_MS - GAP_MIN_MS);
  }

  private pick(now: number): { value: IdleFaceEvent; until: number } {
    const r = this.rand();
    if (r < 0.4) {
      return { value: { expression: "happy", weight: 0.35 }, until: now + this.hold() };
    }
    if (r < 0.75) {
      return { value: { expression: "relaxed", weight: 0.4 }, until: now + this.hold() };
    }
    return { value: { lookAside: true }, until: now + LOOK_ASIDE_MS };
  }

  // A smile or relaxed look lasts 2 to 4 seconds.
  private hold(): number {
    return 2000 + this.rand() * 2000;
  }
}
