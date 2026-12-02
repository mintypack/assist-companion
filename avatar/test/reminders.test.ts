// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReminderAction, ReminderItem, RemindersMessage } from "../src/protocol";
import type { RingControl } from "../src/ring";
import { ReminderBoard } from "../src/ui/reminders";

// Local wall clock in the tests; the server clock is set per message.
const LOCAL = Date.parse("2026-12-01T14:00:00Z");

class FakeRing implements RingControl {
  calls: string[] = [];
  chimes: boolean[] = [];
  video: HTMLVideoElement | null = null;
  start(chime = false): void {
    this.calls.push("start");
    this.chimes.push(chime);
  }
  setQuiet(quiet: boolean): void {
    this.calls.push(quiet ? "quiet" : "loud");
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
let mediaFiles: string[];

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
    created: iso(LOCAL),
    delivering: false,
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
  return host.querySelector(".alarm-card:not(.reminder-card)");
}

beforeEach(() => {
  clock = LOCAL;
  ring = new FakeRing();
  sent = [];
  mediaFiles = [];
  host = document.createElement("div");
  board = new ReminderBoard(host, {
    send: (m) => sent.push(m),
    ring,
    now: () => clock,
    listMedia: () => Promise.resolve(mediaFiles),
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

  it("fills the bar with the share elapsed since the timer was created", () => {
    const tea = item("tea", { created: iso(LOCAL - 25_000), due: iso(LOCAL + 75_000) });
    board.update(message([tea]));
    const fill = () => (host.querySelector(".timer-fill") as HTMLElement).style.width;
    expect(fill()).toBe("25%");
    clock += 25_000;
    board.tick();
    expect(fill()).toBe("50%");
  });

  it("snoozed timer shows chip again", () => {
    board.update(message([item("tea", { text: "Tea", status: "ringing" })]));
    expect(chips()).toEqual([]);
    expect(alarm()).not.toBeNull();
    board.update(
      message([item("tea", { text: "Tea", status: "snoozed", due: iso(LOCAL + 600_000) })]),
    );
    expect(chips()).toEqual([{ label: "", time: "10:00" }]);
    expect(alarm()).toBeNull();
  });
});

describe("ReminderBoard timer widget", () => {
  const minutes = (n: number) => n * 60_000;
  const sheet = () => host.querySelector(".timer-sheet");
  const press = (element: Element | null | undefined) => (element as HTMLElement).click();
  const buttonNamed = (text: string) =>
    [...(sheet()?.querySelectorAll("button") ?? [])].find((b) => b.textContent === text);

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows one timer as a countdown only, several with labels, soonest first", () => {
    board.update(message([item("tea", { text: "Tea", due: iso(LOCAL + minutes(12)) })]));
    expect(chips()).toEqual([{ label: "", time: "12:00" }]);
    board.update(
      message([
        item("tea", { text: "Tea", due: iso(LOCAL + minutes(12)) }),
        item("stove", { text: "Stove", due: iso(LOCAL + minutes(4)) }),
      ]),
    );
    expect(chips()).toEqual([
      { label: "Stove", time: "4:00" },
      { label: "Tea", time: "12:00" },
    ]);
  });

  it("marks a timer under a minute as soon", () => {
    board.update(message([item("tea", { due: iso(LOCAL + 61_000) })]));
    const chip = () => host.querySelector(".timer-chip");
    expect(chip()?.classList.contains("soon")).toBe(false);
    clock += 2_000;
    board.tick();
    expect(chip()?.classList.contains("soon")).toBe(true);
  });

  it("scrolls a label that does not fit its chip", () => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(200);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(118);
    document.body.append(host);
    board.update(message([item("a", { text: "Move the laundry" }), item("b", {})]));
    const box = host.querySelector(".timer-label-box") as HTMLElement;
    expect(box.classList.contains("scrolling")).toBe(true);
    expect((box.firstElementChild as HTMLElement).style.getPropertyValue("--scroll")).toBe("-82px");
    host.remove();
  });

  it("shows three chips and +N more, which opens the list of all timers", () => {
    const timers = [1, 2, 3, 4, 5].map((n) =>
      item(`t${n}`, { text: `T${n}`, due: iso(LOCAL + minutes(n)) }),
    );
    board.update(message(timers));
    expect(chips().map((chip) => chip.label)).toEqual(["T1", "T2", "T3"]);
    const more = host.querySelector(".timer-more");
    expect(more?.textContent).toBe("+2 more");
    press(more);
    expect(sheet()?.querySelector("h2")?.textContent).toBe("5 timers");
    const rows = sheet()?.querySelectorAll(".timer-list-row") ?? [];
    expect(rows).toHaveLength(5);
    press(rows[4]);
    expect(sheet()?.querySelector("h2")?.textContent).toBe("T5");
  });

  it("tapping a chip opens its details with live countdown", () => {
    const stove = item("stove", {
      text: "Stove",
      created: iso(LOCAL - minutes(1)),
      due: "2026-12-01T14:04:00+00:00",
    });
    board.update(message([stove]));
    press(host.querySelector(".timer-chip"));
    expect(sheet()?.querySelector("h2")?.textContent).toBe("Stove");
    expect(sheet()?.querySelector(".timer-sheet-detail")?.textContent).toBe(
      "5 minute timer, ends at 14:04",
    );
    const big = () => sheet()?.querySelector(".timer-big")?.textContent;
    expect(big()).toBe("4:00");
    clock += 1_000;
    board.tick();
    expect(big()).toBe("3:59");
  });

  it("add time and cancel send reminder actions; cancel needs a second tap", () => {
    board.update(message([item("tea", { due: iso(LOCAL + minutes(5)) })]));
    press(host.querySelector(".timer-chip"));
    press(buttonNamed("+1 min"));
    press(buttonNamed("+5 min"));
    press(buttonNamed("Cancel timer"));
    expect(sent).toEqual([
      { type: "reminder_action", id: "tea", action: "add_time", minutes: 1 },
      { type: "reminder_action", id: "tea", action: "add_time", minutes: 5 },
    ]);
    press(buttonNamed("Tap again to cancel"));
    expect(sent.at(-1)).toEqual({ type: "reminder_action", id: "tea", action: "cancel" });
    expect(sheet()).toBeNull();
  });

  it("an unconfirmed cancel turns back after three seconds", () => {
    board.update(message([item("tea", { due: iso(LOCAL + minutes(5)) })]));
    press(host.querySelector(".timer-chip"));
    press(buttonNamed("Cancel timer"));
    clock += 3_000;
    board.tick();
    expect(buttonNamed("Cancel timer")).toBeDefined();
    expect(sent).toEqual([]);
  });

  it("disables add time and cancel while disconnected", () => {
    board.update(message([item("tea", { due: iso(LOCAL + minutes(5)) })]));
    press(host.querySelector(".timer-chip"));
    board.disconnected();
    expect(buttonNamed("+1 min")?.disabled).toBe(true);
    expect(buttonNamed("Cancel timer")?.disabled).toBe(true);
    board.update(message([item("tea", { due: iso(LOCAL + minutes(5)) })]));
    expect(buttonNamed("+1 min")?.disabled).toBe(false);
  });

  it("closes on Close, on the dimmed area, and after 15 s untouched", () => {
    board.update(message([item("tea", { due: iso(LOCAL + minutes(30)) })]));
    const chip = () => host.querySelector(".timer-chip");
    press(chip());
    press(buttonNamed("Close"));
    expect(sheet()).toBeNull();
    press(chip());
    press(host.querySelector(".timer-scrim"));
    expect(sheet()).toBeNull();
    press(chip());
    clock += 10_000;
    board.tick();
    sheet()
      ?.querySelector("h2")
      ?.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    clock += 10_000;
    board.tick();
    expect(sheet()).not.toBeNull();
    clock += 5_000;
    board.tick();
    expect(sheet()).toBeNull();
  });

  it("closes when its timer is gone or rings", () => {
    board.update(message([item("tea", { due: iso(LOCAL + minutes(5)) })]));
    press(host.querySelector(".timer-chip"));
    board.update(message([item("tea", { status: "ringing" })]));
    expect(sheet()).toBeNull();
    expect(alarm()).not.toBeNull();
  });

  it("taps on chips and the pop-up do not bubble to the stage", () => {
    const parent = document.createElement("div");
    parent.append(host);
    const bubbled: string[] = [];
    for (const type of ["pointerdown", "pointerup", "click"]) {
      parent.addEventListener(type, () => bubbled.push(type));
    }
    board.update(message([item("tea", { due: iso(LOCAL + minutes(5)) })]));
    for (const target of [host.querySelector(".timer-chip"), () => sheet()?.querySelector("h2")]) {
      const node = typeof target === "function" ? target() : target;
      node?.dispatchEvent(new Event("pointerdown", { bubbles: true }));
      node?.dispatchEvent(new Event("pointerup", { bubbles: true }));
      (node as HTMLElement).click();
    }
    expect(sheet()).not.toBeNull();
    expect(bubbled).toEqual([]);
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

function reminderCard(): HTMLElement | null {
  return host.querySelector(".reminder-card");
}

function press(selector: string): void {
  reminderCard()?.querySelector<HTMLButtonElement>(selector)?.click();
}

function delivering(id: string, fields: Partial<ReminderItem> = {}): ReminderItem {
  return item(id, { kind: "reminder", delivering: true, ...fields });
}

// Records the last element of a tag the code creates, to reach media that is not in the page yet.
function captureElement(tag: string): { node(): HTMLElement | null } {
  let last: HTMLElement | null = null;
  const create = document.createElement.bind(document);
  vi.spyOn(document, "createElement").mockImplementation((name: string) => {
    const node = create(name);
    if (name === tag) last = node;
    return node;
  });
  return { node: () => last };
}

describe("ReminderBoard reminder card", () => {
  beforeEach(() => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows the card for a delivering item from the list", () => {
    const changes: boolean[] = [];
    board = new ReminderBoard(host, {
      send: (m) => sent.push(m),
      ring,
      now: () => clock,
      listMedia: () => Promise.resolve([]),
      onAlarmChange: (shown) => changes.push(shown),
    });
    board.update(message([delivering("r1", { text: "Bins" })]));
    expect(reminderCard()?.querySelector("h2")?.textContent).toBe("Bins");
    expect(reminderCard()?.querySelector(".alarm-label")?.textContent).toBe("Reminder");
    expect(reminderCard()?.querySelector(".alarm-more")?.textContent).toBe("14:00");
    expect(reminderCard()?.querySelector(".alarm-detail")?.textContent).toBe("Due 14:00");
    expect(ring.calls).toEqual([]);
    expect(board.alarmShown).toBe(true);
    expect(changes).toEqual([true]);
  });

  it("ignores an item that is not delivering", () => {
    board.update(message([item("r1", { kind: "reminder" })]));
    expect(reminderCard()).toBeNull();
    expect(board.alarmShown).toBe(false);
  });

  it("hides it when the item stops delivering", () => {
    board.update(message([delivering("r1")]));
    board.update(message([item("r1", { kind: "reminder" })]));
    expect(reminderCard()).toBeNull();
    expect(board.alarmShown).toBe(false);
  });

  it("keeps the same card while the list repeats", () => {
    board.update(message([delivering("r1")]));
    const card = reminderCard();
    board.update(message([delivering("r1")]));
    expect(reminderCard()).toBe(card);
  });

  it("alarm card replaces the reminder card while ringing", () => {
    board.update(message([delivering("r1"), item("t1", { status: "ringing" })]));
    expect(reminderCard()).toBeNull();
    expect(alarm()).not.toBeNull();
    board.update(message([delivering("r1")]));
    expect(alarm()).toBeNull();
    expect(reminderCard()).not.toBeNull();
    expect(ring.calls).toEqual(["start", "stop"]);
  });

  it("got it sends seen for every shown id", () => {
    board.update(message([delivering("r1"), delivering("r2")]));
    press(".alarm-done");
    expect(sent).toEqual([
      { type: "reminder_action", id: "r1", action: "seen" },
      { type: "reminder_action", id: "r2", action: "seen" },
    ]);
  });

  it("tap on the card sends seen and stops the event", () => {
    board.update(message([delivering("r1")]));
    const outer = vi.fn();
    host.addEventListener("click", outer);
    reminderCard()?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(sent).toEqual([{ type: "reminder_action", id: "r1", action: "seen" }]);
    expect(outer).not.toHaveBeenCalled();
  });

  it("stops pointer events on the card", () => {
    board.update(message([delivering("r1")]));
    const outer = vi.fn();
    host.addEventListener("pointerdown", outer);
    host.addEventListener("pointerup", outer);
    reminderCard()?.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    reminderCard()?.dispatchEvent(new Event("pointerup", { bubbles: true }));
    expect(outer).not.toHaveBeenCalled();
  });

  it("snooze sends snooze for each id and nothing else", () => {
    board.update(message([delivering("r1"), delivering("r2")]));
    press(".alarm-snooze");
    expect(sent).toEqual([
      { type: "reminder_action", id: "r1", action: "snooze" },
      { type: "reminder_action", id: "r2", action: "snooze" },
    ]);
  });

  it("got it closes the card at once until a list shows the ids not delivering", () => {
    const changes: boolean[] = [];
    board = new ReminderBoard(host, {
      send: (m) => sent.push(m),
      ring,
      now: () => clock,
      listMedia: () => Promise.resolve([]),
      onAlarmChange: (shown) => changes.push(shown),
    });
    board.update(message([delivering("r1")]));
    press(".alarm-done");
    expect(reminderCard()).toBeNull();
    expect(board.alarmShown).toBe(false);
    expect(changes).toEqual([true, false]);
    // A list sent before the backend handled the tap still shows it delivering
    board.update(message([delivering("r1")]));
    expect(reminderCard()).toBeNull();
    board.update(message([item("r1", { kind: "reminder" })]));
    board.update(message([delivering("r1")]));
    expect(reminderCard()).not.toBeNull();
  });

  it("a tap on the card and snooze close it too", () => {
    board.update(message([delivering("r1")]));
    reminderCard()?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(reminderCard()).toBeNull();
    board.update(message([delivering("r2")]));
    press(".alarm-snooze");
    expect(reminderCard()).toBeNull();
    expect(sent.map((m) => [m.id, m.action])).toEqual([
      ["r1", "seen"],
      ["r2", "snooze"],
    ]);
  });

  it("shows a reminder that joins after the tap on its own", () => {
    board.update(message([delivering("r1")]));
    press(".alarm-done");
    board.update(message([delivering("r1"), delivering("r2", { text: "Bins" })]));
    expect(reminderCard()?.querySelector("h2")?.textContent).toBe("Bins");
    expect(reminderCard()?.querySelector(".alarm-snooze")?.textContent).toBe("Snooze 10 min");
  });

  it("shows the card again on the first list after a reconnect", () => {
    board.update(message([delivering("r1")]));
    press(".alarm-done");
    board.disconnected();
    board.update(message([delivering("r1")]));
    expect(reminderCard()).not.toBeNull();
  });

  it("two items show one card with small media and Snooze both", async () => {
    mediaFiles = ["/m/a.png"];
    const img = captureElement("img");
    board.update(
      message([
        delivering("late", { text: "Late", due: iso(LOCAL + 60_000) }),
        delivering("early", { text: "Early" }),
      ]),
    );
    await Promise.resolve();
    expect(host.querySelectorAll(".reminder-card")).toHaveLength(1);
    expect(reminderCard()?.querySelector(".alarm-label")?.textContent).toBe("2 reminders");
    expect([...host.querySelectorAll(".reminder-entry h2")].map((h) => h.textContent)).toEqual([
      "Early",
      "Late",
    ]);
    expect(reminderCard()?.querySelector(".alarm-snooze")?.textContent).toBe("Snooze both 10 min");
    img.node()?.dispatchEvent(new Event("load"));
    expect(reminderCard()?.querySelector(".alarm-media img")).toBe(img.node());
    expect(reminderCard()?.classList.contains("two-reminders")).toBe(true);
  });

  it("three items say Snooze all and show no media", async () => {
    mediaFiles = ["/m/a.png"];
    board.update(message([delivering("a"), delivering("b"), delivering("c")]));
    await Promise.resolve();
    expect(reminderCard()?.querySelector(".alarm-label")?.textContent).toBe("3 reminders");
    expect(reminderCard()?.querySelector(".alarm-snooze")?.textContent).toBe("Snooze all 10 min");
    expect(reminderCard()?.querySelector("img, video")).toBeNull();
  });

  it("picture uses img with empty alt and shows once loaded", async () => {
    mediaFiles = ["/m/a.png"];
    const img = captureElement("img");
    board.update(message([delivering("r1")]));
    await Promise.resolve();
    const picture = img.node();
    expect(picture?.getAttribute("alt")).toBe("");
    expect(picture?.getAttribute("src")).toBe("/m/a.png");
    expect(reminderCard()?.querySelector("img")).toBeNull();
    picture?.dispatchEvent(new Event("load"));
    expect(reminderCard()?.querySelector(".alarm-media img")).toBe(picture);
    expect(reminderCard()?.classList.contains("has-video")).toBe(true);
  });

  it("media keeps the file's own aspect ratio", async () => {
    mediaFiles = ["/m/tall.png"];
    const img = captureElement("img");
    board.update(message([delivering("r1")]));
    await Promise.resolve();
    const picture = img.node() as HTMLImageElement | null;
    if (picture === null) throw new Error("no picture");
    Object.defineProperty(picture, "naturalWidth", { value: 1080 });
    Object.defineProperty(picture, "naturalHeight", { value: 1920 });
    picture.dispatchEvent(new Event("load"));
    expect(picture.style.getPropertyValue("--ratio")).toBe(String(1080 / 1920));
  });

  it("video shows once playing, muted and looped", async () => {
    mediaFiles = ["/m/a.mp4"];
    const created = captureElement("video");
    board.update(message([delivering("r1")]));
    await Promise.resolve();
    const video = created.node() as HTMLVideoElement | null;
    expect(video).not.toBeNull();
    expect(video?.muted).toBe(true);
    expect(video?.loop).toBe(true);
    expect(video?.hasAttribute("playsinline")).toBe(true);
    expect(video?.autoplay).toBe(true);
    expect(reminderCard()?.querySelector("video")).toBeNull();
    video?.dispatchEvent(new Event("playing"));
    expect(reminderCard()?.querySelector(".alarm-media video")).toBe(video);
  });

  it("no media file gives a plain card", async () => {
    board.update(message([delivering("r1")]));
    await Promise.resolve();
    expect(reminderCard()?.querySelector("img, video")).toBeNull();
    expect(reminderCard()?.classList.contains("has-video")).toBe(false);
    expect(reminderCard()?.querySelector(".alarm-media")?.childElementCount).toBe(0);
  });

  it("a picture that fails to load leaves no empty area", async () => {
    mediaFiles = ["/m/a.png"];
    board.update(message([delivering("r1")]));
    await Promise.resolve();
    reminderCard()?.querySelector("img")?.dispatchEvent(new Event("error"));
    expect(reminderCard()?.querySelector(".alarm-media")?.childElementCount).toBe(0);
  });
});

describe("ReminderBoard quiet chime", () => {
  it("first list after connect starts the ring without chime", () => {
    board.update(message([item("stove", { status: "ringing" })]));
    expect(ring.chimes).toEqual([false]);
  });

  it("a later list starts it with chime", () => {
    board.update(message([item("stove", { due: iso(LOCAL + 60_000) })]));
    board.update(message([item("stove", { status: "ringing" })]));
    expect(ring.chimes).toEqual([true]);
  });

  it("the first list after a reconnect does not chime", () => {
    board.update(message([]));
    board.disconnected();
    board.update(message([item("stove", { status: "ringing" })]));
    expect(ring.chimes).toEqual([false]);
  });
});
