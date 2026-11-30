import type { VisualState } from "../protocol";

export interface SheetFrame {
  x: number;
  y: number;
  w: number;
  h: number;
  duration: number;
}

export interface Sheet {
  image: string;
  frames: SheetFrame[];
  // Tag name to frame indices in play order.
  tags: Map<string, number[]>;
}

interface RawFrame {
  frame: { x: number; y: number; w: number; h: number };
  duration: number;
}

interface RawTag {
  name: string;
  from: number;
  to: number;
  direction?: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function requireNumber(value: unknown, what: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new Error(`Invalid Aseprite sheet: ${what} must be a number`);
  }
  return value;
}

function parseFrame(raw: unknown, index: number): SheetFrame {
  if (!isRecord(raw) || !isRecord(raw.frame)) throw new Error("Invalid Aseprite frame");
  const { frame, duration } = raw as unknown as RawFrame;
  const label = `frame ${index}`;
  requireNumber(frame.x, `${label} x`);
  requireNumber(frame.y, `${label} y`);
  requireNumber(frame.w, `${label} w`);
  requireNumber(frame.h, `${label} h`);
  requireNumber(duration, `${label} duration`);
  return { x: frame.x, y: frame.y, w: frame.w, h: frame.h, duration };
}

// Frame indices of a tag in play order for its direction.
function tagSequence(from: number, to: number, direction: string): number[] {
  const forward: number[] = [];
  for (let i = from; i <= to; i++) forward.push(i);
  const reverse = [...forward].reverse();
  const inner = (list: number[]) => list.slice(1, -1);
  switch (direction) {
    case "reverse":
      return reverse;
    case "pingpong":
      return [...forward, ...inner(reverse)];
    case "pingpong_reverse":
      return [...reverse, ...inner(forward)];
    default:
      return forward;
  }
}

export function parseSheet(json: unknown): Sheet {
  if (!isRecord(json) || !isRecord(json.meta) || !json.frames) {
    throw new Error("Invalid Aseprite sheet");
  }
  const meta = json.meta;
  if (typeof meta.image !== "string") throw new Error("Aseprite sheet has no meta.image");
  const rawFrames = Array.isArray(json.frames)
    ? json.frames
    : Object.values(json.frames as Record<string, unknown>);
  const frames = rawFrames.map((raw, index) => parseFrame(raw, index));
  const tags = new Map<string, number[]>();
  const rawTags = Array.isArray(meta.frameTags) ? (meta.frameTags as RawTag[]) : [];
  for (const tag of rawTags) {
    const from = requireNumber(tag.from, `tag ${tag.name} from`);
    const to = requireNumber(tag.to, `tag ${tag.name} to`);
    if (
      !Number.isInteger(from) ||
      !Number.isInteger(to) ||
      from < 0 ||
      to < from ||
      to >= frames.length
    ) {
      throw new Error(
        `Invalid Aseprite sheet: tag ${tag.name} range ${from}-${to} is outside the frames`,
      );
    }
    tags.set(tag.name, tagSequence(tag.from, tag.to, tag.direction ?? "forward"));
  }
  return { image: meta.image, frames, tags };
}

// Pick the tags to play for a state and emotion, following the fallback order.
export function resolveTags(tags: Set<string>, state: VisualState, emotion: string): string[] {
  const states: string[] = [state, ...(state === "working" ? ["thinking"] : []), "idle"];
  for (const s of states) {
    const candidates = emotion === "neutral" ? [s] : [`${s}.${emotion}`, s];
    const hit = candidates.find((name) => tags.has(name));
    if (hit === undefined) continue;
    if (hit !== "idle") return [hit];
    return ["idle", ...[...tags].filter((name) => name.startsWith("idle-"))];
  }
  return [];
}
