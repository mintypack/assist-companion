import { el } from "../dom";
import type { QuietMessage, QuietSet } from "../protocol";
import { localClock } from "./timers";

export interface QuietPanelOptions {
  send(message: QuietSet): void;
}

// How far a finger moves sideways before it counts as a swipe.
const SWIPE_PX = 40;
// The sidebar closes by itself after this long without a touch inside.
const IDLE_CLOSE_MS = 20_000;

const LENGTHS: { label: string; minutes?: number }[] = [
  { label: "30 min", minutes: 30 },
  { label: "1 hour", minutes: 60 },
  { label: "2 hours", minutes: 120 },
  { label: "Until I turn it off" },
];

function stop(event: Event): void {
  event.stopPropagation();
}

function moon(): HTMLElement {
  return el("span", { class: "quiet-moon", "aria-hidden": "true" });
}

// Quiet mode on the stage: the moon pill at the top while it is on, and the quick settings
// sidebar that opens with a swipe from the right edge. The view follows the quiet messages
// only; a tap sends quiet_set and waits for the answer.
export class QuietPanel {
  readonly element = el("div", { class: "quiet" });
  private readonly pill = el("button", { class: "quiet-pill", type: "button", hidden: true });
  private readonly pillText = el("span");
  private readonly edge = el("div", { class: "quiet-edge" });
  private readonly handle = el("div", { class: "quiet-handle" });
  private readonly sidebar = el("div", { class: "quiet-sidebar", hidden: true });
  private readonly panel = el("div", {
    class: "quiet-panel",
    role: "dialog",
    "aria-label": "Quick settings",
  });
  private readonly toggle = el("button", {
    class: "quiet-switch",
    type: "button",
    role: "switch",
    "aria-checked": "false",
    "aria-label": "Quiet mode",
  });
  private readonly stateLine = el("p", { class: "quiet-state" });
  private state: QuietMessage | null = null;
  private closeTimer: ReturnType<typeof setTimeout> | null = null;
  // Where the current press on the edge or the panel started, or null.
  private pressX: number | null = null;

  constructor(private readonly opts: QuietPanelOptions) {
    this.pill.append(moon(), this.pillText);
    this.pill.addEventListener("pointerdown", stop);
    this.pill.addEventListener("click", () => this.open());

    this.edge.append(this.handle);
    this.edge.addEventListener("pointerdown", (event) => {
      stop(event);
      this.pressX = (event as PointerEvent).clientX;
    });
    this.edge.addEventListener("pointermove", (event) => {
      if (this.pressX === null) return;
      if (this.pressX - (event as PointerEvent).clientX >= SWIPE_PX) {
        this.pressX = null;
        this.open();
      }
    });
    this.edge.addEventListener("pointerup", () => {
      this.pressX = null;
    });
    this.edge.addEventListener("click", () => this.open());

    const scrim = el("div", { class: "quiet-scrim", onclick: () => this.close() });
    const chips = LENGTHS.map(({ label, minutes }) =>
      el("button", {
        class: "quiet-chip",
        type: "button",
        text: label,
        onclick: () => this.send(true, minutes),
      }),
    );
    this.toggle.append(el("span", { class: "quiet-knob" }));
    this.toggle.addEventListener("click", () => this.send(this.state?.on !== true));
    // Each setting is its own section, so later ones stay apart from quiet mode.
    this.panel.append(
      el("h2", { class: "quiet-heading", text: "Quick settings" }),
      el(
        "section",
        { class: "quick-section" },
        el(
          "div",
          { class: "quiet-row" },
          el("span", { class: "quiet-label" }, moon(), "Quiet mode"),
          this.toggle,
        ),
        this.stateLine,
        el("div", { class: "quiet-chips" }, chips),
      ),
    );
    this.panel.addEventListener("pointerdown", (event) => {
      this.pressX = (event as PointerEvent).clientX;
      this.restartCloseTimer();
    });
    this.panel.addEventListener("pointermove", (event) => {
      if (this.pressX === null) return;
      if ((event as PointerEvent).clientX - this.pressX >= SWIPE_PX) {
        this.pressX = null;
        this.close();
      }
    });
    this.panel.addEventListener("pointerup", () => {
      this.pressX = null;
    });
    this.sidebar.addEventListener("pointerdown", stop);
    this.sidebar.append(scrim, this.panel);
    this.element.append(this.pill, this.edge, this.sidebar);
    this.render();
  }

  update(message: QuietMessage): void {
    this.state = message;
    this.render();
  }

  // The connection dropped: the state is unknown until the next quiet message.
  disconnected(): void {
    this.state = null;
    this.render();
  }

  private send(on: boolean, minutes?: number): void {
    this.opts.send(
      minutes === undefined ? { type: "quiet_set", on } : { type: "quiet_set", on, minutes },
    );
    this.restartCloseTimer();
  }

  private render(): void {
    const on = this.state?.on === true;
    const until = this.state?.until ?? null;
    this.pill.hidden = !on;
    this.pillText.textContent = until === null ? "Quiet" : `Quiet until ${localClock(until)}`;
    this.handle.hidden = on || !this.sidebar.hidden;
    this.toggle.setAttribute("aria-checked", String(on));
    if (!on) this.stateLine.textContent = "Nova speaks reminders aloud";
    else if (until === null) this.stateLine.textContent = "Until you turn it off";
    else this.stateLine.textContent = `Until ${localClock(until)}`;
  }

  private open(): void {
    this.sidebar.hidden = false;
    this.render();
    this.restartCloseTimer();
  }

  private close(): void {
    this.sidebar.hidden = true;
    this.pressX = null;
    if (this.closeTimer !== null) clearTimeout(this.closeTimer);
    this.closeTimer = null;
    this.render();
  }

  private restartCloseTimer(): void {
    if (this.closeTimer !== null) clearTimeout(this.closeTimer);
    this.closeTimer = setTimeout(() => this.close(), IDLE_CLOSE_MS);
  }
}
