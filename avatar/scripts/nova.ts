// Draws Nova, the default pixel-art character, and writes her Aseprite sprite sheet
// (nova.png and nova.json) into examples/characters/default/avatar/.
import { mkdirSync, writeFileSync } from "node:fs";
import { encodePng } from "./png.ts";

const W = 32;
const H = 36;
// One pixel of padding on each side holds the outline.
const FRAME_W = W + 2;
const FRAME_H = H + 2;
const SHEET_COLUMNS = 8;

const OUTLINE = "#3a1f3d";
const WHITE = "#ffffff";
const SKIN = "#ffe3d3";
const SKIN_SHADE = "#f6c4b0";
const BLUSH = "#ff9db5";
const MOUTH = "#c0456a";
const MOUTH_DARK = "#7a2346";
const TONGUE = "#ff7f9f";
const HAIR = "#ff8fc8";
const HAIR_LIGHT = "#ffc2e0";
const HAIR_MID = "#e47ad6";
const HAIR_LOW = "#b46ee0";
const EYE = "#46d6ff";
const EYE_DARK = "#1f8fc4";
const EYE_LIGHT = "#7fe6ff";
const SUIT = "#2b2f4d";
const SUIT_SHADE = "#20233b";
const FIN_SHADE = "#d8dcef";
const GLOW_DIM = "#7fd8ec";
const GLOW = "#46d6ff";
const GLOW_BRIGHT = "#c8fbff";
const HOLO_FILL = "#bff7ff";
const HOLO_TEXT = "#1f8fc4";

type Grid = (string | null)[][];

type Eyes = "open" | "up" | "down" | "closed" | "happy" | "wide";
type Mouth = "line" | "smile" | "half" | "open" | "grinHalf" | "grinOpen" | "o" | "oHalf" | "oOpen";
type Arms = "down" | "out" | "up" | "holo" | "chin";

interface Pose {
  // Head offset in pixels; headY 1 is the breathing and leaning position.
  headX: number;
  headY: number;
  eyes: Eyes;
  // Eye offset inside the face, for looking left or right.
  lookX: number;
  mouth: Mouth;
  arms: Arms;
  // Brightness of the ear fins and chest core: 0 dim, 1 normal, 2 bright.
  glow: 0 | 1 | 2;
  blush: boolean;
  // Hologram animation step, or null for no hologram.
  holo: number | null;
}

interface Frame {
  pose: Pose;
  duration: number;
}

const BASE: Pose = {
  headX: 0,
  headY: 0,
  eyes: "open",
  lookX: 0,
  mouth: "line",
  arms: "down",
  glow: 1,
  blush: false,
  holo: null,
};

// Eye maps are 3 wide and 6 tall, drawn from one row above the lid row.
// o outline, d dark iris, e iris, l light iris, w white highlight.
const EYE_MAPS: Record<Eyes, string[]> = {
  open: ["   ", "ooo", "wdd", "edd", "eee", "llw"],
  up: ["   ", "ooo", "ddw", "eee", "www", "   "],
  down: ["   ", "   ", "ooo", "dde", "eee", "llw"],
  closed: ["   ", "   ", "   ", "   ", "ooo", "   "],
  happy: ["   ", "   ", "   ", " o ", "o o", "   "],
  wide: ["ooo", "wdd", "edd", "eee", "eew", "lll"],
};

// Mouth maps are 4 wide, drawn from the mouth row down.
// m lips, d inside, t tongue.
const MOUTH_MAPS: Record<Mouth, string[]> = {
  line: [" mm "],
  smile: ["m  m", " mm "],
  half: [" dd ", " tt "],
  open: [" dd ", "dddd", " tt "],
  grinHalf: ["dddd", " tt "],
  grinOpen: ["dddd", "dttd", " tt "],
  o: [" dd ", " dd "],
  oHalf: [" dd ", "dddd", " dd "],
  oOpen: [" dd ", "dttd", "dttd", " dd "],
};

// Left ear fin, 5 wide from x 1; the right fin is its mirror.
// w white, s shade, g glow strip.
const FIN_MAP = ["w    ", "ww   ", "sww  ", " swwg", " swwg", "  swg", "   ww"];

