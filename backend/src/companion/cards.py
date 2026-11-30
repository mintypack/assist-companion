from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from companion.registry import ToolSpec

MAX_COLUMNS = 8
MAX_ROWS = 30
MAX_ITEMS = 30
CARD_TYPES = ("table", "list")

NonBlank = Annotated[StrictStr, Field(min_length=1)]
Cell = StrictStr | StrictInt | StrictFloat


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TableData(_Strict):
    columns: list[NonBlank] = Field(min_length=1, max_length=MAX_COLUMNS)
    rows: list[list[Cell]] = Field(min_length=1, max_length=MAX_ROWS)
    highlight: list[StrictInt] = Field(default_factory=list)

    @field_validator("columns")
    @classmethod
    def _columns_not_blank(cls, value: list[str]) -> list[str]:
        if any(not column.strip() for column in value):
            raise ValueError("column names must not be blank")
        return value

    @model_validator(mode="after")
    def _check_shape(self) -> "TableData":
        width = len(self.columns)
        for index, row in enumerate(self.rows):
            if len(row) != width:
                raise ValueError(f"row {index} has {len(row)} cells, expected {width}")
        for index in self.highlight:
            if not 0 <= index < len(self.rows):
                raise ValueError(
                    f"highlight index {index} is out of range for {len(self.rows)} rows"
                )
        return self


class ListItem(_Strict):
    text: NonBlank
    detail: StrictStr | None = None
    done: StrictBool | None = None

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("item text must not be blank")
        return value


class ListData(_Strict):
    items: list[ListItem] = Field(min_length=1, max_length=MAX_ITEMS)


@dataclass(frozen=True)
class Card:
    id: str
    type: str
    title: str
    subtitle: str | None
    data: dict[str, Any]
    text: str


class CardError(ValueError):
    pass


def card_message(card: Card) -> dict[str, Any]:
    return {
        "type": "card",
        "id": card.id,
        "card_type": card.type,
        "title": card.title,
        "subtitle": card.subtitle,
        "data": card.data,
        "text": card.text,
    }


def _describe(error: ValidationError) -> str:
    first = error.errors()[0]
    location = ".".join(str(part) for part in first["loc"])
    message = str(first["msg"]).removeprefix("Value error, ")
    return f"{location}: {message}" if location else message


def _table_text(data: TableData) -> list[str]:
    highlighted = set(data.highlight)
    lines = []
    for index, row in enumerate(data.rows):
        pairs = zip(data.columns, row, strict=True)
        cells = "; ".join(f"{column}: {value}" for column, value in pairs)
        lines.append(f"* {cells}" if index in highlighted else cells)
    return lines


def _list_text(data: ListData) -> list[str]:
    lines = []
    for item in data.items:
        mark = "" if item.done is None else ("[x] " if item.done else "[ ] ")
        detail = f" ({item.detail})" if item.detail else ""
        lines.append(f"- {mark}{item.text}{detail}")
    return lines


class CardBoard:
    """Holds the cards of the current turn until speech reveals them."""

    def __init__(self) -> None:
        self._count = 0
        self._cards: list[Card] = []
        self._added: list[Card] = []
        self._revealed = 0

    def add(self, card_type: str, title: str, subtitle: str | None, data: object) -> Card:
        if card_type not in CARD_TYPES:
            raise CardError(f"unknown card type '{card_type}', use 'table' or 'list'")
        if not title.strip():
            raise CardError("title must not be blank")
        if not isinstance(data, dict):
            raise CardError("data must be an object")
        try:
            if card_type == "table":
                table = TableData.model_validate(data)
                lines = _table_text(table)
                clean = table.model_dump(exclude_defaults=False)
            else:
                items = ListData.model_validate(data)
                lines = _list_text(items)
                clean = items.model_dump(exclude_none=True)
        except ValidationError as error:
            raise CardError(f"invalid {card_type} data, {_describe(error)}") from error
        heading = [title] if subtitle is None else [title, subtitle]
        self._count += 1
        card = Card(
            id=f"c{self._count}",
            type=card_type,
            title=title,
            subtitle=subtitle,
            data=clean,
            text="\n".join([*heading, *lines]),
        )
        self._cards.append(card)
        self._added.append(card)
        return card

    def take_added(self) -> list[Card]:
        added = self._added
        self._added = []
        return added

    def reveal(self, count: int) -> list[str]:
        end = min(self._revealed + max(count, 0), len(self._cards))
        ids = [card.id for card in self._cards[self._revealed : end]]
        self._revealed = end
        return ids

    def reveal_all(self) -> list[str]:
        return self.reveal(len(self._cards))

    def reset(self) -> None:
        self._cards = []
        self._added = []
        self._revealed = 0


def show_card_tool(board: CardBoard) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> str:
        card_type = arguments.get("type")
        title = arguments.get("title")
        subtitle = arguments.get("subtitle")
        if not isinstance(card_type, str):
            return "Error: missing argument 'type'"
        if not isinstance(title, str):
            return "Error: missing argument 'title'"
        if subtitle is not None and not isinstance(subtitle, str):
            return "Error: subtitle must be a string"
        try:
            card = board.add(card_type, title, subtitle, arguments.get("data"))
        except CardError as error:
            return f"Error: {error}"
        return (
            f"Card {card.id} is ready. Write [card] in your reply where it should appear, "
            "and describe it in speech instead of reading it out."
        )

    return ToolSpec(
        name="show_card",
        description=(
            "Show a table or list on the screen next to the character. "
            "Use it when the answer is easier to see than to hear."
        ),
        parameters={
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": list(CARD_TYPES)},
                "title": {"type": "string", "description": "Short heading of the card."},
                "subtitle": {"type": "string", "description": "Optional line under the title."},
                "data": {
                    "type": "object",
                    "description": (
                        "For a table: {columns: [1 to 8 names], rows: [1 to 30 rows, each a list "
                        "of strings or numbers, one per column], highlight: [optional row "
                        "indexes, starting at 0]}. "
                        "For a list: {items: [1 to 30 entries of {text, detail (optional), "
                        "done (optional true or false, shows a checkbox)}]}."
                    ),
                },
            },
            "required": ["type", "title", "data"],
        },
        handler=handler,
        source="builtin",
    )
