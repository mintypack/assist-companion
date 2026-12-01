// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest";
import type { ReminderAction, ReminderItem, RemindersMessage } from "../src/protocol";
import type { RingControl } from "../src/ring";
import { ReminderBoard } from "../src/ui/reminders";

// Local wall clock in the tests; the server clock is set per message.
const LOCAL = Date.parse("2026-12-01T14:00:00Z");

class FakeRing implements RingControl {
  calls: string[] = [];
  video: HTMLVideoElement | null = null;
  start(): void {
    this.calls.push("start");
  }
  stop(): void {
    this.calls.push("stop");
  }
  pause(paused: boolean): void {
    this.calls.push(paused ? "pause" : "resume");
  }
  videoElement(): HTMLVideoElement | null {
    return this.video;
  }
}

let clock: number;
let ring: FakeRing;
let sent: ReminderAction[];
let host: HTMLElement;
let board: ReminderBoard;

function iso(ms: number): string {
  return new Date(ms).toISOString();
}

function item(id: string, fields: Partial<ReminderItem>): ReminderItem {
  return {
    id,
    kind: "timer",
    text: id,
    due: iso(LOCAL),
    repeat: null,
    important: true,
    status: "pending",
    ...fields,
  };
}

function message(items: ReminderItem[], serverNow = clock): RemindersMessage {
  return { type: "reminders", now: iso(serverNow), items };
}

function chips(): { label: string; time: string }[] {
  return [...host.querySelectorAll(".timer-chip")].map((chip) => ({
    label: chip.querySelector(".timer-label")?.textContent ?? "",
    time: chip.querySelector(".timer-time")?.textContent ?? "",
  }));
}

function alarm(): HTMLElement | null {
  return host.querySelector(".alarm-card");
}

beforeEach(() => {
  clock = LOCAL;
  ring = new FakeRing();
  sent = [];
  host = document.createElement("div");
  board = new ReminderBoard(host, {
    send: (m) => sent.push(m),
    ring,
    now: () => clock,
  });
});

describe("ReminderBoard timer chips", () => {
  it("shows a countdown chip per running timer", () => {
    board.update(
      message([
        item("stove", { text: "Stove", due: iso(LOCAL + 272_000) }),
        item("tea", { text: "Tea", due: iso(LOCAL + 725_000) }),
        item("long", { text: "Bread", due: iso(LOCAL + 3_723_000) }),
        item("r1", { kind: "reminder", text: "Call mum", due: iso(LOCAL + 60_000) }),
      ]),
    );
    expect(chips()).toEqual([
      { label: "Stove", time: "4:32" },
      { label: "Tea", time: "12:05" },
      { label: "Bread", time: "1:02:03" },
    ]);
    expect(alarm()).toBeNull();
  });

  it("countdown uses server time offset", () => {
    // The server clock runs a minute ahead of the local one.
    const serverNow = LOCAL + 60_000;
    board.update(message([item("tea", { text: "Tea", due: iso(serverNow + 90_000) })], serverNow));
    expect(chips()[0]?.time).toBe("1:30");
    clock += 30_000;
    board.tick();
    expect(chips()[0]?.time).toBe("1:00");
    clock += 120_000;
    board.tick();
    expect(chips()[0]?.time).toBe("0:00");
  });

  it("fills the bar with the share elapsed since the timer was first seen", () => {
    board.update(message([item("tea", { due: iso(LOCAL + 100_000) })]));
    const fill = () => (host.querySelector(".timer-fill") as HTMLElement).style.width;
    expect(fill()).toBe("0%");
    clock += 25_000;
    board.tick();
    expect(fill()).toBe("25%");
    // A later list keeps the first sighting.
    board.update(message([item("tea", { due: iso(LOCAL + 100_000) })]));
    expect(fill()).toBe("25%");
  });

  it("snoozed timer shows chip again", () => {
    board.update(message([item("tea", { text: "Tea", status: "ringing" })]));
    expect(chips()).toEqual([]);
    expect(alarm()).not.toBeNull();
    board.update(
      message([item("tea", { text: "Tea", status: "snoozed", due: iso(LOCAL + 600_000) })]),
    );
    expect(chips()).toEqual([{ label: "Tea", time: "10:00" }]);
    expect(alarm()).toBeNull();
    expect((host.querySelector(".timer-fill") as HTMLElement).style.width).toBe("0%");
  });
});

