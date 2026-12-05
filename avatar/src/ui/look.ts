import type { LookCamera, LookEvent, LookRect } from "../bridge";
import { el } from "../dom";

const TICK_MS = 1000;
// The look clears itself this long after its last countdown starts, in case its end never arrives.
const LOOK_MS = 20_000;

const CHIPS: Record<LookCamera, string> = {
  front: "Hold it up to the camera",
  back: "Point the back of the tablet at it",
};
const LABELS: Record<LookCamera, string> = { front: "Front camera", back: "Back camera" };
const SWITCH_LABELS: Record<LookCamera, string> = {
  front: "Switch to back camera",
  back: "Switch to front camera",
};

// What the overlay asks of the Android app, which draws the live preview over the box.
export interface LookActions {
  rect(id: string, rect: LookRect): void;
  switch(id: string): void;
  cancel(id: string): void;
}

// The camera look on the stage: a chip, the preview box the app's live camera covers, the
// countdown beside it, Switch and Cancel, and "Sent" once the photo is taken.
export class LookOverlay {
  readonly element = el("div", { class: "look", hidden: true });
  private readonly chip = el("div", { class: "look-chip" });
  private readonly camera = el("div", { class: "look-camera" });
  private readonly preview = el("div", { class: "look-preview" });
  private readonly count = el("div", { class: "look-count" });
  private readonly sent = el("div", { class: "look-sent", text: "Sent to Nova", hidden: true });
  private readonly switchButton = el("button", {
    class: "look-switch",
    type: "button",
    onclick: () => this.onSwitch(),
  });
  private readonly cancelButton = el("button", {
    class: "look-cancel",
    type: "button",
    text: "Cancel",
    onclick: () => this.onCancel(),
  });
  private readonly buttons = el(
    "div",
    { class: "look-buttons" },
    this.switchButton,
    this.cancelButton,
  );
  private tick: ReturnType<typeof setInterval> | null = null;
  private switchTimer: ReturnType<typeof setTimeout> | null = null;
  private expire: ReturnType<typeof setTimeout> | null = null;
  private remaining = 0;
  // The look on screen, or null when none: events for other ids are stale.
  private currentId: string | null = null;
  private readonly onResize = () => this.reportRect();

  constructor(private readonly actions: LookActions) {
    const frame = el(
      "div",
      { class: "look-frame" },
      this.preview,
      this.camera,
      this.count,
      this.sent,
    );
    this.element.append(this.chip, frame, this.buttons);
  }

  update(event: LookEvent): void {
    if (event.kind === "state") {
      this.start(event.id, event.camera, event.countdownS, event.switchMs);
      return;
    }
    if (event.id !== this.currentId) return;
    if (event.kind === "captured") this.captured();
    else this.clear();
  }

  // Asks the app to stop the running look, for when the page can no longer show it, then clears.
  abort(): void {
    if (this.currentId !== null) this.actions.cancel(this.currentId);
    this.clear();
  }

  clear(): void {
    if (this.currentId !== null) window.removeEventListener("resize", this.onResize);
    this.currentId = null;
    this.stopTick();
    this.stopSwitchTimer();
    this.disarmExpiry();
    this.element.hidden = true;
    this.element.classList.remove("counting", "captured");
    this.count.textContent = "";
    this.sent.hidden = true;
  }

  private start(id: string, camera: LookCamera, countdownS: number, switchMs: number): void {
    if (this.currentId !== id) {
      this.clear();
      this.currentId = id;
      window.addEventListener("resize", this.onResize);
    }
    this.stopTick();
    this.stopSwitchTimer();
    this.element.hidden = false;
    this.element.classList.remove("captured");
    this.element.classList.add("counting");
    this.chip.textContent = CHIPS[camera];
    this.camera.textContent = LABELS[camera];
    this.switchButton.textContent = SWITCH_LABELS[camera];
    this.sent.hidden = true;
    this.switchButton.hidden = switchMs <= 0;
    if (switchMs > 0) {
      this.switchTimer = setTimeout(() => {
        this.switchButton.hidden = true;
      }, switchMs);
    }
    this.remaining = countdownS;
    this.renderCount();
    this.tick = setInterval(() => {
      this.remaining -= 1;
      this.renderCount();
      if (this.remaining <= 0) this.stopTick();
    }, TICK_MS);
    this.armExpiry();
    this.reportRect();
  }

  private captured(): void {
    this.stopTick();
    this.stopSwitchTimer();
    this.remaining = 0;
    this.renderCount();
    this.element.classList.remove("counting");
    this.element.classList.add("captured");
    this.sent.hidden = false;
  }

  private onSwitch(): void {
    if (this.currentId !== null) this.actions.switch(this.currentId);
  }

  private onCancel(): void {
    if (this.currentId !== null) this.actions.cancel(this.currentId);
  }

  // Tells the app where the preview box is, so its live camera image covers it.
  private reportRect(): void {
    if (this.currentId === null) return;
    const box = this.preview.getBoundingClientRect();
    this.actions.rect(this.currentId, {
      x: box.left,
      y: box.top,
      width: box.width,
      height: box.height,
    });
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

  private stopSwitchTimer(): void {
    if (this.switchTimer !== null) clearTimeout(this.switchTimer);
    this.switchTimer = null;
  }

  private stopTick(): void {
    if (this.tick !== null) clearInterval(this.tick);
    this.tick = null;
  }
}