const EYE_COLORS: Record<string, string> = {
  o: OUTLINE,
  d: EYE_DARK,
  e: EYE,
  l: EYE_LIGHT,
  w: WHITE,
};
const MOUTH_COLORS: Record<string, string> = { m: MOUTH, d: MOUTH_DARK, t: TONGUE };

function makeGrid(): Grid {
  return Array.from({ length: H }, () => Array<string | null>(W).fill(null));
}

function put(g: Grid, x: number, y: number, color: string): void {
  const row = g[y];
  if (row && x >= 0 && x < W) row[x] = color;
}

function rect(g: Grid, x0: number, y0: number, x1: number, y1: number, color: string): void {
  for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) put(g, x, y, color);
}

// Fill the pixels whose centres fall inside the ellipse, optionally limited by a test.
function ellipse(
  g: Grid,
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  color: string,
  test?: (x: number, y: number) => boolean,
): void {
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const dx = (x + 0.5 - cx) / rx;
      const dy = (y + 0.5 - cy) / ry;
      if (dx * dx + dy * dy <= 1 && (!test || test(x, y))) put(g, x, y, color);
    }
  }
}

// Draw a character map at (x, y); spaces are left untouched.
function stamp(
  g: Grid,
  x: number,
  y: number,
  map: string[],
  colors: Record<string, string>,
  mirror = false,
): void {
  map.forEach((line, row) => {
    for (let col = 0; col < line.length; col++) {
      const color = colors[line[col] ?? " "];
      const px = mirror ? x + line.length - 1 - col : x + col;
      if (color) put(g, px, y + row, color);
    }
  });
}

function glowColor(level: 0 | 1 | 2): string {
  return [GLOW_DIM, GLOW, GLOW_BRIGHT][level] ?? GLOW;
}

function drawBackHair(g: Grid, ox: number, oy: number): void {
  rect(g, 5 + ox, 12 + oy, 26 + ox, 27, HAIR);
  // Uneven tips at the bottom of the hair.
  rect(g, 5 + ox, 28, 8 + ox, 28, HAIR);
  rect(g, 24 + ox, 28, 26 + ox, 28, HAIR);
  put(g, 6 + ox, 29, HAIR);
  put(g, 25 + ox, 29, HAIR);
}

function drawBody(g: Grid, pose: Pose): void {
  rect(g, 15, 19, 17, 21, SKIN_SHADE);
  rect(g, 11, 22, 21, 31, SUIT);
  // Rounded shoulders show the hair behind.
  put(g, 11, 22, HAIR);
  put(g, 21, 22, HAIR);
  rect(g, 13, 22, 19, 22, SUIT_SHADE);
  rect(g, 11, 23, 11, 29, SUIT_SHADE);
  rect(g, 21, 23, 21, 29, SUIT_SHADE);
  for (let y = 24; y <= 29; y++) {
    put(g, 12, y, GLOW);
    put(g, 20, y, GLOW);
  }
  rect(g, 11, 30, 21, 30, SUIT_SHADE);
  put(g, 16, 30, GLOW);
  rect(g, 10, 31, 22, 31, SUIT_SHADE);

  const core = glowColor(pose.glow);
  const centre = pose.glow === 0 ? GLOW : WHITE;
  stamp(g, 14, 24, [" cc ", "cwwc", "cwwc", " cc "], { c: core, w: centre });

  rect(g, 13, 32, 15, 33, SUIT);
  rect(g, 17, 32, 19, 33, SUIT);
  rect(g, 12, 34, 15, 35, WHITE);
  rect(g, 17, 34, 20, 35, WHITE);
  rect(g, 12, 35, 15, 35, FIN_SHADE);
  rect(g, 17, 35, 20, 35, FIN_SHADE);
  put(g, 13, 34, GLOW);
  put(g, 19, 34, GLOW);
}

