import { el } from "../dom";
import type { ReminderItem, RepeatInfo } from "../protocol";
import { localClock } from "./timers";

const VIDEO_FILE = /\.(mp4|webm)$/i;

export interface ReminderCardOptions {
  // The urls of the files in the reminder media folder.
  listMedia(): Promise<string[]>;
  // The owner confirmed these reminders.
  seen(ids: string[]): void;
  snooze(ids: string[]): void;
}

// The calm card for reminders being delivered: a random picture or muted video when there is
// one reminder, the due time, the texts, and the buttons. A tap anywhere on it confirms.
export class ReminderCard {
  readonly element: HTMLElement;
  private readonly media = el("div", { class: "alarm-media" });
  private video: HTMLVideoElement | null = null;
  private closed = false;

  // The items are in the order to show them.
  constructor(
    items: ReminderItem[],
    private readonly opts: ReminderCardOptions,
  ) {
    const ids = items.map((item) => item.id);
    const first = items[0];
    const several = items.length > 1;
    // The app layout treats a tap anywhere as an interrupt or a long press, so taps on the
    // card stop here.
    this.element = el(
      "section",
      {
        class: "alarm-card reminder-card enter",
        onpointerdown: stopEvent,
        onpointerup: stopEvent,
        onclick: (event) => {
          event.stopPropagation();
          opts.seen(ids);
        },
      },
      this.media,
      el(
        "div",
        { class: "alarm-head" },
        el("span", {
          class: "alarm-label",
          text: several ? `${items.length} reminders` : "Reminder",
        }),
        first === undefined
          ? null
          : el("span", { class: "alarm-more", text: localClock(first.due) }),
      ),
      several
        ? el(
            "div",
            { class: "reminder-list" },
            items.map((item) =>
              el(
                "div",
                { class: "reminder-entry" },
                el("h2", { text: item.text }),
                el("p", { class: "alarm-detail", text: reminderDetail(item) }),
              ),
            ),
          )
        : [
            el("h2", { text: first?.text ?? "" }),
            el("p", {
              class: "alarm-detail",
              text: first === undefined ? "" : reminderDetail(first),
            }),
          ],
      this.button("Got it", "alarm-done", () => opts.seen(ids)),
      this.button(snoozeText(items.length), "alarm-snooze", () => opts.snooze(ids)),
    );
    if (!several) void this.loadMedia();
  }

  // Stop the media; called when the card goes.
  close(): void {
    this.closed = true;
    this.video?.pause();
    this.media.replaceChildren();
  }

  // The card already handles taps, so a button stops its own click and only acts.
  private button(text: string, className: string, action: () => void): HTMLButtonElement {
    return el("button", {
      type: "button",
      class: className,
      text,
      onclick: (event) => {
        event.stopPropagation();
        action();
      },
    });
  }

  // Show a random file once it has loaded, so a missing or broken one leaves no empty area.
  private async loadMedia(): Promise<void> {
    const files = await this.opts.listMedia();
    const file = files[Math.floor(Math.random() * files.length)];
    if (file === undefined || this.closed) return;
    if (VIDEO_FILE.test(file)) this.showVideo(file);
    else this.showPicture(file);
  }

  private showPicture(file: string): void {
    const picture = el("img", { alt: "" });
    picture.addEventListener("load", () => this.reveal(picture), { once: true });
    picture.src = file;
  }

  private showVideo(file: string): void {
    const video = el("video", { muted: true, loop: true, playsinline: true, autoplay: true });
    // The muted attribute does not set the property that autoplay policies read.
    video.muted = true;
    video.addEventListener("playing", () => this.reveal(video), { once: true });
    video.src = file;
    this.video = video;
    video.play()?.catch(() => {});
  }

  private reveal(node: HTMLElement): void {
    if (this.closed) return;
    this.media.replaceChildren(node);
    this.element.classList.add("has-video");
  }
}

function snoozeText(count: number): string {
  if (count === 1) return "Snooze 10 min";
  return count === 2 ? "Snooze both 10 min" : "Snooze all 10 min";
}

function stopEvent(event: Event): void {
  event.stopPropagation();
}

export function reminderDetail(item: ReminderItem): string {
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
