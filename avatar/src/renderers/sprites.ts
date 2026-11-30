import { placement } from "../layout";
import type { VisualState } from "../protocol";
import { parseSheet, resolveTags, type Sheet } from "./aseprite";
import type { Area, CharacterInfo, Framing, Renderer } from "./types";

const EASE_MS = 300;

// Index into a three-frame speaking tag (closed, half, open) for a mouth level.
export function mouthFrameIndex(level: number): 0 | 1 | 2 {
  if (level < 0.15) return 0;
  if (level < 0.45) return 1;
  return 2;
}

// Whole-number scale when the scale is at least 1, so pixels stay square.
export function snapScale(scale: number): number {
  return scale >= 1 ? Math.floor(scale) : scale;
}

// Whether a resolved tag is driven by the mouth level: a speaking tag with closed, half, open frames.
export function isMouthDriven(tagName: string | undefined, frameCount: number): boolean {
  if (tagName === undefined) return false;
  return (tagName === "speaking" || tagName.startsWith("speaking.")) && frameCount === 3;
}

interface Pose {
  x: number;
  y: number;
  scale: number;
  clip: Area;
}

function easeOut(t: number): number {
  return 1 - (1 - t) ** 3;
}

export class SpriteRenderer implements Renderer {
  private readonly canvas = document.createElement("canvas");
  private readonly ctx: CanvasRenderingContext2D;
  private sheet: Sheet | null = null;
  private image: HTMLImageElement | null = null;
  private pack: CharacterInfo | null = null;

  private state: VisualState = "idle";
  private emotion = "neutral";
  private mouth = 0;

  private area: Area = { x: 0, y: 0, width: 0, height: 0 };
  private framing: Framing = "full";
  private hasFrame = false;
  private destroyed = false;

  private from: Pose | null = null;
  private to: Pose | null = null;
  private easeStart = 0;

  private tagName: string | undefined;
  private tag: number[] = [];
  private seqIndex = 0;
  private frameElapsed = 0;
  private lastTime = 0;
  private raf = 0;

  constructor(private readonly host: HTMLElement) {
    const ctx = this.canvas.getContext("2d");
    if (!ctx) throw new Error("Canvas 2D is not available");
    this.ctx = ctx;
    this.canvas.style.position = "absolute";
    this.canvas.style.inset = "0";
    this.canvas.style.width = "100%";
    this.canvas.style.height = "100%";
    host.appendChild(this.canvas);
  }

  async load(pack: CharacterInfo): Promise<{ width: number; height: number }> {
    if (pack.avatar?.kind !== "sprites") throw new Error("Character has no sprite avatar");
    const sheetUrl = new URL(pack.avatar.sheet, document.baseURI).href;
    const response = await fetch(sheetUrl);
    if (this.destroyed) throw new Error("Renderer was destroyed");
    if (!response.ok) throw new Error(`Sprite sheet request failed: ${response.status}`);
    const sheet = parseSheet(await response.json());
    const image = await loadImage(new URL(sheet.image, sheetUrl).href);
    if (this.destroyed) throw new Error("Renderer was destroyed");
    const first = sheet.frames[0];
    if (!first) throw new Error("Sprite sheet has no frames");

    this.pack = pack;
    this.sheet = sheet;
    this.image = image;
    this.chooseTag();
    if (this.hasFrame) this.setFrame(this.area, this.framing);
    this.lastTime = performance.now();
    cancelAnimationFrame(this.raf);
    this.raf = requestAnimationFrame(this.tick);
    return { width: first.w, height: first.h };
  }

  setState(s: VisualState): void {
    if (s === this.state) return;
    this.state = s;
    this.chooseTag();
  }

  setEmotion(e: string): void {
    if (e === this.emotion) return;
    this.emotion = e;
    this.chooseTag();
  }

  setMouth(level: number): void {
    this.mouth = level;
  }

  setFrame(area: Area, framing: Framing): void {
    this.area = area;
    this.framing = framing;
    this.hasFrame = true;
    const target = this.targetPose();
    if (!target) return;
    this.from = this.to ? this.currentPose(performance.now()) : target;
    this.to = target;
    this.easeStart = performance.now();
  }

  destroy(): void {
    this.destroyed = true;
    cancelAnimationFrame(this.raf);
    this.canvas.remove();
    this.sheet = null;
    this.image = null;
  }