function drawArm(g: Grid, arms: Arms, side: -1 | 1): void {
  // Mirror x around the body centre for the right arm.
  const mx = (x: number) => (side === -1 ? x : 32 - 1 - x);
  const r = (x0: number, y0: number, x1: number, y1: number, color: string) =>
    rect(g, Math.min(mx(x0), mx(x1)), y0, Math.max(mx(x0), mx(x1)), y1, color);
  const p = (x: number, y: number, color: string) => put(g, mx(x), y, color);

  if (arms === "down" || (arms === "chin" && side === -1)) {
    r(9, 23, 10, 29, SUIT);
    r(9, 26, 10, 26, GLOW);
    r(9, 30, 10, 30, SKIN);
  } else if (arms === "out") {
    r(5, 23, 10, 24, SUIT);
    r(7, 23, 7, 24, GLOW);
    r(3, 23, 4, 24, SKIN);
  } else if (arms === "up") {
    for (let i = 0; i <= 5; i++) r(8 - i, 22 - i, 9 - i, 23 - i, SUIT);
    p(6, 19, GLOW);
    p(5, 18, GLOW);
    r(2, 15, 3, 16, SKIN);
  } else if (arms === "holo") {
    r(9, 23, 10, 27, SUIT);
    r(9, 26, 10, 26, GLOW);
    r(10, 28, 12, 29, SUIT);
    r(13, 28, 13, 29, SKIN);
  } else if (arms === "chin") {
    r(9, 23, 10, 25, SUIT);
    r(10, 21, 11, 22, SUIT);
    r(9, 24, 10, 24, GLOW);
    r(11, 21, 11, 22, GLOW);
    r(12, 20, 13, 21, SKIN);
    r(12, 19, 13, 19, OUTLINE);
    r(14, 20, 14, 21, OUTLINE);
  }
}

function drawHologram(g: Grid, step: number): void {
  rect(g, 11, 23, 21, 27, GLOW);
  rect(g, 12, 24, 20, 26, HOLO_FILL);
  const lines = [
    [4, 6, 3],
    [6, 3, 5],
    [3, 5, 6],
    [5, 4, 2],
  ][step % 4] ?? [4, 6, 3];
  lines.forEach((length, row) => {
    rect(g, 13, 24 + row, 12 + length, 24 + row, HOLO_TEXT);
  });
  // A bright scan line moving down the panel.
  rect(g, 12, 24 + (step % 3), 20, 24 + (step % 3), WHITE);
  // Light rising from the hands.
  put(g, 13, 27, GLOW_BRIGHT);
  put(g, 19, 27, GLOW_BRIGHT);
}

function drawHead(g: Grid, pose: Pose): void {
  const ox = pose.headX;
  const oy = pose.headY;

  ellipse(g, 16 + ox, 11 + oy, 11, 10.5, HAIR);
  ellipse(g, 16 + ox, 12.5 + oy, 9, 8.2, SKIN, (_x, y) => y >= 7 + oy);

  // Fringe: hair hanging from the top of the head, deeper in a few strands.
  const fringe = [1, 2, 3, 2, 1, 2, 3, 3, 2, 1, 2, 3, 3, 2, 1, 2, 3, 2, 1];
  fringe.forEach((depth, i) => {
    const x = 7 + i + ox;
    for (let y = 2 + oy; y <= 6 + depth + oy; y++) {
      const dx = (x + 0.5 - (16 + ox)) / 11;
      const dy = (y + 0.5 - (11 + oy)) / 10.5;
      if (dx * dx + dy * dy <= 1) put(g, x, y, HAIR);
    }
  });
  rect(g, 6 + ox, 10 + oy, 7 + ox, 21 + oy, HAIR);
  rect(g, 25 + ox, 10 + oy, 26 + ox, 21 + oy, HAIR);
  put(g, 8 + ox, 10 + oy, HAIR);
  put(g, 24 + ox, 10 + oy, HAIR);
  rect(g, 10 + ox, 3 + oy, 12 + ox, 3 + oy, HAIR_LIGHT);
  put(g, 13 + ox, 2 + oy, HAIR_LIGHT);

  const glow = glowColor(pose.glow);
  const finColors = { w: WHITE, s: pose.glow === 2 ? GLOW : FIN_SHADE, g: glow };
  stamp(g, 1 + ox, 7 + oy, FIN_MAP, finColors);
  stamp(g, 26 + ox, 7 + oy, FIN_MAP, finColors, true);

  const eyeX = ox + pose.lookX;
  for (const [ex, lashX] of [
    [11, 10],
    [19, 22],
  ] as const) {
    const map = EYE_MAPS[pose.eyes];
    stamp(g, ex + eyeX, 10 + oy, map, EYE_COLORS);
    const lidRow = map.indexOf("ooo");
    if (lidRow >= 0) put(g, lashX + eyeX, 10 + oy + lidRow, OUTLINE);
  }

  rect(g, 9 + ox, 16 + oy, 10 + ox, 16 + oy, BLUSH);
  rect(g, 22 + ox, 16 + oy, 23 + ox, 16 + oy, BLUSH);
  if (pose.blush) {
    rect(g, 9 + ox, 17 + oy, 10 + ox, 17 + oy, BLUSH);
    rect(g, 22 + ox, 17 + oy, 23 + ox, 17 + oy, BLUSH);
  }
  put(g, 21 + ox, 17 + oy, GLOW);
  put(g, 22 + ox, 18 + oy, GLOW);

  stamp(g, 14 + ox, 17 + oy, MOUTH_MAPS[pose.mouth], MOUTH_COLORS);
}

