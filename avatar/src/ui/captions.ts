import { el } from "../dom";

// Matches the caption fade in styles.css.
const FADE_MS = 150;
const CLEAR_AFTER_DRAIN_MS = 2000;

// The owner's transcript, then the text of the segment being spoken.
export class Captions {
  readonly element = el("div", { class: "captions" });
  private readonly line = el("p", { class: "caption" });
  private swapTimer: ReturnType<typeof setTimeout> | null = null;
  private clearTimer: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    this.element.append(this.line);
  }

  transcript(text: string): void {
    this.set(text, true);
  }

  show(text: string): void {
    this.set(text, false);
  }

  // Clear the caption a moment after the reply has finished playing.
  drained(): void {
    this.cancelClear();
    this.clearTimer = setTimeout(() => {
      this.clearTimer = null;
      this.set("", false);
    }, CLEAR_AFTER_DRAIN_MS);
  }

  clear(): void {
    this.cancelClear();
    this.set("", false);
  }

  // Fade the current line out, swap its text, and fade it back in.
  private set(text: string, transcript: boolean): void {
    this.cancelClear();
    if (this.swapTimer !== null) clearTimeout(this.swapTimer);
    const apply = () => {
      this.swapTimer = null;
      this.line.textContent = text;
      this.line.classList.toggle("transcript", transcript);
      this.line.classList.toggle("visible", text !== "");
    };
    if (!this.line.classList.contains("visible")) {
      apply();
      return;
    }
    this.line.classList.remove("visible");
    this.swapTimer = setTimeout(apply, FADE_MS);
  }

  private cancelClear(): void {
    if (this.clearTimer !== null) clearTimeout(this.clearTimer);
    this.clearTimer = null;
  }
}
