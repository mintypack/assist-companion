import { el } from "../dom";
import type { ReminderAction, ReminderItem } from "../protocol";

export interface TimerPanelOptions {
  send(message: ReminderAction): void;
  // Server clock in milliseconds, for countdowns.
  serverNow(): number;
  // Local wall clock in milliseconds, for the pop-up's own timeouts.
  now(): number;
}

// A countdown that the tick refreshes: a chip, the details pop-up, or a list row.
interface Live {
  item: ReminderItem;
  time: HTMLElement;
  fill: HTMLElement | null;
  // Marked "soon" in its last minute.
  marked: HTMLElement | null;
}

type View = { kind: "detail"; id: string } | { kind: "list" };

const MAX_CHIPS = 3;
const SOON_MS = 60_000;
const IDLE_CLOSE_MS = 15_000;
const CANCEL_CONFIRM_MS = 3_000;
const ADD_MINUTES = [1, 5];

// Countdown chips for running timers, soonest first, with a details pop-up per timer and a
// list of all timers when there are more than the chips show.
export class TimerPanel {
  readonly element = el("div", { class: "timer-panel" });
  private readonly chipList = el("div", {
    class: "timer-chips",
    onpointerdown: stopEvent,
    onpointerup: stopEvent,
    onclick: stopEvent,
  });
  private timers: ReminderItem[] = [];
  private chips: Live[] = [];
  private sheetLive: Live[] = [];
  private sheet: HTMLElement | null = null;
  private view: View | null = null;
  private connected = false;
  // Local time of the last touch on the pop-up.
  private touchedAt = 0;
  // Local time until which the Cancel button waits for its second tap.
  private cancelArmedUntil = 0;
  private cancelButton: HTMLButtonElement | null = null;

  constructor(private readonly opts: TimerPanelOptions) {
    this.element.append(this.chipList);
  }

  // The running timers from a new list.
  update(timers: ReminderItem[]): void {
    this.connected = true;
    this.timers = [...timers].sort((a, b) => Date.parse(a.due) - Date.parse(b.due));
    this.renderChips();
    if (this.view?.kind === "detail" && !this.find(this.view.id)) this.close();
    else if (this.view?.kind === "list" && this.timers.length === 0) this.close();
    else this.renderSheet();
    this.tick();
  }

  disconnected(): void {
    this.connected = false;
    this.renderSheet();
  }

  close(): void {
    this.view = null;
    this.cancelArmedUntil = 0;
    this.renderSheet();
  }

  tick(): void {
    const now = this.opts.serverNow();
    for (const live of [...this.chips, ...this.sheetLive]) {
      const remaining = Date.parse(live.item.due) - now;
      live.time.textContent = clockText(Math.ceil(remaining / 1000));
      if (live.fill !== null) live.fill.style.width = `${elapsedPercent(live.item, now)}%`;
      live.marked?.classList.toggle("soon", remaining < SOON_MS);
    }
    if (this.view === null) return;
    const local = this.opts.now();
    if (local - this.touchedAt >= IDLE_CLOSE_MS) {
      this.close();
      return;
    }
    if (this.cancelArmedUntil !== 0 && local >= this.cancelArmedUntil) {
      this.cancelArmedUntil = 0;
      if (this.cancelButton !== null) this.cancelButton.textContent = "Cancel timer";
    }
  }

  private find(id: string): ReminderItem | undefined {
    return this.timers.find((item) => item.id === id);
  }

  private open(view: View): void {
    this.view = view;
    this.cancelArmedUntil = 0;
    this.touchedAt = this.opts.now();
    this.renderSheet();
    this.tick();
  }

  private renderChips(): void {
    const labelled = this.timers.length > 1;
    const shown = this.timers.slice(0, MAX_CHIPS);
    this.chips = [];
    const buttons = shown.map((item) => {
      const time = el("span", { class: "timer-time" });
      const fill = el("span", { class: "timer-fill" });
      const chip = el(
        "button",
        {
          type: "button",
          class: "timer-chip",
          "aria-label": `${item.text} timer, show details`,
          onclick: () => this.open({ kind: "detail", id: item.id }),
        },
        time,
        el("span", { class: "timer-bar" }, fill),
        labelled
          ? el(
              "span",
              { class: "timer-label-box" },
              el("span", { class: "timer-label", text: item.text }),
            )
          : null,
      );
      this.chips.push({ item, time, fill, marked: chip });
      return chip;
    });
    const more = this.timers.length - shown.length;
    if (more > 0) {
      buttons.push(
        el("button", {
          type: "button",
          class: "timer-more",
          text: `+${more} more`,
          onclick: () => this.open({ kind: "list" }),
        }),
      );
    }
    this.chipList.replaceChildren(...buttons);
    for (const box of this.chipList.querySelectorAll<HTMLElement>(".timer-label-box")) {
      fitLabel(box);
    }
  }