describe("ReminderBoard alarm card", () => {
  it("shows alarm card for ringing item and starts ring", () => {
    const due = "2026-12-01T15:05:00+01:00";
    clock = Date.parse(due) + 42_000;
    board.update(message([item("stove", { text: "Stove", status: "ringing", due })]));
    const card = alarm();
    expect(card?.querySelector(".alarm-label")?.textContent).toBe("Timer done");
    expect(card?.querySelector("h2")?.textContent).toBe("Stove");
    expect(card?.querySelector(".alarm-detail")?.textContent).toBe(
      "Rang at 15:05. Ringing for 0:42.",
    );
    expect(ring.calls).toEqual(["start"]);
    expect(board.alarmShown).toBe(true);
    clock += 10_000;
    board.tick();
    expect(card?.querySelector(".alarm-detail")?.textContent).toBe(
      "Rang at 15:05. Ringing for 0:52.",
    );
    // A later list with the item still ringing keeps the ring going.
    board.update(message([item("stove", { text: "Stove", status: "ringing", due })]));
    expect(ring.calls).toEqual(["start"]);
  });

  it("shows a reminder's repeat summary or due time", () => {
    board.update(
      message([
        item("r1", {
          kind: "reminder",
          text: "Take your medicine",
          status: "ringing",
          due: "2026-12-01T21:00:00+01:00",
          repeat: { times: ["21:00"], days: [] },
        }),
      ]),
    );
    expect(alarm()?.querySelector(".alarm-label")?.textContent).toBe("Reminder");
    expect(alarm()?.querySelector(".alarm-detail")?.textContent).toBe("Every day at 21:00");
    board.update(
      message([
        item("r1", {
          kind: "reminder",
          text: "Gym",
          status: "ringing",
          due: "2026-12-01T08:00:00+01:00",
          repeat: { times: ["08:00", "18:30"], days: ["mon", "wed"] },
        }),
      ]),
    );
    expect(alarm()?.querySelector(".alarm-detail")?.textContent).toBe(
      "Every Mon, Wed at 08:00, 18:30",
    );
    board.update(
      message([
        item("r2", {
          kind: "reminder",
          text: "Bins",
          status: "ringing",
          due: "2026-12-01T07:30:00+01:00",
        }),
      ]),
    );
    expect(alarm()?.querySelector(".alarm-detail")?.textContent).toBe("Due 07:30");
  });

  it("done and snooze send reminder_action and do not bubble", () => {
    const parent = document.createElement("div");
    parent.append(host);
    const bubbled: string[] = [];
    for (const type of ["pointerdown", "pointerup", "click"]) {
      parent.addEventListener(type, () => bubbled.push(type));
    }
    const press = (selector: string) => {
      const button = alarm()?.querySelector(selector) as HTMLButtonElement;
      button.dispatchEvent(new Event("pointerdown", { bubbles: true }));
      button.dispatchEvent(new Event("pointerup", { bubbles: true }));
      button.click();
    };
    board.update(message([item("tea", { status: "ringing" })]));
    press("button.alarm-done");
    board.update(message([item("tea", { status: "ringing" })]));
    press("button.alarm-snooze");
    expect(sent).toEqual([
      { type: "reminder_action", id: "tea", action: "done" },
      { type: "reminder_action", id: "tea", action: "snooze" },
    ]);
    expect(bubbled).toEqual([]);
  });

  it("taps on the card body do not bubble", () => {
    const parent = document.createElement("div");
    parent.append(host);
    const bubbled: string[] = [];
    for (const type of ["pointerdown", "pointerup", "click"]) {
      parent.addEventListener(type, () => bubbled.push(type));
    }
    board.update(message([item("tea", { status: "ringing" })]));
    const title = alarm()?.querySelector("h2") as HTMLElement;
    title.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    title.dispatchEvent(new Event("pointerup", { bubbles: true }));
    title.click();
    expect(bubbled).toEqual([]);
    expect(sent).toEqual([]);
  });

  it("done silences the item at once and the next list decides", () => {
    board.update(message([item("tea", { status: "ringing" })]));
    (host.querySelector(".alarm-card .alarm-done") as HTMLButtonElement).click();
    expect(alarm()).toBeNull();
    expect(ring.calls).toEqual(["start", "stop"]);
    expect(sent).toEqual([{ type: "reminder_action", id: "tea", action: "done" }]);
    // The action was delivered, so a list that still rings it wins.
    board.update(message([item("tea", { status: "ringing" })]));
    expect(alarm()).not.toBeNull();
  });

  it("keeps the action while disconnected and sends it after the next list", () => {
    board.update(
      message([item("tea", { status: "ringing" }), item("stove", { status: "ringing" })]),
    );
    board.disconnected();
    (host.querySelector(".alarm-card .alarm-snooze") as HTMLButtonElement).click();
    expect(alarm()?.querySelector("h2")?.textContent).toBe("stove");
    (host.querySelector(".alarm-card .alarm-done") as HTMLButtonElement).click();
    expect(alarm()).toBeNull();
    expect(ring.calls).toEqual(["start", "stop"]);
    expect(sent).toEqual([]);
    // The list on reconnect was made before the actions, so the items stay silenced.
    board.update(
      message([item("tea", { status: "ringing" }), item("stove", { status: "ringing" })]),
    );
    expect(alarm()).toBeNull();
    expect(sent).toEqual([
      { type: "reminder_action", id: "tea", action: "snooze" },
      { type: "reminder_action", id: "stove", action: "done" },
    ]);
    board.update(message([item("tea", { status: "snoozed", due: iso(LOCAL + 600_000) })]));
    expect(alarm()).toBeNull();
    expect(chips()).toHaveLength(1);
  });

  it("drops a queued action for an id the next list no longer has", () => {
    board.update(message([item("tea", { status: "ringing" })]));
    board.disconnected();
    (host.querySelector(".alarm-card .alarm-done") as HTMLButtonElement).click();
    board.update(message([]));
    expect(sent).toEqual([]);
  });

  it("drops a queued action for an item the next list shows not ringing", () => {
    board.update(message([item("r1", { kind: "reminder", status: "ringing" })]));
    board.disconnected();
    (host.querySelector(".alarm-card .alarm-done") as HTMLButtonElement).click();
    // The backend's ring timeout passed during the outage.
    board.update(message([item("r1", { kind: "reminder", status: "pending" })]));
    expect(sent).toEqual([]);
    expect(alarm()).toBeNull();
    board.update(message([item("r1", { kind: "reminder", status: "ringing" })]));
    expect(sent).toEqual([]);
    expect(alarm()).not.toBeNull();
  });

  it("stops ringing locally after 10 minutes without a list", () => {
    board.update(message([item("tea", { status: "ringing" })]));
    board.disconnected();
    clock += 10 * 60_000 - 1000;
    board.tick();
    expect(alarm()).not.toBeNull();
    clock += 1000;
    board.tick();
    expect(alarm()).toBeNull();
    expect(ring.calls).toEqual(["start", "stop"]);
    expect(sent).toEqual([]);
    // A list that still rings it after reconnecting rings again.
    board.update(message([item("tea", { status: "ringing" })]));
    expect(alarm()).not.toBeNull();
  });

  it("ring stops when no item rings", () => {
    const changes: boolean[] = [];
    board = new ReminderBoard(host, {
      send: () => {},
      ring,
      now: () => clock,
      onAlarmChange: (shown) => changes.push(shown),
    });
    board.update(message([item("tea", { status: "ringing" })]));
    board.update(message([]));
    expect(ring.calls).toEqual(["start", "stop"]);
    expect(alarm()).toBeNull();
    expect(board.alarmShown).toBe(false);
    expect(changes).toEqual([true, false]);
  });

  it("shows +1 more when two ring", () => {
    board.update(
      message([
        item("late", { text: "Late", status: "ringing", due: iso(LOCAL - 10_000) }),
        item("early", { text: "Early", status: "ringing", due: iso(LOCAL - 60_000) }),
      ]),
    );
    expect(alarm()?.querySelector("h2")?.textContent).toBe("Early");
    expect(alarm()?.querySelector(".alarm-more")?.textContent).toBe("+1 more ringing");
    board.update(message([item("late", { text: "Late", status: "ringing" })]));
    expect(alarm()?.querySelector(".alarm-more")).toBeNull();
  });

  it("places the ring video at the top of the card", () => {
    board.update(message([item("tea", { status: "ringing" })]));
    expect(alarm()?.querySelector("video")).toBeNull();
    ring.video = document.createElement("video");
    board.tick();
    expect(alarm()?.querySelector(".alarm-media video")).toBe(ring.video);
    expect(alarm()?.classList.contains("has-video")).toBe(true);
  });
});
