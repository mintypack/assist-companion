import type { LookPhoto } from "../bridge";
import { el } from "../dom";

const TICK_MS = 1000;
// The look clears itself this long after it starts, and again after the photos arrive.
const LOOK_MS = 20_000;

const LABELS: Record<LookPhoto["camera"], string> = { front: "Front", back: "Back" };

// The camera look on the stage: a prompt chip, the countdown with an edge glow, and the
// thumbnails of the photos once the app has taken them.
export class LookOverlay {
  readonly element = el("div", { class: "look", hidden: true });
  private readonly chip = el("div", { class: "look-chip", text: "Hold it up to the camera" });
  private readonly count = el("div", { class: "look-count" });
  private readonly thumbs = el("div", { class: "look-thumbs" });
  private tick: ReturnType<typeof setInterval> | null = null;
  private expire: ReturnType<typeof setTimeout> | null = null;
  private remaining = 0;
  // The look on screen, or null when none: photos and cancels for other ids are stale.
  private currentId: string | null = null;

  constructor() {
    this.element.append(this.chip, this.count, this.thumbs);
  }

  start(id: string, countdownS: number): void {
    this.clear();
    this.currentId = id;
    this.element.hidden = false;
    this.element.classList.add("counting");
    this.remaining = countdownS;
    this.renderCount();
    this.armExpiry();
    this.tick = setInterval(() => {
      this.remaining -= 1;
      this.renderCount();
      if (this.remaining <= 0) this.stopTick();
    }, TICK_MS);
  }

  showPhotos(id: string, photos: LookPhoto[]): void {
    if (id !== this.currentId) return;
    this.clear();
    if (photos.length === 0) return;
    this.currentId = id;
    this.thumbs.replaceChildren(
      ...photos.map((photo) =>
        el(
          "figure",
          { class: "look-thumb" },
          el("img", {
            class: "look-thumb-img",
            src: `data:image/jpeg;base64,${photo.jpeg}`,
            alt: LABELS[photo.camera],
          }),
          el("figcaption", { text: LABELS[photo.camera] }),
        ),
      ),
    );
    this.element.hidden = false;
    this.element.classList.add("photos");
    this.armExpiry();
  }

  // Drop the look with this id; a cancel for an older look changes nothing.
  cancel(id: string): void {
    if (id === this.currentId) this.clear();
  }

  clear(): void {
    this.currentId = null;
    this.stopTick();
    this.disarmExpiry();
    this.element.hidden = true;
    this.element.classList.remove("counting", "photos");
    this.count.textContent = "";
    this.thumbs.replaceChildren();
  }

  private renderCount(): void {
    this.count.hidden = this.remaining <= 0;
    this.count.textContent = this.remaining > 0 ? String(this.remaining) : "";
  }

  private armExpiry(): void {
    this.disarmExpiry();
    this.expire = setTimeout(() => this.clear(), LOOK_MS);
  }

  private disarmExpiry(): void {
    if (this.expire !== null) clearTimeout(this.expire);
    this.expire = null;
  }

  private stopTick(): void {
    if (this.tick !== null) clearInterval(this.tick);
    this.tick = null;
  }
}
