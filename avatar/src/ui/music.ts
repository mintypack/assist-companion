import { el } from "../dom";
import type { MediaAction, MediaMessage, MediaPlayer } from "../protocol";
import { clockText, fitLabel } from "./timers";

export interface MusicPanelOptions {
  send(message: MediaAction): void;
  // Local wall clock in milliseconds.
  now?: () => number;
}

type Size = "card" | "pill";

// One size of the widget with the parts the tick refreshes.
interface View {
  size: Size;
  // Positioned wrapper; also holds the volume panel while it is open.
  root: HTMLElement;
  // Gesture surface: the face slides over the hint while swiping.
  slot: HTMLElement;
  hint: HTMLElement;
  face: HTMLButtonElement;
  titleBox: HTMLElement | null;
  elapsed: HTMLElement | null;
  fill: HTMLElement | null;
}

interface Gesture {
  view: View;
  x: number;
  y: number;
  at: number;
  dx: number;
  dy: number;
  moved: boolean;
  longPressed: boolean;
  timer: ReturnType<typeof setTimeout>;
}

interface VolumePanel {
  scrim: HTMLElement;
  panel: HTMLElement;
  value: HTMLElement;
  fill: HTMLElement;
  thumb: HTMLElement;
  slider: HTMLElement;
  dragging: boolean;
}

const CARD_DELAY_MS = 3_000;
const TAP_MOVE_PX = 10;
const TAP_MS = 500;
const SWIPE_PX = 60;
const LONG_PRESS_MS = 600;
const VOLUME_STEP = 0.05;
const VOLUME_CLOSE_MS = 5_000;
const VOLUME_THROTTLE_MS = 150;
const PAUSED_HIDE_MS = 10 * 60_000;

// The now-playing widget: a full card while the stage is idle, a pill at the top-left while it
// is busy. Tap plays or pauses, a sideways swipe skips, a long press opens the volume panel.
export class MusicPanel {
  readonly element = el("div", { class: "music", hidden: true });
  private readonly views: Record<Size, View>;
  private readonly now: () => number;
  private media: MediaPlayer | null = null;
  // Fields the faces were last built from; a change rebuilds them.
  private builtKey = "";
  private connected = true;
  private size: Size = "card";
  private cardTimer: ReturnType<typeof setTimeout> | null = null;
  private gesture: Gesture | null = null;
  private volume: VolumePanel | null = null;
  private level = 0;
  private volumeCloseTimer: ReturnType<typeof setTimeout> | null = null;
  private volumeSendTimer: ReturnType<typeof setTimeout> | null = null;
  private pendingLevel: number | null = null;
  private lastLevelSent = Number.NEGATIVE_INFINITY;

  constructor(private readonly opts: MusicPanelOptions) {
    this.now = opts.now ?? Date.now;
    this.views = { card: this.buildView("card"), pill: this.buildView("pill") };
    this.element.append(this.views.card.root, this.views.pill.root);
    this.applySize();
  }

  update(m: MediaMessage): void {
    this.connected = true;
    if (m.state === "none") {
      this.media = null;
      this.render();
      return;
    }
    this.media = m;
    if (this.volume !== null && !this.volume.dragging && m.volume !== null) {
      this.level = m.volume;
      this.renderLevel();
    }
    if (!this.hasVolume()) this.closeVolume();
    this.render();
  }

  // Busy shows the pill at once; the card comes back once the stage has been idle for a while.
  setBusy(busy: boolean): void {
    if (busy) {
      this.clearCardTimer();
      this.setSize("pill");
      return;
    }
    if (this.size === "pill" && this.cardTimer === null) {
      this.cardTimer = setTimeout(() => {
        this.cardTimer = null;
        this.setSize("card");
      }, CARD_DELAY_MS);
    }
  }

  tick(): void {
    const visible = this.visible();
    if (visible !== !this.element.hidden) {
      this.render();
      return;
    }
    if (visible) this.renderProgress();
  }

  disconnected(): void {
    this.connected = false;
    this.render();
  }

  private visible(): boolean {
    const m = this.media;
    if (!this.connected || m === null) return false;
    if (m.state === "paused" && m.paused_since !== undefined) {
      return this.now() - Date.parse(m.paused_since) < PAUSED_HIDE_MS;
    }
    return true;
  }

  private render(): void {
    const m = this.media;
    if (m === null || !this.visible()) {
      this.element.hidden = true;
      this.cancelGesture();
      this.closeVolume();
      return;
    }
    this.element.hidden = false;
    this.element.classList.toggle("paused", m.state === "paused");
    const key = JSON.stringify([m.state, m.title, m.artist, m.album, m.art, m.duration]);
    if (key !== this.builtKey) {
      this.builtKey = key;
      for (const view of Object.values(this.views)) this.fillFace(view, m);
    }
    this.renderProgress();
  }

