import { el } from "../dom";
import type { ReminderAction, ReminderItem, RemindersMessage, RepeatInfo } from "../protocol";
import type { RingControl } from "../ring";

export interface ReminderBoardOptions {
  send(message: ReminderAction): void;
  ring: RingControl;
  // Local wall clock in milliseconds.
  now?: () => number;
  // Called when the alarm card appears or goes.
  onAlarmChange?: (shown: boolean) => void;
}

interface Chip {
  item: ReminderItem;
  time: HTMLElement;
  fill: HTMLElement;
}

interface Alarm {
  key: string;
  item: ReminderItem;
  card: HTMLElement;
  media: HTMLElement;
  detail: HTMLElement;
}

// Remaining time of a timer when this page first saw it with this due time.
interface Sighting {
  due: number;
  remaining: number;
}

// Countdown chips for running timers and the alarm card for ringing items, drawn from the
// reminders list. The ring runs while any item rings.
export class ReminderBoard {
  readonly element = el("div", { class: "reminders" });
  private readonly chipList = el("div", { class: "timer-chips" });
  private readonly alarmArea = el("div", { class: "alarm-area" });
  private readonly now: () => number;
  // Server clock minus local clock, from the latest list.
  private offset = 0;
  private chips: Chip[] = [];
  private alarm: Alarm | null = null;
  private sightings = new Map<string, Sighting>();

  constructor(
    host: HTMLElement,
    private readonly opts: ReminderBoardOptions,
  ) {
    this.now = opts.now ?? Date.now;
    this.element.append(this.chipList, this.alarmArea);
    host.append(this.element);
  }

  get alarmShown(): boolean {
    return this.alarm !== null;
  }

  update(message: RemindersMessage): void {
    const serverNow = Date.parse(message.now);
    if (Number.isFinite(serverNow)) this.offset = serverNow - this.now();
    this.renderChips(message.items.filter(isRunningTimer));
    const ringing = message.items
      .filter((item) => item.status === "ringing")
      .sort((a, b) => Date.parse(a.due) - Date.parse(b.due));
    this.renderAlarm(ringing);
    this.tick();
  }

  // Refresh the countdowns, the ringing time, and the ring video; called each second.
  tick(): void {
    const now = this.serverNow();
    for (const chip of this.chips) {
      const remaining = Date.parse(chip.item.due) - now;
      chip.time.textContent = clockText(Math.ceil(remaining / 1000));
      chip.fill.style.width = `${this.elapsedShare(chip.item, remaining)}%`;
    }
    if (this.alarm === null) return;
    if (this.alarm.item.kind === "timer") {
      this.alarm.detail.textContent = timerDetail(this.alarm.item, now);
    }
    this.placeVideo(this.alarm);
  }

  // Show the ring video at the top of the card, or nothing once the ring dropped it.
  private placeVideo(alarm: Alarm): void {
    const video = this.opts.ring.videoElement();
    if (video === null) {
      alarm.media.replaceChildren();
    } else if (video.parentElement !== alarm.media) {
      alarm.media.replaceChildren(video);
    }
    alarm.card.classList.toggle("has-video", video !== null);
  }

  private serverNow(): number {
    return this.now() + this.offset;
  }

  private renderChips(timers: ReminderItem[]): void {
    const now = this.serverNow();
    const seen = new Map<string, Sighting>();
    for (const item of timers) {
      const due = Date.parse(item.due);
      const earlier = this.sightings.get(item.id);
      seen.set(
        item.id,
        earlier !== undefined && earlier.due === due ? earlier : { due, remaining: due - now },
      );
    }
    this.sightings = seen;
    this.chips = timers.map((item) => {
      const time = el("span", { class: "timer-time" });
      const fill = el("div", { class: "timer-fill" });
      return { item, time, fill };
    });
    this.chipList.replaceChildren(
      ...this.chips.map((chip) =>
        el(
          "div",
          { class: "timer-chip" },
          el(
            "div",
            { class: "timer-row" },
            el("span", { class: "timer-label", text: chip.item.text }),
            chip.time,
          ),
          el("div", { class: "timer-bar" }, chip.fill),
        ),
      ),
    );
  }

