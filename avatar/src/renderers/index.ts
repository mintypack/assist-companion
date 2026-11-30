import { SpriteRenderer } from "./sprites";
import type { Renderer } from "./types";

export async function createRenderer(
  kind: "sprites" | "live2d",
  host: HTMLElement,
): Promise<Renderer> {
  if (kind === "sprites") return new SpriteRenderer(host);
  // Loaded on demand so pixi.js stays out of the main bundle.
  const { Live2DRenderer } = await import("./live2d");
  return new Live2DRenderer(host);
}
