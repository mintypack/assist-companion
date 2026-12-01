import { el } from "../dom";
import type { VisualState } from "../protocol";
import { toolDisplayName } from "../tool-names";

const BAR_COUNT = 5;
// Relative bar heights, so a live mic level still draws a rounded shape.
const BAR_SHAPE = [0.55, 0.8, 1, 0.8, 0.55];

// Page-drawn state effects: sound bars while listening, a dot bubble while
// thinking, and a status chip naming the running tool while working.
export class Effects {
  readonly element = el("div", { class: "effects" });
  private readonly bars = el("div", { class: "bars" });
  private readonly bubble = el(
    "div",
    { class: "bubble" },
    el("span", { class: "dot" }),
    el("span", { class: "dot" }),
    el("span", { class: "dot" }),
  );
  private readonly chip = el("div", { class: "chip", text: "Working" });
  private listening = false;
  private micLive = false;

  constructor() {
    for (let i = 0; i < BAR_COUNT; i++) {
      this.bars.append(el("span", { class: "bar" }));
    }
    this.element.append(this.bars, this.bubble, this.chip);
    this.setMicLevel(null);
  }

  setState(state: VisualState): void {
    this.listening = state === "listening";
    this.updateBars();
    this.bubble.classList.toggle("on", state === "thinking");
    this.chip.classList.toggle("on", state === "working");
  }

  setTool(name: string): void {
    this.chip.textContent = toolDisplayName(name);
  }

  // A mic level from 0 to 1 drives the bar heights; null falls back to the CSS animation.
  // A live mic level also shows the bars, as in the app's follow-up window where the server is idle.
  setMicLevel(level: number | null): void {
    this.micLive = level !== null;
    this.updateBars();
    this.bars.classList.toggle("animated", level === null);
    const bars = this.bars.children;
    for (let i = 0; i < bars.length; i++) {
      const bar = bars[i] as HTMLElement;
      const shape = BAR_SHAPE[i] ?? 1;
      bar.style.transform = level === null ? "" : `scaleY(${0.15 + 0.85 * level * shape})`;
    }
  }

  private updateBars(): void {
    this.bars.classList.toggle("on", this.listening || this.micLive);
  }
}