  private targetPose(): Pose | null {
    const first = this.sheet?.frames[0];
    const avatar = this.pack?.avatar;
    if (!first || avatar?.kind !== "sprites") return null;
    const dpr = window.devicePixelRatio || 1;
    const area: Area = {
      x: this.area.x * dpr,
      y: this.area.y * dpr,
      width: this.area.width * dpr,
      height: this.area.height * dpr,
    };
    const pose = placement(area, this.framing, avatar.framing, { width: first.w, height: first.h });
    const scale = snapScale(pose.scale);
    // Centre again with the snapped scale.
    return { x: area.x + (area.width - first.w * scale) / 2, y: pose.y, scale, clip: area };
  }

  private currentPose(now: number): Pose {
    const to = this.to;
    const from = this.from;
    if (!to || !from) return { x: 0, y: 0, scale: 1, clip: this.area };
    const t = easeOut(Math.min(1, (now - this.easeStart) / EASE_MS));
    const mix = (a: number, b: number) => a + (b - a) * t;
    // Scale stays at the target so sprites are never drawn at a fractional scale.
    return {
      x: mix(from.x, to.x),
      y: mix(from.y, to.y),
      scale: to.scale,
      clip: {
        x: mix(from.clip.x, to.clip.x),
        y: mix(from.clip.y, to.clip.y),
        width: mix(from.clip.width, to.clip.width),
        height: mix(from.clip.height, to.clip.height),
      },
    };
  }

  // Pick a random tag among the candidates for the current state and emotion.
  private chooseTag(): void {
    if (!this.sheet) return;
    const names = resolveTags(new Set(this.sheet.tags.keys()), this.state, this.emotion);
    const name = names[Math.floor(Math.random() * names.length)];
    this.tagName = name;
    this.tag = (name !== undefined ? this.sheet.tags.get(name) : undefined) ?? [0];
    this.seqIndex = 0;
    this.frameElapsed = 0;
  }

  private advance(dt: number): void {
    const sheet = this.sheet;
    if (!sheet) return;
    if (isMouthDriven(this.tagName, this.tag.length)) return;
    this.frameElapsed += dt;
    for (;;) {
      const index = this.tag[this.seqIndex];
      const duration = (index !== undefined ? sheet.frames[index]?.duration : undefined) ?? 100;
      if (this.frameElapsed < duration) break;
      this.frameElapsed -= duration;
      this.seqIndex++;
      if (this.seqIndex >= this.tag.length) {
        this.chooseTag();
        this.frameElapsed = 0;
        break;
      }
    }
  }

  private currentFrameIndex(): number {
    if (isMouthDriven(this.tagName, this.tag.length)) {
      return this.tag[mouthFrameIndex(this.mouth)] ?? 0;
    }
    return this.tag[this.seqIndex] ?? 0;
  }

  private tick = (now: number): void => {
    this.advance(now - this.lastTime);
    this.lastTime = now;
    this.draw(now);
    this.raf = requestAnimationFrame(this.tick);
  };

  private draw(now: number): void {
    const sheet = this.sheet;
    const image = this.image;
    if (!sheet || !image || !this.to) return;
    const dpr = window.devicePixelRatio || 1;
    const width = Math.round(this.host.clientWidth * dpr);
    const height = Math.round(this.host.clientHeight * dpr);
    if (this.canvas.width !== width) this.canvas.width = width;
    if (this.canvas.height !== height) this.canvas.height = height;

    const frame = sheet.frames[this.currentFrameIndex()];
    if (!frame) return;
    const pose = this.currentPose(now);
    const ctx = this.ctx;
    ctx.clearRect(0, 0, width, height);
    ctx.imageSmoothingEnabled = false;
    ctx.save();
    ctx.beginPath();
    ctx.rect(pose.clip.x, pose.clip.y, pose.clip.width, pose.clip.height);
    ctx.clip();
    ctx.drawImage(
      image,
      frame.x,
      frame.y,
      frame.w,
      frame.h,
      Math.round(pose.x),
      Math.round(pose.y),
      frame.w * pose.scale,
      frame.h * pose.scale,
    );
    ctx.restore();
  }
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error(`Sprite image failed to load: ${url}`));
    image.src = url;
  });
}
