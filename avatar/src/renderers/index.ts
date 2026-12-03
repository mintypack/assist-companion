import type { AvatarInfo } from "../protocol";
import { SpriteRenderer } from "./sprites";
import type { Renderer } from "./types";

export async function createRenderer(
  kind: AvatarInfo["kind"],
  host: HTMLElement,
): Promise<Renderer> {
  if (kind === "sprites") return new SpriteRenderer(host);
  if (kind === "vrm") throw new Error("VRM characters are not supported yet");
  // Loaded on demand so pixi.js stays out of the main bundle.
  const { Live2DRenderer } = await import("./live2d");
  return new Live2DRenderer(host);
}
