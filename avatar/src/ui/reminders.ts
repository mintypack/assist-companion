import { el } from "../dom";
import type { ReminderAction, ReminderItem, RemindersMessage } from "../protocol";
import { fetchMediaList, type RingControl } from "../ring";
import { ReminderCard, reminderDetail } from "./reminder-card";
import { clockText, localClock, TimerPanel } from "./timers";

export interface ReminderBoardOptions {
  send(message: ReminderAction): void;
  ring: RingControl;
  // Local wall clock in milliseconds.
  now?: () => number;
  // Called when a card (alarm or reminder) appears or goes.
  onAlarmChange?: (shown: boolean) => void;
  // The urls of the reminder pictures and videos.
  listMedia?: () => Promise<string[]>;
}

interface Alarm {
  key: string;
  item: ReminderItem;
  card: HTMLElement;
  media: HTMLElement;
  detail: HTMLElement;
}

type AlarmAction = "done" | "snooze";

const REMINDER_MEDIA_URL = "/api/stage/reminder-media";

// A stage cut off from the backend stops ringing on its own after this long, like the backend does.
const RING_TIMEOUT_MS = 10 * 60 * 1000;

// Timer chips (see TimerPanel) and the alarm card for ringing items, drawn from the reminders
// list. The ring runs while any item rings.
export class ReminderBoard {
  readonly element = el("div", { class: "reminders" });
  private readonly timers: TimerPanel;
  private readonly alarmArea = el("div", { class: "alarm-area" });
  private readonly now: () => number;
  // Server clock minus local clock, from the latest list.
  private offset = 0;
  private alarm: Alarm | null = null;
  // The reminder card for delivering items, shown while no alarm card is.
  private delivery: { key: string; card: ReminderCard } | null = null;
  private items: ReminderItem[] = [];
  // Ringing items this stage stopped locally, until a list confirms or overrules it.
  private silenced = new Set<string>();
  // Delivering reminders closed here by a tap, until a list shows them not delivering or a
  // list arrives after a reconnect.
  private dismissed = new Set<string>();
  // Pressed actions not sent yet, held while disconnected until the next list; the latest per id.
  private queue = new Map<string, AlarmAction>();
  // A list arrived since the last disconnect, so actions can be sent.
  private connected = false;
  // Local time of the latest list.
  private listAt = 0;
  // Whether a ring that starts now is new: false while handling the first list after a
  // connect, which may only show an item that was already ringing.
  private freshRing = true;

  constructor(
    host: HTMLElement,
    private readonly opts: ReminderBoardOptions,
  ) {
    this.now = opts.now ?? Date.now;
    this.timers = new TimerPanel({
      send: opts.send,
      serverNow: () => this.serverNow(),
      now: this.now,
    });
    this.element.append(this.timers.element, this.alarmArea);
    host.append(this.element);
  }

  // An alarm card or a reminder card is on screen.
  get alarmShown(): boolean {
    return this.alarm !== null || this.delivery !== null;
  }

  update(message: RemindersMessage): void {
    const serverNow = Date.parse(message.now);
    if (Number.isFinite(serverNow)) this.offset = serverNow - this.now();
    // A tap sent before a disconnect may never have arrived, so the backend decides again.
    if (!this.connected) this.dismissed.clear();
    this.freshRing = this.connected;
    this.connected = true;
    this.listAt = this.now();
    this.items = message.items;
    const byId = new Map(message.items.map((item) => [item.id, item]));
    // A local stop ends once the list no longer rings the item, or once its action was
    // delivered: the backend decides from then on.
    for (const id of this.silenced) {
      const item = byId.get(id);
      if (item?.status !== "ringing" || !this.queue.has(id)) this.silenced.delete(id);
    }
    // A queued action only applies to an item that still rings; anything else is stale.
    for (const id of this.queue.keys()) {
      if (byId.get(id)?.status !== "ringing") this.queue.delete(id);
    }
    for (const id of this.dismissed) {
      if (byId.get(id)?.delivering !== true) this.dismissed.delete(id);
    }
    this.timers.update(message.items.filter(isRunningTimer));
    this.renderAlarm();
    this.freshRing = true;
    this.flush();
    this.tick();
  }

  // The connection dropped; actions wait for the next list.
  disconnected(): void {
    this.connected = false;
    this.timers.disconnected();
  }