// Shade the hair from pink at the top to violet at the tips.
function gradeHair(g: Grid): void {
  g.forEach((row, y) => {
    row.forEach((color, x) => {
      if (color !== HAIR) return;
      if (y >= 21) put(g, x, y, HAIR_LOW);
      else if (y >= 14) put(g, x, y, HAIR_MID);
    });
  });
}

function draw(pose: Pose): Grid {
  const g = makeGrid();
  drawBackHair(g, pose.headX, pose.headY);
  drawBody(g, pose);
  // Raised arms and the hand at the chin are drawn over the head.
  const armsInFront = pose.arms === "chin" || pose.arms === "up";
  if (!armsInFront) {
    drawArm(g, pose.arms, -1);
    drawArm(g, pose.arms, 1);
  }
  drawHead(g, pose);
  if (pose.holo !== null) drawHologram(g, pose.holo);
  if (armsInFront) {
    drawArm(g, pose.arms, -1);
    drawArm(g, pose.arms, 1);
  }
  gradeHair(g);
  return g;
}

// Pad the grid by one pixel and outline every empty pixel next to a filled one.
function outline(g: Grid): Grid {
  const out: Grid = Array.from({ length: FRAME_H }, (_, y) =>
    Array.from({ length: FRAME_W }, (_, x) => g[y - 1]?.[x - 1] ?? null),
  );
  const filled = (x: number, y: number) => out[y]?.[x] != null;
  return out.map((row, y) =>
    row.map((color, x) => {
      if (color !== null) return color;
      const near = filled(x + 1, y) || filled(x - 1, y) || filled(x, y + 1) || filled(x, y - 1);
      return near ? OUTLINE : null;
    }),
  );
}

function f(changes: Partial<Pose>, duration: number): Frame {
  return { pose: { ...BASE, ...changes }, duration };
}

const breath = { headY: 1 };
const blink = { eyes: "closed" } as const;
const joy = { eyes: "happy", blush: true } as const;
const surprise = { eyes: "wide", glow: 2 } as const;

