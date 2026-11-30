import pytest

from companion.cards import CardBoard, CardError, card_message, show_card_tool

TABLE = {"columns": ["Plan", "Price"], "rows": [["Basic", 5], ["Pro", 12]], "highlight": [1]}


def test_table_card_valid_and_text():
    card = CardBoard().add("table", "Plans", "Monthly", TABLE)
    assert card.id == "c1"
    assert card.text.splitlines()[:2] == ["Plans", "Monthly"]
    assert "Plan: Basic; Price: 5" in card.text
    assert "* Plan: Pro; Price: 12" in card.text
    assert "* Plan: Basic" not in card.text


def test_card_message_uses_card_type_field():
    card = CardBoard().add("table", "Plans", None, TABLE)
    message = card_message(card)
    assert message["type"] == "card"
    assert message["card_type"] == "table"
    assert message["subtitle"] is None
    assert message["id"] == "c1"
    assert message["data"]["columns"] == ["Plan", "Price"]


def test_table_row_length_error():
    data = {"columns": ["a", "b"], "rows": [["x", "y"], ["z"]]}
    with pytest.raises(CardError, match=r"row 1 has 1 cells, expected 2"):
        CardBoard().add("table", "T", None, data)


@pytest.mark.parametrize(
    "data",
    [
        {"columns": [], "rows": [[]]},
        {"columns": ["a"] * 9, "rows": [["x"] * 9]},
        {"columns": ["a"], "rows": []},
        {"columns": [" "], "rows": [["x"]]},
        {"columns": ["a"], "rows": [["x"]], "highlight": [1]},
        {"columns": ["a"], "rows": [[True]]},
        {"columns": ["a"], "rows": [["x"]] * 31},
        "not an object",
    ],
)
def test_invalid_table_data(data: object):
    with pytest.raises(CardError):
        CardBoard().add("table", "T", None, data)


def test_list_card_text():
    data = {
        "items": [
            {"text": "Milk", "done": True},
            {"text": "Eggs", "detail": "a dozen", "done": False},
            {"text": "Tea"},
        ]
    }
    card = CardBoard().add("list", "Shopping", None, data)
    assert card.text == "Shopping\n- [x] Milk\n- [ ] Eggs (a dozen)\n- Tea"


@pytest.mark.parametrize("data", [{"items": []}, {"items": [{"text": " "}]}, {"items": [{}]}])
def test_invalid_list_data(data: object):
    with pytest.raises(CardError):
        CardBoard().add("list", "L", None, data)


def test_unknown_type_error():
    with pytest.raises(CardError, match="unknown card type 'chart'"):
        CardBoard().add("chart", "T", None, {})


def test_reveal_order():
    board = CardBoard()
    for _ in range(3):
        board.add("list", "L", None, {"items": [{"text": "x"}]})
    assert [card.id for card in board.take_added()] == ["c1", "c2", "c3"]
    assert board.take_added() == []
    assert board.reveal(1) == ["c1"]
    assert board.reveal(5) == ["c2", "c3"]
    assert board.reveal_all() == []
    board.reset()
    assert board.reveal_all() == []
    card = board.add("list", "L", None, {"items": [{"text": "x"}]})
    assert card.id == "c4"
    assert board.take_added() == [card]
    assert board.reveal_all() == ["c4"]


def test_reset_drops_cards_not_yet_taken():
    board = CardBoard()
    board.add("list", "L", None, {"items": [{"text": "x"}]})
    board.reset()
    assert board.take_added() == []


@pytest.mark.anyio
async def test_show_card_tool_result_text():
    board = CardBoard()
    tool = show_card_tool(board)
    assert tool.name == "show_card"
    assert tool.source == "builtin"
    ok = await tool.handler({"type": "table", "title": "Plans", "data": TABLE})
    assert ok == (
        "Card c1 is ready. Write [card] in your reply where it should appear, "
        "and describe it in speech instead of reading it out."
    )
    bad = await tool.handler({"type": "table", "title": "Plans", "data": {"columns": ["a"]}})
    assert bad.startswith("Error: ")
    assert (await tool.handler({"type": "pie", "title": "x", "data": {}})).startswith("Error: ")
    assert await tool.handler({"title": "x", "data": {}}) == "Error: missing argument 'type'"
