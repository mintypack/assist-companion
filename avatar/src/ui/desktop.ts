import { el } from "../dom";
import { micUnavailableReason, startMic } from "../mic";
import type { ClientMessage, ServerMessage, Timing } from "../protocol";

const LOG_LIMIT = 500;
const TIMING_LIMIT = 50;

type Direction = "in" | "out";

export interface DesktopOptions {
  // The frame the stage lives in; presets and the resize handle change its size.
  frame: HTMLElement;
  settings: HTMLElement;
  send(message: ClientMessage): void;
  sendBinary(data: ArrayBuffer): void;
  // Called on a user gesture that needs audio output.
  resumeAudio(): void;
  onMicLevel(level: number | null): void;
}

interface Mic {
  stop(): void;
}

// The desktop side panel: push-to-talk, a text box, a size preview, device settings,
// the event log and per-turn timings.
export class DesktopPanel {
  readonly element: HTMLElement;
  private readonly status = el("div", { class: "conn-status", text: "connecting" });
  private readonly micNote = el("p", { class: "note", hidden: true });
  private readonly talk = el("button", { type: "button", class: "talk", text: "Hold to talk" });
  private readonly sizeLabel = el("span", { class: "size-label" });
  private readonly log = el("ol", { class: "log" });
  private readonly timings = el("ol", { class: "timings" });

  private held = false;
  private mic: Mic | null = null;
  // Audio is sent only after audio_start, once the mic is running and the button still held.
  private streaming = false;
  private sawListening = false;
  // Bumped on every press, so a mic that finishes starting after its press ended is stopped.
  private pressId = 0;
  private level = 0;
  private levelFrame = 0;
  private lastBinary: { row: HTMLElement; dir: Direction; frames: number; bytes: number } | null =
    null;

  constructor(private readonly opts: DesktopOptions) {
    this.element = el(
      "aside",
      { class: "panel" },
      el(
        "div",
        { class: "panel-head" },
        el("h1", { text: "Stage" }),
        el("a", { href: "/", text: "Chat" }),
        el("a", { href: "/settings", text: "Settings" }),
      ),
      this.status,
      this.talkSection(),
      this.textSection(),
      this.sizeSection(),
      el("section", {}, el("h2", { text: "Device settings" }), opts.settings),
      el("section", {}, el("h2", { text: "Timings" }), this.timings),
      el("section", { class: "log-section" }, el("h2", { text: "Event log" }), this.log),
    );
    new ResizeObserver(() => this.updateSizeLabel()).observe(opts.frame);
  }

  setStatus(text: string): void {
    this.status.textContent = text;
  }

  logIn(data: ServerMessage | ArrayBuffer): void {
    this.addRow("in", data);
  }

  logOut(data: ClientMessage | ArrayBuffer): void {
    // Keep the access token out of the log.
    if (!(data instanceof ArrayBuffer) && data.type === "hello" && data.token !== undefined) {
      this.addRow("out", { ...data, token: "(hidden)" });
      return;
    }
    this.addRow("out", data);
  }

  handle(m: ServerMessage): void {
    if (m.type === "timing") this.addTiming(m);
    if (!this.streaming) return;
    // The server refused or dropped the utterance; its audio would only draw errors.
    // An error before listening answers audio_start; later errors are followed by idle.
    if (m.type === "state" && m.state === "listening") this.sawListening = true;
    const refused = m.type === "error" && !this.sawListening;
    const ended = m.type === "state" && m.state === "idle" && this.sawListening;
    if (m.type === "stand_down" || refused || ended) this.stopMic();
  }

  private talkSection(): HTMLElement {
    const reason = micUnavailableReason();
    if (reason !== null) {
      this.talk.disabled = true;
      this.showMicNote(reason);
    }
    this.talk.addEventListener("pointerdown", (event) => {
      this.talk.setPointerCapture(event.pointerId);
      this.press();
    });
    this.talk.addEventListener("pointerup", () => this.release());
    this.talk.addEventListener("pointercancel", () => this.release());
    document.addEventListener("keydown", (event) => {
      if (event.code !== "Space" || event.repeat || isTextField(event.target)) return;
      event.preventDefault();
      this.press();
    });
    document.addEventListener("keyup", (event) => {
      if (event.code !== "Space" || isTextField(event.target)) return;
      event.preventDefault();
      this.release();
    });
    // A key released while the window is not focused never reaches the page.
    window.addEventListener("blur", () => this.release());
    return el(
      "section",
      {},
      el("h2", { text: "Push to talk" }),
      this.talk,
      el("p", { class: "hint", text: "Or hold the space bar." }),
      this.micNote,
    );
  }

