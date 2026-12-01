import { el } from "../dom";
import type { NotifyMessage } from "../protocol";

// The stage that speaks a reminder gets state thinking right after the notify.
const SPEAKER_WAIT_MS = 1500;
const SHOW_MS = 60_000;
// Matches the toast fade in styles.css.
const LEAVE_MS = 300;

interface Pending {
  key: string;
  timer: ReturnType<typeof setTimeout>;
}

// Shows due reminders on a stage that is not the one speaking them.
export class ReminderToast {
  private pending: Pending | null = null;
  private shown: { key: string; node: HTMLElement } | null = null;
  private timeout: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly host: HTMLElement) {}

  notify(message: NotifyMessage): void {
    if (message.kind !== "reminder") return;
    // The backend repeats notify when it retries the turn.
    const key = [...message.ids].sort().join("\n");
    if (this.pending?.key === key || this.shown?.key === key) return;
    this.cancelPending();
    const texts = [...message.texts];
    this.pending = {
      key,
      timer: setTimeout(() => {
        this.pending = null;
        this.show(key, texts);
      }, SPEAKER_WAIT_MS),
    };
  }

  // This stage started a turn, so it speaks the reminder itself.
  thinking(): void {
    this.cancelPending();
  }

  private cancelPending(): void {
    if (this.pending !== null) clearTimeout(this.pending.timer);
    this.pending = null;
  }

  private show(key: string, texts: string[]): void {
    const lines = texts.map((text) => el("p", { text: `Reminder: ${text}` }));
    if (this.shown === null) {
      const node = el("div", { class: "reminder-toast" });
      // The app layout treats a tap anywhere as an interrupt, so taps on the toast stop here.
      const stop = (event: Event) => event.stopPropagation();
      node.addEventListener("pointerdown", stop);
      node.addEventListener("pointerup", stop);
      node.addEventListener("click", (event) => {
        event.stopPropagation();
        this.dismiss();
      });
      this.host.append(node);
      this.shown = { key, node };
    }
    this.shown.key = key;
    this.shown.node.replaceChildren(...lines);
    if (this.timeout !== null) clearTimeout(this.timeout);
    this.timeout = setTimeout(() => this.dismiss(), SHOW_MS);
  }

  private dismiss(): void {
    if (this.timeout !== null) clearTimeout(this.timeout);
    this.timeout = null;
    if (this.shown === null) return;
    const node = this.shown.node;
    this.shown = null;
    node.classList.add("leaving");
    setTimeout(() => node.remove(), LEAVE_MS);
  }
}
