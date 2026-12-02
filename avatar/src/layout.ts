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
// The drawn content, not the whole model canvas, must fit the width and is centred. When the
// width keeps the scale so low that the whole model fits (with the full-body padding), any
// framing shows a full body, which is centred vertically instead. snap adjusts the scale
// (sprites keep whole-number scales) before the position is worked out.
export function placement(
  area: Area,
  framing: Framing,
  cuts: { knees: number; bust: number },
  model: Size,
  content: Span = FULL_SPAN,
  snap: (scale: number) => number = (scale) => scale,
): { x: number; y: number; scale: number } {
  const top = 0.04 * area.height;
  const visible = framing === "full" ? 1 : cuts[framing];
  const bottomPad = framing === "full" ? 0.03 * area.height : 0;
  const contentWidth = (content.right - content.left) * model.width;
  const available = area.height - top - bottomPad;
  const scale = snap(
    Math.min(available / (model.height * visible), (0.96 * area.width) / contentWidth),
  );
  const contentCentre = ((content.left + content.right) / 2) * model.width;
  const fullAvailable = area.height - top - 0.03 * area.height;
  const spare = Math.max(0, fullAvailable - model.height * scale);
  return {
    x: area.x + area.width / 2 - contentCentre * scale,
    y: area.y + top + spare / 2,
    scale,
  };
}