  private setSize(size: Size): void {
    if (size === this.size) return;
    this.size = size;
    this.cancelGesture();
    this.applySize();
  }

  private applySize(): void {
    for (const view of Object.values(this.views)) {
      view.root.classList.toggle("shown", view.size === this.size);
    }
    const shown = this.views[this.size];
    if (this.volume !== null) {
      for (const view of Object.values(this.views)) view.root.classList.remove("adjusting");
      shown.root.classList.add("adjusting");
      shown.root.append(this.volume.panel);
    }
    if (shown.titleBox !== null) fitLabel(shown.titleBox);
  }

  private clearCardTimer(): void {
    if (this.cardTimer === null) return;
    clearTimeout(this.cardTimer);
    this.cardTimer = null;
  }

  private buildView(size: Size): View {
    const hint = el("span", { class: "music-hint" });
    const face = el("button", { type: "button", class: "music-face" });
    const view: View = {
      size,
      root: el("div", { class: `music-view music-${size}` }),
      slot: el("div", { class: "music-slot" }, hint, face),
      hint,
      face,
      titleBox: null,
      elapsed: null,
      fill: null,
    };
    view.slot.addEventListener("pointerdown", (event) => this.onDown(view, event as PointerEvent));
    view.slot.addEventListener("pointermove", (event) => this.onMove(view, event as PointerEvent));
    view.slot.addEventListener("pointerup", (event) => this.onUp(view, event as PointerEvent));
    view.slot.addEventListener("pointercancel", (event) => {
      event.stopPropagation();
      this.cancelGesture();
    });
    view.slot.addEventListener("click", stopEvent);
    view.root.append(view.slot);
    return view;
  }

  private fillFace(view: View, m: MediaPlayer): void {
    const title = nonEmpty(m.title) ?? "Now playing";
    const artist = nonEmpty(m.artist);
    const album = view.size === "card" ? nonEmpty(m.album) : null;
    const art = nonEmpty(m.art);
    const cover = el(
      "span",
      { class: "music-cover", "aria-hidden": "true" },
      art === null
        ? null
        : el("img", {
            class: "music-art",
            src: art,
            alt: "",
            draggable: "false",
            onerror: (event: Event) => {
              (event.target as HTMLImageElement).hidden = true;
            },
          }),
      el("span", { class: "music-pause-mark" }, el("span"), el("span")),
    );
    const titleBox = el(
      "span",
      { class: "music-title-box" },
      el("span", { class: "music-title", text: title }),
    );
    view.titleBox = titleBox;
    view.elapsed = null;
    view.fill = null;
    let progress: HTMLElement | null = null;
    if (hasProgress(m)) {
      view.fill = el("span", { class: "music-fill" });
      const bar = el("span", { class: "music-bar" }, view.fill);
      if (view.size === "card") {
        view.elapsed = el("span", { class: "music-elapsed" });
        const total = el("span", { class: "music-total", text: clockText(Math.round(m.duration)) });
        progress = el("span", { class: "music-progress" }, view.elapsed, bar, total);
      } else {
        progress = el("span", { class: "music-progress" }, bar);
      }
    }
    const byline = artist === null ? "" : ` by ${artist}`;
    const action = m.state === "playing" ? "Tap to pause" : "Tap to play";
    view.face.setAttribute(
      "aria-label",
      `${m.state === "playing" ? "Now playing" : "Paused"}: ${title}${byline}. ${action}`,
    );
    view.face.replaceChildren(
      cover,
      el(
        "span",
        { class: "music-text" },
        titleBox,
        artist === null ? null : el("span", { class: "music-artist", text: artist }),
        album === null ? null : el("span", { class: "music-album", text: album }),
        progress,
      ),
    );
    fitLabel(titleBox);
  }

  private renderProgress(): void {
    const m = this.media;
    if (m === null || !hasProgress(m)) return;
    let seconds = m.position;
    if (m.state === "playing" && m.position_at !== null) {
      const measured = Date.parse(m.position_at);
      if (!Number.isNaN(measured)) seconds += (this.now() - measured) / 1000;
    }
    seconds = Math.min(m.duration, Math.max(0, seconds));
    const percent = `${Math.round((seconds / m.duration) * 1000) / 10}%`;
    for (const view of Object.values(this.views)) {
      if (view.elapsed !== null) view.elapsed.textContent = clockText(Math.floor(seconds));
      if (view.fill !== null) view.fill.style.width = percent;
    }
  }