  private textSection(): HTMLElement {
    const input = el("input", { type: "text", placeholder: "Say something" });
    const form = el(
      "form",
      { class: "text-form" },
      input,
      el("button", { type: "submit", text: "Send" }),
    );
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const text = input.value.trim();
      if (text === "") return;
      this.opts.resumeAudio();
      this.opts.send({ type: "text", text });
      input.value = "";
    });
    return el("section", {}, el("h2", { text: "Text" }), form);
  }

  private sizeSection(): HTMLElement {
    const presets: Record<string, [number, number] | null> = {
      Fill: null,
      "Tablet landscape 1280x800": [1280, 800],
      "Tablet portrait 800x1280": [800, 1280],
    };
    const choice = el(
      "select",
      {},
      ...Object.keys(presets).map((name) => el("option", { value: name, text: name })),
    );
    choice.addEventListener("change", () => {
      const size = presets[choice.value];
      const frame = this.opts.frame;
      frame.style.width = size ? `${size[0]}px` : "";
      frame.style.height = size ? `${size[1]}px` : "";
    });
    return el(
      "section",
      {},
      el("h2", { text: "Preview size" }),
      choice,
      el("p", { class: "hint" }, this.sizeLabel, ". Drag the frame corner to resize."),
    );
  }

  private updateSizeLabel(): void {
    const width = this.opts.frame.clientWidth;
    const height = this.opts.frame.clientHeight;
    const orient = width >= height ? "landscape" : "portrait";
    this.sizeLabel.textContent = `${width}x${height}, ${orient}`;
  }

  private press(): void {
    if (this.held || this.talk.disabled) return;
    this.held = true;
    this.talk.classList.add("held");
    this.opts.resumeAudio();
    const id = ++this.pressId;
    const current = () => id === this.pressId;
    startMic(
      (pcm) => {
        if (current() && this.streaming) this.opts.sendBinary(pcm.buffer as ArrayBuffer);
      },
      (level) => {
        if (current() && this.mic !== null) this.queueLevel(level);
      },
    ).then(
      (mic) => {
        if (!current() || !this.held || this.mic !== null) {
          mic.stop();
          if (current()) this.opts.onMicLevel(null);
          return;
        }
        this.mic = mic;
        this.micNote.hidden = true;
        this.streaming = true;
        this.sawListening = false;
        this.opts.send({ type: "audio_start", sample_rate: 16000 });
      },
      (error: unknown) => {
        if (!current()) return;
        this.held = false;
        this.talk.classList.remove("held");
        const message = error instanceof Error ? error.message : String(error);
        this.showMicNote(`The microphone could not start: ${message}`);
      },
    );
  }

  private release(): void {
    if (!this.held) return;
    this.held = false;
    this.talk.classList.remove("held");
    if (this.mic === null) return;
    const streaming = this.streaming;
    // Stopping sends the last partial batch, so audio_end follows every frame.
    this.stopMic();
    if (streaming) this.opts.send({ type: "audio_end" });
  }

  private stopMic(): void {
    this.mic?.stop();
    this.mic = null;
    this.streaming = false;
    cancelAnimationFrame(this.levelFrame);
    this.levelFrame = 0;
    this.opts.onMicLevel(null);
  }

  // Pass on at most one mic level per animation frame.
  private queueLevel(level: number): void {
    this.level = level;
    if (this.levelFrame !== 0) return;
    this.levelFrame = requestAnimationFrame(() => {
      this.levelFrame = 0;
      this.opts.onMicLevel(this.level);
    });
  }

  private showMicNote(text: string): void {
    this.micNote.textContent = text;
    this.micNote.hidden = false;
  }

  private addRow(dir: Direction, data: ServerMessage | ClientMessage | ArrayBuffer): void {
    if (data instanceof ArrayBuffer) {
      const last = this.lastBinary;
      if (last !== null && last.dir === dir && this.log.firstChild === last.row) {
        last.frames += 1;
        last.bytes += data.byteLength;
        const body = last.row.querySelector(".body");
        if (body !== null) body.textContent = binarySummary(dir, last.frames, last.bytes);
        return;
      }
      const row = this.prependRow(dir, binarySummary(dir, 1, data.byteLength));
      this.lastBinary = { row, dir, frames: 1, bytes: data.byteLength };
      return;
    }
    this.prependRow(dir, JSON.stringify(data));
  }

  private prependRow(dir: Direction, text: string): HTMLElement {
    const row = el(
      "li",
      { class: dir },
      el("span", { class: "dir", text: dir }),
      el("span", { class: "time", text: clock(new Date()) }),
      el("span", { class: "body", text }),
    );
    this.log.prepend(row);
    while (this.log.childElementCount > LOG_LIMIT) this.log.lastElementChild?.remove();
    return row;
  }

  private addTiming(t: Timing): void {
    const parts = [
      ["STT", t.stt_ms],
      ["first token", t.first_token_ms],
      ["first audio", t.first_audio_ms],
      ["total", t.total_ms],
    ] as const;
    const text = parts.map(([name, ms]) => `${name} ${ms === null ? "-" : `${ms} ms`}`).join(", ");
    this.timings.prepend(
      el("li", {}, el("span", { class: "time", text: clock(new Date()) }), text),
    );
    while (this.timings.childElementCount > TIMING_LIMIT) this.timings.lastElementChild?.remove();
  }
}

function binarySummary(dir: Direction, frames: number, bytes: number): string {
  return `audio ${dir} ${frames} frame${frames === 1 ? "" : "s"}, ${bytes} bytes`;
}

function clock(date: Date): string {
  const pad = (n: number, width = 2) => String(n).padStart(width, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
}

function isTextField(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    target instanceof HTMLTextAreaElement ||
    target instanceof HTMLSelectElement ||
    (target instanceof HTMLInputElement && target.type !== "button" && target.type !== "submit")
  );
}