  // Percent of the time left at first sight that has passed since.
  private elapsedShare(item: ReminderItem, remaining: number): number {
    const sighting = this.sightings.get(item.id);
    if (sighting === undefined || sighting.remaining <= 0) return 100;
    const share = 1 - Math.max(0, remaining) / sighting.remaining;
    return Math.round(Math.min(1, Math.max(0, share)) * 1000) / 10;
  }

  private renderAlarm(ringing: ReminderItem[]): void {
    const wasShown = this.alarm !== null;
    const first = ringing[0];
    if (first === undefined) {
      this.alarmArea.replaceChildren();
      this.alarm = null;
      if (wasShown) {
        this.opts.ring.stop();
        this.opts.onAlarmChange?.(false);
      }
      return;
    }
    const key = JSON.stringify([first, ringing.length]);
    if (this.alarm?.key === key) return;
    this.alarm = this.buildAlarm(first, ringing.length - 1, key, !wasShown);
    this.alarmArea.replaceChildren(this.alarm.card);
    if (!wasShown) {
      this.opts.ring.start();
      this.opts.onAlarmChange?.(true);
    }
  }

  private buildAlarm(item: ReminderItem, more: number, key: string, enter: boolean): Alarm {
    const media = el("div", { class: "alarm-media" });
    const detail = el("p", { class: "alarm-detail", text: reminderDetail(item) });
    const card = el(
      "section",
      { class: enter ? "alarm-card enter" : "alarm-card" },
      media,
      el(
        "div",
        { class: "alarm-head" },
        el("span", {
          class: "alarm-label",
          text: item.kind === "timer" ? "Timer done" : "Reminder",
        }),
        more > 0 ? el("span", { class: "alarm-more", text: `+${more} more ringing` }) : null,
      ),
      el("h2", { text: item.text }),
      detail,
      this.actionButton("Done", "alarm-done", item.id, "done"),
      this.actionButton("Snooze 10 min", "alarm-snooze", item.id, "snooze"),
    );
    return { key, item, card, media, detail };
  }

  // The app layout treats a tap anywhere as an interrupt, so these taps stop here.
  private actionButton(
    text: string,
    className: string,
    id: string,
    action: ReminderAction["action"],
  ): HTMLButtonElement {
    const button = el("button", { type: "button", class: className, text });
    const stop = (event: Event) => event.stopPropagation();
    button.addEventListener("pointerdown", stop);
    button.addEventListener("pointerup", stop);
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      this.opts.send({ type: "reminder_action", id, action });
    });
    return button;
  }
}

function isRunningTimer(item: ReminderItem): boolean {
  return item.kind === "timer" && (item.status === "pending" || item.status === "snoozed");
}

// m:ss, or h:mm:ss from an hour; negative counts as zero.
function clockText(totalSeconds: number): string {
  const seconds = Math.max(0, totalSeconds);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(seconds % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

// HH:MM in the server's local time, read from the ISO text.
function localClock(iso: string): string {
  return iso.slice(11, 16);
}

function timerDetail(item: ReminderItem, now: number): string {
  const ringing = Math.floor((now - Date.parse(item.due)) / 1000);
  return `Rang at ${localClock(item.due)}. Ringing for ${clockText(ringing)}.`;
}

function reminderDetail(item: ReminderItem): string {
  if (item.kind === "timer") return "";
  if (item.repeat !== null) return repeatText(item.repeat);
  return `Due ${localClock(item.due)}`;
}

function repeatText(repeat: RepeatInfo): string {
  const days =
    repeat.days.length === 0
      ? "day"
      : repeat.days.map((day) => day.charAt(0).toUpperCase() + day.slice(1)).join(", ");
  return `Every ${days} at ${repeat.times.join(", ")}`;
}
