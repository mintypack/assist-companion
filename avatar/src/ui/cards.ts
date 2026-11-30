import { el } from "../dom";
import type { CardMessage, ListCard, TableCard } from "../protocol";

// Matches the card-out animation in styles.css.
const LEAVE_MS = 350;

// Holds the turn's cards until a segment reveals them, and shows one card at a time.
export class CardHost {
  private held = new Map<string, CardMessage>();
  private shown: HTMLElement | null = null;
  private timeout: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly host: HTMLElement,
    private readonly onVisibleChange: (visible: boolean) => void,
  ) {}

  get visible(): boolean {
    return this.shown !== null;
  }

  add(card: CardMessage): void {
    this.held.set(card.id, card);
  }

  // Show the newest card among the revealed ids; it replaces the card on screen.
  reveal(ids: string[]): void {
    let newest: CardMessage | undefined;
    for (const id of ids) {
      const card = this.held.get(id);
      if (card === undefined) continue;
      this.held.delete(id);
      newest = card;
    }
    if (newest === undefined) return;
    this.cancelTimeout();
    const wasVisible = this.visible;
    if (this.shown !== null) this.leave(this.shown);
    const node = renderCard(newest);
    node.addEventListener("click", () => this.dismiss());
    this.host.append(node);
    this.shown = node;
    if (!wasVisible) this.onVisibleChange(true);
  }

  dismiss(): void {
    this.cancelTimeout();
    if (this.shown === null) return;
    this.leave(this.shown);
    this.shown = null;
    this.onVisibleChange(false);
  }

  clear(): void {
    this.held.clear();
    this.dismiss();
  }

  // Hide the shown card after the given seconds, unless something else hides it first.
  scheduleTimeout(seconds: number): void {
    this.cancelTimeout();
    if (this.shown === null) return;
    this.timeout = setTimeout(() => {
      this.timeout = null;
      this.dismiss();
    }, seconds * 1000);
  }

  private cancelTimeout(): void {
    if (this.timeout !== null) clearTimeout(this.timeout);
    this.timeout = null;
  }

  // Play the exit animation, then remove the element.
  private leave(node: HTMLElement): void {
    node.classList.add("leaving");
    setTimeout(() => node.remove(), LEAVE_MS);
  }
}

export function renderCard(card: CardMessage): HTMLElement {
  return el(
    "section",
    { class: "card" },
    el("h2", { text: card.title }),
    card.subtitle ? el("p", { class: "subtitle", text: card.subtitle }) : null,
    renderBody(card),
  );
}

function renderBody(card: CardMessage): HTMLElement {
  // Unknown types come from a newer backend; their plain text still reads well.
  switch ((card as { card_type: string }).card_type) {
    case "table":
      return renderTable(card as TableCard);
    case "list":
      return renderList(card as ListCard);
    default:
      return el("pre", { text: card.text });
  }
}

function renderTable(card: TableCard): HTMLElement {
  const highlight = new Set(card.data.highlight ?? []);
  return el(
    "table",
    {},
    el("thead", {}, el("tr", {}, ...card.data.columns.map((c) => el("th", { text: c })))),
    el(
      "tbody",
      {},
      ...card.data.rows.map((row, i) =>
        el(
          "tr",
          { class: highlight.has(i) ? "highlight" : null },
          ...row.map((cell) => el("td", { text: cell })),
        ),
      ),
    ),
  );
}

function renderList(card: ListCard): HTMLElement {
  return el(
    "ul",
    {},
    ...card.data.items.map((item) =>
      el(
        "li",
        { class: item.done ? "done" : null },
        el("span", { class: "item", text: item.text }),
        item.detail ? el("span", { class: "detail", text: item.detail }) : null,
      ),
    ),
  );
}
