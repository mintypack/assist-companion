import type { AvatarInfo } from "../protocol";
import { SpriteRenderer } from "./sprites";
import type { Renderer } from "./types";

export async function createRenderer(
  kind: AvatarInfo["kind"],
  host: HTMLElement,
): Promise<Renderer> {
  if (kind === "sprites") return new SpriteRenderer(host);
  // Loaded on demand so three.js and pixi.js stay out of the main bundle.
  if (kind === "vrm") {
    const { VrmRenderer } = await import("./vrm");
    return new VrmRenderer(host);
  }
  const { Live2DRenderer } = await import("./live2d");
  return new Live2DRenderer(host);
}