const ANIMATIONS: [string, Frame[]][] = [
  [
    "idle",
    [
      f({}, 600),
      f({ ...breath, glow: 0 }, 700),
      f({}, 600),
      f({ ...breath, glow: 0 }, 700),
      f({}, 300),
      f(blink, 120),
      f({}, 500),
      f({ ...breath, glow: 0 }, 700),
    ],
  ],
  [
    "idle-look",
    [
      f({}, 400),
      f({ lookX: -1 }, 300),
      f({ headX: -1, lookX: -1 }, 1200),
      f({}, 300),
      f({ lookX: 1 }, 300),
      f({ headX: 1, lookX: 1 }, 1200),
      f({}, 400),
      f(blink, 120),
      f({}, 400),
    ],
  ],
  [
    "idle-stretch",
    [
      f({}, 300),
      f({ arms: "out", eyes: "closed" }, 200),
      f({ arms: "up", eyes: "closed", mouth: "o", glow: 2 }, 900),
      f({ arms: "up", eyes: "happy", mouth: "smile", glow: 2 }, 500),
      f({ arms: "out", eyes: "happy", mouth: "smile" }, 200),
      f({}, 400),
    ],
  ],
  [
    "listening",
    ([0, 1, 2, 1] as const).map((glow) => f({ headX: 1, headY: 1, lookX: -1, glow }, 200)),
  ],
  [
    "thinking",
    [
      f({ eyes: "up", lookX: 1, arms: "chin" }, 1000),
      f({ eyes: "up", lookX: 1, arms: "chin", ...breath, glow: 0 }, 1000),
      f({ eyes: "up", lookX: -1, arms: "chin" }, 1000),
      f({ eyes: "up", lookX: -1, arms: "chin", ...breath, glow: 0 }, 1000),
    ],
  ],
  [
    "working",
    [0, 1, 2, 3].map((step) =>
      f({ eyes: "down", headY: 1, arms: "holo", holo: step, glow: step % 2 === 0 ? 1 : 2 }, 150),
    ),
  ],
  ["speaking", [f({ mouth: "line" }, 100), f({ mouth: "half" }, 100), f({ mouth: "open" }, 100)]],
  [
    "speaking.joy",
    [
      f({ ...joy, mouth: "smile" }, 100),
      f({ ...joy, mouth: "grinHalf" }, 100),
      f({ ...joy, mouth: "grinOpen" }, 100),
    ],
  ],
  [
    "speaking.surprise",
    [
      f({ ...surprise, mouth: "o" }, 100),
      f({ ...surprise, mouth: "oHalf" }, 100),
      f({ ...surprise, mouth: "oOpen" }, 100),
    ],
  ],
  [
    "idle.joy",
    [
      f({ ...joy, mouth: "smile", headX: -1 }, 400),
      f({ ...joy, mouth: "smile", ...breath }, 300),
      f({ ...joy, mouth: "smile", headX: 1 }, 400),
      f({ ...joy, mouth: "smile", ...breath }, 300),
    ],
  ],
  [
    "idle.surprise",
    [
      f({ ...surprise, mouth: "o" }, 800),
      f({ ...surprise, ...blink, mouth: "o" }, 100),
      f({ ...surprise, mouth: "o" }, 600),
      f({ ...surprise, mouth: "o", ...breath, glow: 1 }, 600),
    ],
  ],
];

function hexToRgba(hex: string): [number, number, number, number] {
  const value = Number.parseInt(hex.slice(1), 16);
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255, 255];
}

function buildSheet(): { png: Uint8Array; json: unknown } {
  const frames = ANIMATIONS.flatMap(([, list]) => list);
  const rows = Math.ceil(frames.length / SHEET_COLUMNS);
  const width = SHEET_COLUMNS * FRAME_W;
  const height = rows * FRAME_H;
  const rgba = new Uint8Array(width * height * 4);

  const jsonFrames = frames.map((frame, index) => {
    const fx = (index % SHEET_COLUMNS) * FRAME_W;
    const fy = Math.floor(index / SHEET_COLUMNS) * FRAME_H;
    outline(draw(frame.pose)).forEach((row, y) => {
      row.forEach((color, x) => {
        if (color === null) return;
        rgba.set(hexToRgba(color), ((fy + y) * width + fx + x) * 4);
      });
    });
    return {
      filename: `nova ${index}.aseprite`,
      frame: { x: fx, y: fy, w: FRAME_W, h: FRAME_H },
      rotated: false,
      trimmed: false,
      spriteSourceSize: { x: 0, y: 0, w: FRAME_W, h: FRAME_H },
      sourceSize: { w: FRAME_W, h: FRAME_H },
      duration: frame.duration,
    };
  });

  let from = 0;
  const frameTags = ANIMATIONS.map(([name, list]) => {
    const tag = { name, from, to: from + list.length - 1, direction: "forward" };
    from += list.length;
    return tag;
  });

  const json = {
    frames: jsonFrames,
    meta: {
      app: "assist-companion avatar/scripts/nova.ts",
      image: "nova.png",
      format: "RGBA8888",
      size: { w: width, h: height },
      scale: "1",
      frameTags,
    },
  };
  return { png: encodePng(width, height, rgba), json };
}

const outDir = new URL("../../examples/characters/default/avatar/", import.meta.url);
const { png, json } = buildSheet();
mkdirSync(outDir, { recursive: true });
writeFileSync(new URL("nova.png", outDir), png);
writeFileSync(new URL("nova.json", outDir), `${JSON.stringify(json, null, 2)}\n`);
console.log("Wrote nova.png and nova.json");