  private renderSheet(): void {
    this.sheetLive = [];
    this.cancelButton = null;
    const view = this.view;
    if (view === null) {
      this.sheet?.remove();
      this.sheet = null;
      return;
    }
    const item = view.kind === "detail" ? this.find(view.id) : undefined;
    const panel = item !== undefined ? this.detailPanel(item) : this.listPanel();
    const sheet = el(
      "div",
      {
        class: "timer-sheet",
        onpointerdown: (event: Event) => {
          this.touchedAt = this.opts.now();
          stopEvent(event);
        },
        onpointerup: stopEvent,
        onclick: stopEvent,
      },
      el("div", { class: "timer-scrim", onclick: () => this.close() }),
      panel,
    );
    if (this.sheet === null) this.element.append(sheet);
    else this.sheet.replaceWith(sheet);
    this.sheet = sheet;
  }

  private detailPanel(item: ReminderItem): HTMLElement {
    const time = el("span", { class: "timer-big" });
    const fill = el("span", { class: "timer-fill" });
    const section = el(
      "section",
      { class: "timer-sheet-panel", "aria-label": `${item.text} timer` },
      this.head(el("span", { class: "timer-sheet-label", text: "Timer" })),
      el("h2", { class: "timer-title", text: item.text }),
      time,
      el("span", { class: "timer-bar big" }, fill),
      el("p", { class: "timer-sheet-detail", text: timerSummary(item) }),
      el(
        "div",
        { class: "timer-sheet-actions" },
        ADD_MINUTES.map((minutes) =>
          this.actionButton(`+${minutes} min`, "timer-add", () =>
            this.opts.send({ type: "reminder_action", id: item.id, action: "add_time", minutes }),
          ),
        ),
        this.cancel(item),
      ),
    );
    this.sheetLive.push({ item, time, fill, marked: section });
    return section;
  }

  private cancel(item: ReminderItem): HTMLButtonElement {
    const armed = this.cancelArmedUntil !== 0;
    const button = this.actionButton(
      armed ? "Tap again to cancel" : "Cancel timer",
      "timer-cancel",
      () => {
        if (this.cancelArmedUntil === 0) {
          this.cancelArmedUntil = this.opts.now() + CANCEL_CONFIRM_MS;
          button.textContent = "Tap again to cancel";
          return;
        }
        this.opts.send({ type: "reminder_action", id: item.id, action: "cancel" });
        this.close();
      },
    );
    this.cancelButton = button;
    return button;
  }

  private actionButton(text: string, className: string, onclick: () => void): HTMLButtonElement {
    return el("button", {
      type: "button",
      class: className,
      text,
      disabled: !this.connected,
      onclick,
    });
  }

  private listPanel(): HTMLElement {
    const rows = this.timers.map((item) => {
      const time = el("span", { class: "timer-list-time" });
      const row = el(
        "button",
        {
          type: "button",
          class: "timer-list-row",
          onclick: () => this.open({ kind: "detail", id: item.id }),
        },
        el(
          "span",
          { class: "timer-list-text" },
          el("span", { class: "timer-list-label", text: item.text }),
          el("span", { class: "timer-list-detail", text: listSummary(item) }),
        ),
        time,
      );
      this.sheetLive.push({ item, time, fill: null, marked: row });
      return row;
    });
    return el(
      "section",
      { class: "timer-sheet-panel", "aria-label": "All timers" },
      this.head(el("h2", { class: "timer-list-title", text: `${this.timers.length} timers` })),
      el("div", { class: "timer-list" }, rows),
    );
  }

  private head(title: HTMLElement): HTMLElement {
    return el(
      "div",
      { class: "timer-sheet-head" },
      title,
      el("button", {
        type: "button",
        class: "timer-close",
        text: "Close",
        onclick: () => this.close(),
      }),
    );
  }
}

function stopEvent(event: Event): void {
  event.stopPropagation();
}

// A label wider than its chip scrolls sideways by the overflow.
export function fitLabel(box: HTMLElement): void {
  const label = box.firstElementChild as HTMLElement | null;
  if (label === null) return;
  const overflow = label.scrollWidth - box.clientWidth;
  box.classList.toggle("scrolling", overflow > 0);
  if (overflow > 0) label.style.setProperty("--scroll", `${-overflow}px`);
}

function elapsedPercent(item: ReminderItem, now: number): number {
  const start = Date.parse(item.created);
  const total = Date.parse(item.due) - start;
  if (!(total > 0)) return 100;
  const share = Math.min(1, Math.max(0, (now - start) / total));
  return Math.round(share * 1000) / 10;
}

// m:ss, or h:mm:ss from an hour; negative counts as zero.
export function clockText(totalSeconds: number): string {
  const seconds = Math.max(0, totalSeconds);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

// HH:MM in the server's local time, read from the ISO text.
export function localClock(iso: string): string {
  return iso.slice(11, 16);
}

function totalMinutes(item: ReminderItem): number {
  return Math.max(1, Math.round((Date.parse(item.due) - Date.parse(item.created)) / 60_000));
}

function timerSummary(item: ReminderItem): string {
  const minutes = totalMinutes(item);
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  let length = `${minutes} minute`;
  if (h > 0) length = m === 0 ? `${h} hour` : `${h} h ${m} min`;
  return `${length} timer, ends at ${localClock(item.due)}`;
}

function listSummary(item: ReminderItem): string {
  const minutes = totalMinutes(item);
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  const length = h > 0 ? `${h} h ${m} min` : `${m} min`;
  return `${length}, ends ${localClock(item.due)}`;
}