  private onDown(view: View, event: PointerEvent): void {
    event.stopPropagation();
    if (this.media === null) return;
    this.cancelGesture();
    // A touch outside the open volume panel, the card included, only closes it.
    if (this.volume !== null) {
      this.closeVolume();
      return;
    }
    if (typeof view.slot.setPointerCapture === "function") {
      try {
        view.slot.setPointerCapture(event.pointerId);
      } catch {
        // The pointer is already gone; moves outside the slot are then missed.
      }
    }
    const gesture: Gesture = {
      view,
      x: event.clientX,
      y: event.clientY,
      at: this.now(),
      dx: 0,
      dy: 0,
      moved: false,
      longPressed: false,
      timer: setTimeout(() => {
        gesture.longPressed = true;
        if (!gesture.moved && this.hasVolume()) this.openVolume();
      }, LONG_PRESS_MS),
    };
    this.gesture = gesture;
  }

  private onMove(view: View, event: PointerEvent): void {
    event.stopPropagation();
    const gesture = this.gesture;
    if (gesture === null || gesture.view !== view || gesture.longPressed) return;
    gesture.dx = event.clientX - gesture.x;
    gesture.dy = event.clientY - gesture.y;
    if (Math.abs(gesture.dx) >= TAP_MOVE_PX || Math.abs(gesture.dy) >= TAP_MOVE_PX) {
      gesture.moved = true;
      clearTimeout(gesture.timer);
    }
    const skip = gesture.moved ? this.skipFor(gesture) : null;
    view.slot.classList.toggle("swiping", skip !== null);
    view.face.style.transform = skip === null ? "" : `translateX(${gesture.dx}px)`;
    view.hint.textContent = skip === "next" ? "Next" : skip === "previous" ? "Previous" : "";
    view.hint.className = skip === null ? "music-hint" : `music-hint ${skip}`;
  }

  private onUp(view: View, event: PointerEvent): void {
    event.stopPropagation();
    const gesture = this.gesture;
    if (gesture === null || gesture.view !== view) return;
    this.cancelGesture();
    if (gesture.longPressed) return;
    if (!gesture.moved) {
      if (this.now() - gesture.at < TAP_MS) this.playPause();
      return;
    }
    const skip = this.skipFor(gesture);
    if (skip !== null && Math.abs(gesture.dx) > SWIPE_PX) {
      this.opts.send({ type: "media_action", action: skip });
    }
  }

  // The skip a sideways drag points at, when that direction is allowed.
  private skipFor(gesture: Gesture): "next" | "previous" | null {
    const can = this.media?.can;
    if (can === undefined || Math.abs(gesture.dx) <= 2 * Math.abs(gesture.dy)) return null;
    if (gesture.dx < 0) return can.next ? "next" : null;
    if (gesture.dx > 0) return can.previous ? "previous" : null;
    return null;
  }

  private playPause(): void {
    const m = this.media;
    if (m === null || (m.state === "playing" && !m.can.pause)) return;
    this.opts.send({ type: "media_action", action: "play_pause" });
  }

  private cancelGesture(): void {
    const gesture = this.gesture;
    if (gesture === null) return;
    this.gesture = null;
    clearTimeout(gesture.timer);
    gesture.view.slot.classList.remove("swiping");
    gesture.view.face.style.transform = "";
    gesture.view.hint.textContent = "";
    gesture.view.hint.className = "music-hint";
  }

  // The panel needs a known level to step from, so a player without one gets no panel.
  private hasVolume(): boolean {
    const m = this.media;
    if (m === null) return false;
    return m.can.volume && m.volume !== null;
  }

