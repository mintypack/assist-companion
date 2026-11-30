// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CardMessage } from "../src/protocol";
import { CardHost, renderCard } from "../src/ui/cards";

function table(id: string): CardMessage {
  return {
    type: "card",
    id,
    card_type: "table",
    title: `Table ${id}`,
    subtitle: "Today",
    text: "plain",
    data: {
      columns: ["Time", "What"],
      rows: [
        ["9:00", "Gym"],
        ["10:00", 3],
      ],
      highlight: [1],
    },
  };
}

let host: HTMLElement;
let visible: boolean[];
let cards: CardHost;

beforeEach(() => {
  vi.useFakeTimers();
  host = document.createElement("div");
  visible = [];
  cards = new CardHost(host, (v) => visible.push(v));
});

afterEach(() => {
  vi.useRealTimers();
});

// The card element still in the DOM and not on its way out.
function shown(): HTMLElement | null {
  return host.querySelector(".card:not(.leaving)");
}

describe("CardHost", () => {
  it("holds a card until a segment reveals it", () => {
    cards.add(table("c1"));
    expect(host.querySelector(".card")).toBeNull();
    cards.reveal([]);
    expect(host.querySelector(".card")).toBeNull();
    cards.reveal(["c1"]);
    expect(shown()?.textContent).toContain("Table c1");
    expect(cards.visible).toBe(true);
    expect(visible).toEqual([true]);
  });

  it("replaces the shown card with a newer revealed one", () => {
    cards.add(table("c1"));
    cards.add(table("c2"));
    cards.reveal(["c1"]);
    cards.reveal(["c2"]);
    expect(shown()?.textContent).toContain("Table c2");
    vi.advanceTimersByTime(1000);
    expect(host.querySelectorAll(".card")).toHaveLength(1);
  });

  it("shows the newest of several ids revealed together", () => {
    cards.add(table("c1"));
    cards.add(table("c2"));
    cards.reveal(["c1", "c2"]);
    expect(shown()?.textContent).toContain("Table c2");
  });

  it("removes cards on clear, held ones too", () => {
    cards.add(table("c1"));
    cards.add(table("c2"));
    cards.reveal(["c1"]);
    cards.clear();
    expect(shown()).toBeNull();
    expect(cards.visible).toBe(false);
    vi.advanceTimersByTime(1000);
    expect(host.querySelector(".card")).toBeNull();
    cards.reveal(["c2"]);
    expect(host.querySelector(".card")).toBeNull();
    expect(visible).toEqual([true, false]);
  });

  it("dismisses on tap", () => {
    cards.add(table("c1"));
    cards.reveal(["c1"]);
    shown()?.click();
    expect(shown()).toBeNull();
    expect(visible).toEqual([true, false]);
  });

  it("hides after the timeout", () => {
    cards.add(table("c1"));
    cards.reveal(["c1"]);
    cards.scheduleTimeout(5);
    vi.advanceTimersByTime(4999);
    expect(shown()).not.toBeNull();
    vi.advanceTimersByTime(1);
    expect(shown()).toBeNull();
    vi.advanceTimersByTime(1000);
    expect(host.querySelector(".card")).toBeNull();
  });

  it("cancels the timeout on clear", () => {
    cards.add(table("c1"));
    cards.reveal(["c1"]);
    cards.scheduleTimeout(5);
    cards.clear();
    cards.add(table("c2"));
    cards.reveal(["c2"]);
    vi.advanceTimersByTime(10000);
    expect(shown()?.textContent).toContain("Table c2");
  });
});

describe("renderCard", () => {
  it("marks highlighted table rows", () => {
    const node = renderCard(table("c1"));
    const rows = node.querySelectorAll("tbody tr");
    expect(rows).toHaveLength(2);
    expect(rows[0]?.classList.contains("highlight")).toBe(false);
    expect(rows[1]?.classList.contains("highlight")).toBe(true);
    expect(node.querySelectorAll("th")).toHaveLength(2);
  });

  it("strikes through done list items", () => {
    const node = renderCard({
      type: "card",
      id: "c1",
      card_type: "list",
      title: "Shopping",
      subtitle: null,
      text: "plain",
      data: {
        items: [
          { text: "Milk", done: true },
          { text: "Eggs", detail: "a dozen" },
        ],
      },
    });
    const items = node.querySelectorAll("li");
    expect(items).toHaveLength(2);
    expect(items[0]?.classList.contains("done")).toBe(true);
    expect(items[1]?.classList.contains("done")).toBe(false);
    expect(items[1]?.textContent).toContain("a dozen");
  });

  it("renders the plain text of an unknown card type", () => {
    const unknown = {
      type: "card",
      id: "c1",
      card_type: "chart",
      title: "Chart",
      subtitle: null,
      text: "line one\nline two",
      data: {},
    } as unknown as CardMessage;
    const node = renderCard(unknown);
    expect(node.querySelector("pre")?.textContent).toBe("line one\nline two");
  });
});
