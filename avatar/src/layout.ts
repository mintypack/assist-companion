import type { Area, Framing } from "./renderers/types";

export interface Size {
  width: number;
  height: number;
}

export function orientation(width: number, height: number): "landscape" | "portrait" {
  return width >= height ? "landscape" : "portrait";
}

// The part of the view the character may use: all of it, or what a card leaves.
export function characterArea(view: Size, card: boolean): Area {
  if (!card) return { x: 0, y: 0, width: view.width, height: view.height };
  if (orientation(view.width, view.height) === "landscape") {
    return { x: 0, y: 0, width: view.width * 0.44, height: view.height };
  }
  return { x: 0, y: 0, width: view.width, height: view.height * 0.42 };
}

export function effectiveFraming(
  orient: "landscape" | "portrait",
  card: boolean,
  device: Framing,
): Framing {
  return orient === "portrait" && card ? "bust" : device;
}

// Left and right edges of what the model draws, as fractions of its width.
export interface Span {
  left: number;
  right: number;
}

const FULL_SPAN: Span = { left: 0, right: 1 };

// Hang the model from just below the top of the area, with the framing's cut point at the bottom.
// The drawn content, not the whole model canvas, must fit the width and is centred.
export function placement(
  area: Area,
  framing: Framing,
  cuts: { knees: number; bust: number },
  model: Size,
  content: Span = FULL_SPAN,
): { x: number; y: number; scale: number } {
  const top = 0.04 * area.height;
  const visible = framing === "full" ? 1 : cuts[framing];
  const bottomPad = framing === "full" ? 0.03 * area.height : 0;
  const contentWidth = (content.right - content.left) * model.width;
  const scale = Math.min(
    (area.height - top - bottomPad) / (model.height * visible),
    (0.96 * area.width) / contentWidth,
  );
  const contentCentre = ((content.left + content.right) / 2) * model.width;
  return {
    x: area.x + area.width / 2 - contentCentre * scale,
    y: area.y + top,
    scale,
  };
}