  private openVolume(): void {
    if (this.volume !== null) return;
    this.level = this.media?.volume ?? 0;
    const value = el("span", { class: "music-volume-value" });
    const fill = el("span", { class: "music-slider-fill" });
    const thumb = el("span", { class: "music-slider-thumb" });
    const slider = el(
      "div",
      {
        class: "music-slider",
        role: "slider",
        "aria-label": "Music volume",
        "aria-valuemin": 0,
        "aria-valuemax": 100,
      },
      el("span", { class: "music-slider-track" }, fill),
      thumb,
    );
    slider.addEventListener("pointerdown", (event) => this.onSliderDown(event as PointerEvent));
    slider.addEventListener("pointermove", (event) => this.onSliderMove(event as PointerEvent));
    slider.addEventListener("pointerup", () => this.onSliderUp());
    slider.addEventListener("pointercancel", () => this.onSliderUp());
    const source = nonEmpty(this.media?.source ?? null);
    const panel = el(
      "section",
      {
        class: "music-volume",
        "aria-label": "Music volume",
        onpointerdown: (event: Event) => {
          event.stopPropagation();
          this.touchVolume();
        },
        onpointermove: (event: Event) => {
          event.stopPropagation();
          if (this.volume?.dragging) this.touchVolume();
        },
        onpointerup: stopEvent,
        onclick: stopEvent,
      },
      el(
        "div",
        { class: "music-volume-head" },
        el("span", { class: "music-volume-label", text: "Volume" }),
        value,
      ),
      el(
        "div",
        { class: "music-volume-row" },
        el("button", {
          type: "button",
          class: "music-volume-down",
          "aria-label": "Volume down",
          text: "-",
          onclick: () => this.stepVolume(-VOLUME_STEP),
        }),
        slider,
        el("button", {
          type: "button",
          class: "music-volume-up",
          "aria-label": "Volume up",
          text: "+",
          onclick: () => this.stepVolume(VOLUME_STEP),
        }),
      ),
      source === null
        ? null
        : el("span", { class: "music-volume-source", text: `Playing on ${source}` }),
    );
    const scrim = el("div", {
      class: "music-scrim",
      onpointerdown: stopEvent,
      onpointermove: stopEvent,
      onpointerup: stopEvent,
      onclick: (event: Event) => {
        event.stopPropagation();
        this.closeVolume();
      },
    });
    this.volume = { scrim, panel, value, fill, thumb, slider, dragging: false };
    this.element.prepend(scrim);
    this.applySize();
    this.renderLevel();
    this.touchVolume();
  }

  private closeVolume(): void {
    const volume = this.volume;
    if (volume === null) return;
    this.flushLevel();
    this.volume = null;
    volume.scrim.remove();
    volume.panel.remove();
    for (const view of Object.values(this.views)) view.root.classList.remove("adjusting");
    if (this.volumeCloseTimer !== null) clearTimeout(this.volumeCloseTimer);
    this.volumeCloseTimer = null;
  }

  // Restart the countdown that closes the volume panel.
  private touchVolume(): void {
    if (this.volumeCloseTimer !== null) clearTimeout(this.volumeCloseTimer);
    this.volumeCloseTimer = setTimeout(() => this.closeVolume(), VOLUME_CLOSE_MS);
  }

  private renderLevel(): void {
    const volume = this.volume;
    if (volume === null) return;
    const percent = Math.round(this.level * 100);
    volume.value.textContent = `${percent}%`;
    volume.fill.style.width = `${percent}%`;
    volume.thumb.style.left = `${percent}%`;
    volume.slider.setAttribute("aria-valuenow", String(percent));
  }

  private stepVolume(step: number): void {
    this.setLevel(this.level + step);
    this.pendingLevel = this.level;
    this.flushLevel();
  }

  private onSliderDown(event: PointerEvent): void {
    const volume = this.volume;
    if (volume === null) return;
    volume.dragging = true;
    if (typeof volume.slider.setPointerCapture === "function") {
      try {
        volume.slider.setPointerCapture(event.pointerId);
      } catch {
        // The pointer is already gone; moves outside the slider are then missed.
      }
    }
    this.dragTo(event.clientX);
  }

  private onSliderMove(event: PointerEvent): void {
    if (this.volume?.dragging) this.dragTo(event.clientX);
  }

  private onSliderUp(): void {
    if (this.volume !== null) this.volume.dragging = false;
  }

  private dragTo(x: number): void {
    const volume = this.volume;
    if (volume === null) return;
    const rect = volume.slider.getBoundingClientRect();
    if (rect.width <= 0) return;
    this.setLevel((x - rect.left) / rect.width);
    this.queueLevel();
  }

  private setLevel(level: number): void {
    this.level = Math.round(Math.min(1, Math.max(0, level)) * 100) / 100;
    this.renderLevel();
  }

  // Send the level now, or once the throttle window has passed, keeping only the latest.
  private queueLevel(): void {
    this.pendingLevel = this.level;
    if (this.volumeSendTimer !== null) return;
    const wait = this.lastLevelSent + VOLUME_THROTTLE_MS - this.now();
    if (wait <= 0) this.flushLevel();
    else this.volumeSendTimer = setTimeout(() => this.flushLevel(), wait);
  }

  private flushLevel(): void {
    if (this.volumeSendTimer !== null) clearTimeout(this.volumeSendTimer);
    this.volumeSendTimer = null;
    const level = this.pendingLevel;
    if (level === null) return;
    this.pendingLevel = null;
    this.lastLevelSent = this.now();
    this.opts.send({ type: "media_action", action: "volume", level });
  }
}

function stopEvent(event: Event): void {
  event.stopPropagation();
}

function nonEmpty(value: string | null): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function hasProgress(m: MediaPlayer): m is MediaPlayer & { duration: number; position: number } {
  return (
    typeof m.duration === "number" &&
    m.duration > 0 &&
    typeof m.position === "number" &&
    Number.isFinite(m.position)
  );
}
