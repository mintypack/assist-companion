import type { CharacterInfo, FramingName, VisualState } from "../protocol";

export type { CharacterInfo };
export type Framing = FramingName;

export interface Area {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Renderer {
  // Loads the character and returns the model's natural size.
  load(pack: CharacterInfo): Promise<{ width: number; height: number }>;
  setState(s: VisualState): void;
  setEmotion(e: string): void;
  // Mouth openness from 0 (closed) to 1 (open).
  setMouth(level: number): void;
  setFrame(area: Area, framing: Framing): void;
  destroy(): void;
}
