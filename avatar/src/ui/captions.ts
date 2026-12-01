import { el } from "../dom";

// Matches the caption fade in styles.css.
const FADE_MS = 150;
const CLEAR_AFTER_DRAIN_MS = 2000;
const ERROR_MS = 4000;
const NOTICE_MS = 8000;

type Style = "reply" | "transcript" | "error" | "notice";

// The owner's transcript, then the text of the segment being spoken, or a server error or notice.
export class Captions {
  readonly element = el("div", { class: "captions" });
  private readonly line = el("p", { class: "caption" });
  private swapTimer: ReturnType<typeof setTimeout> | null = null;
  private clearTimer: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    this.element.append(this.line);
  }

  transcript(text: string): void {
    this.set(text, "transcript");
  }

  show(text: string): void {
    this.set(text, "reply");
  }

  // Show an error briefly; the next caption replaces it.
  error(text: string): void {
    this.showFor(text, "error", ERROR_MS);
  }

  // Show a setup hint long enough to read; the next caption replaces it.
  notice(text: string): void {
    this.showFor(text, "notice", NOTICE_MS);
  }

  // Clear the caption a moment after the reply has finished playing.
  drained(): void {
    this.cancelClear();
    this.clearTimer = setTimeout(() => {
      this.clearTimer = null;
      this.set("", "reply");
    }, CLEAR_AFTER_DRAIN_MS);
  }

  clear(): void {
    this.cancelClear();
    this.set("", "reply");
  }

  private showFor(text: string, style: Style, ms: number): void {
    this.set(text, style);
    this.clearTimer = setTimeout(() => {
      this.clearTimer = null;
      this.set("", "reply");
    }, ms);
  }

  // Fade the current line out, swap its text, and fade it back in.
  private set(text: string, style: Style): void {
    this.cancelClear();
    if (this.swapTimer !== null) clearTimeout(this.swapTimer);
    const apply = () => {
      this.swapTimer = null;
      this.line.textContent = text;
      this.line.classList.toggle("transcript", style === "transcript");
      this.line.classList.toggle("error", style === "error");
      this.line.classList.toggle("notice", style === "notice");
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
