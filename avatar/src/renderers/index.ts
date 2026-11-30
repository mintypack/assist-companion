import { SpriteRenderer } from "./sprites";
import type { Renderer } from "./types";

export async function createRenderer(
  kind: "sprites" | "live2d",
  host: HTMLElement,
): Promise<Renderer> {
  if (kind === "sprites") return new SpriteRenderer(host);
  throw new Error("Live2D renderer is not available yet");
}