  // Refresh the countdowns, the ringing time, and the ring video; called each second.
  tick(): void {
    const now = this.serverNow();
    this.timers.tick();
    if (this.alarm === null) return;
    if (this.now() - this.listAt >= RING_TIMEOUT_MS) {
      for (const item of this.ringingItems()) this.silenced.add(item.id);
      this.renderAlarm();
      if (this.alarm === null) return;
    }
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

  // Ringing items not stopped locally, oldest first.
  private ringingItems(): ReminderItem[] {
    return this.items
      .filter((item) => item.status === "ringing" && !this.silenced.has(item.id))
      .sort((a, b) => Date.parse(a.due) - Date.parse(b.due));
  }

  private renderAlarm(): void {
    const wasShown = this.alarmShown;
    this.renderRinging();
    this.renderDelivery();
    if (this.alarmShown !== wasShown) this.opts.onAlarmChange?.(this.alarmShown);
  }

  private renderRinging(): void {
    const ringing = this.ringingItems();
    const wasRinging = this.alarm !== null;
    const first = ringing[0];
    if (first === undefined) {
      if (this.alarm !== null) this.alarmArea.replaceChildren();
      this.alarm = null;
      if (wasRinging) this.opts.ring.stop();
      return;
    }
    const key = JSON.stringify([first, ringing.length]);
    if (this.alarm?.key === key) return;
    this.alarm = this.buildAlarm(first, ringing.length - 1, key, !wasRinging);
    this.delivery?.card.close();
    this.delivery = null;
    this.alarmArea.replaceChildren(this.alarm.card);
    if (!wasRinging) {
      this.timers.close();
      this.opts.ring.start(this.freshRing);
    }
  }

  // The reminder card for the delivering items, unless an alarm card is shown.
  private renderDelivery(): void {
    const items =
      this.alarm !== null
        ? []
        : this.items
            .filter(
              (item) =>
                item.delivering && item.status !== "ringing" && !this.dismissed.has(item.id),
            )
            .sort((a, b) => Date.parse(a.due) - Date.parse(b.due));
    if (items.length === 0) {
      if (this.delivery !== null) {
        this.delivery.card.close();
        this.alarmArea.replaceChildren();
        this.delivery = null;
      }
      return;
    }
    const key = JSON.stringify(items);
    if (this.delivery?.key === key) return;
    this.delivery?.card.close();
    const card = new ReminderCard(items, {
      listMedia: this.opts.listMedia ?? (() => fetchMediaList(REMINDER_MEDIA_URL)),
      seen: (ids) => this.sendAll(ids, "seen"),
      snooze: (ids) => this.sendAll(ids, "snooze"),
    });
    this.delivery = { key, card };
    this.alarmArea.replaceChildren(card.element);
  }

  // Send the action for every id and close the card here at once.
  private sendAll(ids: string[], action: "seen" | "snooze"): void {
    for (const id of ids) {
      this.dismissed.add(id);
      this.opts.send({ type: "reminder_action", id, action });
    }
    this.renderAlarm();
  }

  private buildAlarm(item: ReminderItem, more: number, key: string, enter: boolean): Alarm {
    const media = el("div", { class: "alarm-media" });
    const detail = el("p", { class: "alarm-detail", text: reminderDetail(item) });
    const card = el(
      "section",
      {
        class: enter ? "alarm-card enter" : "alarm-card",
        // The app layout treats a tap anywhere as an interrupt or a long press, so taps on
        // the card stop here.
        onpointerdown: stopEvent,
        onpointerup: stopEvent,
        onclick: stopEvent,
      },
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

  // The card stops the taps, so the button only acts.
  private actionButton(
    text: string,
    className: string,
    id: string,
    action: AlarmAction,
  ): HTMLButtonElement {
    return el("button", {
      type: "button",
      class: className,
      text,
      onclick: () => this.act(id, action),
    });
  }

  // Stop the item here at once, whatever the connection, and send the action when possible.
  private act(id: string, action: AlarmAction): void {
    this.silenced.add(id);
    this.queue.set(id, action);
    this.flush();
    this.renderAlarm();
  }

  private flush(): void {
    if (!this.connected) return;
    for (const [id, action] of this.queue) {
      this.opts.send({ type: "reminder_action", id, action });
    }
    this.queue.clear();
  }
}

function stopEvent(event: Event): void {
  event.stopPropagation();
}

function isRunningTimer(item: ReminderItem): boolean {
  return item.kind === "timer" && (item.status === "pending" || item.status === "snoozed");
}

function timerDetail(item: ReminderItem, now: number): string {
  const ringing = Math.floor((now - Date.parse(item.due)) / 1000);
  return `Rang at ${localClock(item.due)}. Ringing for ${clockText(ringing)}.`;
}
