// Dev-only page that plays sprite packs through the real renderer inside a simulated tablet screen.
import "../styles.css";
import "./preview.css";
import { el } from "../dom";
import { characterArea, effectiveFraming, orientation } from "../layout";
import type { CharacterInfo } from "../protocol";
import { SpriteRenderer } from "../renderers/sprites";
import { type PreviewState, parseState, SCREENS, STATES, toSearch } from "./state";

const view = document.querySelector<HTMLElement>(".preview-view");
const panel = document.querySelector<HTMLElement>(".preview-panel");

const screen = el("div", { class: "preview-screen" });
const characterHost = el("div", { class: "character" });
const cardArea = el(
  "div",
  { class: "card-area" },
  el("div", { class: "preview-card", text: "Card" }),
);
screen.append(characterHost, cardArea);
const mouthLabel = el("span", { text: "Mouth 0.00" });

let packs: CharacterInfo[] = [];
let current: PreviewState;
let renderer: SpriteRenderer | null = null;
// Bumped on every pack load so a slow load cannot replace a newer one.
let loadToken = 0;

function currentPack(): CharacterInfo | undefined {
  return packs.find((p) => p.id === current.pack);
}

function screenSize(): { width: number; height: number } {
  const size = SCREENS[current.screen] ?? { width: 1280, height: 800 };
  return current.rotate ? { width: size.height, height: size.width } : size;
}

// Size the screen, scale it to fit the view, and place the character as the stage would.
function layout(): void {
  if (!view) return;
  const { width, height } = screenSize();
  screen.style.width = `${width}px`;
  screen.style.height = `${height}px`;
  const fit = Math.min(1, view.clientWidth / width, view.clientHeight / height);
  screen.style.transform = `scale(${fit})`;

  const orient = orientation(width, height);
  screen.classList.toggle("landscape", orient === "landscape");
  screen.classList.toggle("portrait", orient === "portrait");
  // The stage CSS gives the card area display: flex, which overrides the hidden attribute.
  cardArea.style.display = current.card ? "" : "none";

  const avatar = currentPack()?.avatar;
  if (!renderer || avatar?.kind !== "sprites") return;
  const framing =
    current.framing === "auto"
      ? effectiveFraming(orient, current.card, avatar.framing[orient])
      : current.framing;
  renderer.setFrame(characterArea({ width, height }, current.card), framing);
}

function applyCharacter(): void {
  renderer?.setState(current.state);
  renderer?.setEmotion(current.mood);
  renderer?.setMouth(current.mouth);
}

async function loadPack(): Promise<void> {
  const pack = currentPack();
  const token = ++loadToken;
  renderer?.destroy();
  renderer = null;
  if (!pack) return;
  const next = new SpriteRenderer(characterHost);
  try {
    await next.load(pack);
  } catch (error) {
    next.destroy();
    console.error(`Could not load ${pack.id}:`, error);
    return;
  }
  if (token !== loadToken) {
    next.destroy();
    return;
  }
  renderer = next;
  applyCharacter();
  layout();
}

function update(changes: Partial<PreviewState>): void {
  const packChanged = changes.pack !== undefined && changes.pack !== current.pack;
  // Re-parse so a new pack drops a mood it does not have.
  current = parseState(toSearch({ ...current, ...changes }), packs);
  history.replaceState(null, "", `${location.pathname}${toSearch(current)}`);
  document.documentElement.dataset.theme = current.theme;
  // Rebuild the panel only for a new pack, whose moods differ; rebuilding replaces the
  // control being used, which would cut off a slider drag.
  if (packChanged) {
    renderPanel();
    void loadPack();
  }
  mouthLabel.textContent = `Mouth ${current.mouth.toFixed(2)}`;
  applyCharacter();
  layout();
}

function select(label: string, value: string, options: string[], onPick: (v: string) => void) {
  const input = el(
    "select",
    { onchange: (e: Event) => onPick((e.target as HTMLSelectElement).value) },
    options.map((o) => el("option", { value: o, selected: o === value, text: o })),
  );
  return el("label", {}, label, input);
}

function checkbox(label: string, checked: boolean, onPick: (v: boolean) => void) {
  const input = el("input", {
    type: "checkbox",
    checked,
    onchange: (e: Event) => onPick((e.target as HTMLInputElement).checked),
  });
  return el("label", { class: "inline" }, input, label);
}

function renderPanel(): void {
  if (!panel) return;
  const pack = currentPack();
  mouthLabel.textContent = `Mouth ${current.mouth.toFixed(2)}`;
  const mouth = el("input", {
    type: "range",
    min: 0,
    max: 1,
    step: 0.05,
    value: current.mouth,
    oninput: (e: Event) => update({ mouth: Number((e.target as HTMLInputElement).value) }),
  });
  panel.replaceChildren(
    select(
      "Pack",
      current.pack,
      packs.map((p) => p.id),
      (v) => update({ pack: v }),
    ),
    select("State", current.state, STATES, (v) => update({ state: v as PreviewState["state"] })),
    select("Mood", current.mood, ["neutral", ...(pack?.emotions ?? [])], (v) =>
      update({ mood: v }),
    ),
    el("label", {}, mouthLabel, mouth),
    el("div", { class: "preview-note", text: "Mouth drives a speaking animation with 3 frames." }),
    select("Theme", current.theme, ["light", "dark"], (v) =>
      update({ theme: v as PreviewState["theme"] }),
    ),
    select("Screen", current.screen, Object.keys(SCREENS), (v) => update({ screen: v })),
    checkbox("Portrait", current.rotate, (v) => update({ rotate: v })),
    select("Framing", current.framing, ["auto", "full", "knees", "bust"], (v) =>
      update({ framing: v as PreviewState["framing"] }),
    ),
    checkbox("Card on screen", current.card, (v) => update({ card: v })),
  );
}

async function start(): Promise<void> {
  if (!view || !panel) return;
  const response = await fetch("/api/preview/packs");
  packs = (await response.json()) as CharacterInfo[];
  if (packs.length === 0) {
    view.append(el("div", { class: "preview-empty", text: "No sprite packs found." }));
    return;
  }
  view.append(screen);
  current = parseState(location.search, packs);
  document.documentElement.dataset.theme = current.theme;
  renderPanel();
  new ResizeObserver(layout).observe(view);
  await loadPack();
}

void start();
