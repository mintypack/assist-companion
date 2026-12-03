import logging

import pytest

from companion.context import compact, estimate_tokens, split_turns
from companion.look import PHOTO_PLACEHOLDER


def turn(i, tool_len=10):
    return [
        {"role": "user", "content": f"q{i}"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": f"t{i}", "type": "function", "function": {"name": "x", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": f"t{i}", "content": "r" * tool_len},
        {"role": "assistant", "content": f"a{i}"},
    ]


def turns(n, tool_len=10):
    return [m for i in range(n) for m in turn(i, tool_len)]


def recorder():
    calls = []

    async def summarize(old, note):
        calls.append((old, note))
        return "x"

    return calls, summarize


def test_estimate_tokens():
    assert estimate_tokens("abcd") == len('"abcd"') // 4 + 1


@pytest.mark.anyio
async def test_under_budget_unchanged():
    h = turn(1)
    calls, summ = recorder()
    assert await compact(h, 100, 10_000, "", summ) == (h, "")
    assert calls == []


@pytest.mark.anyio
async def test_shortens_old_tool_results_first():
    h = turn(1, 4000) + turn(2) + turn(3)
    calls, summ = recorder()
    out, note = await compact(h, 0, 900, "", summ)
    assert calls == []
    assert out[2]["content"].endswith(" [shortened]") and note == ""
    assert len(out) == len(h)


@pytest.mark.anyio
async def test_does_not_mutate_input():
    h = turn(1, 4000) + turn(2) + turn(3)
    before = [dict(m) for m in h]
    calls, summ = recorder()
    await compact(h, 0, 900, "", summ)
    assert calls == []
    assert h == before


@pytest.mark.anyio
async def test_last_two_turns_not_shortened():
    h = turn(1, 4000) + turn(2, 4000) + turn(3, 4000)
    calls, summ = recorder()
    out, _ = await compact(h, 0, 2400, "", summ)
    assert calls == []
    assert out[2]["content"].endswith(" [shortened]")
    assert out[6]["content"] == "r" * 4000
    assert out[10]["content"] == "r" * 4000


@pytest.mark.anyio
async def test_summarizes_whole_oldest_turns():
    seen = {}

    async def summ(old, note):
        seen["old"] = old
        return "note"

    h = turns(10, 200)
    out, note = await compact(h, 0, 600, "prev", summ)
    assert note == "note" and out[0]["role"] == "user"
    assert seen["old"][0] == {"role": "user", "content": "q0"}
    assert out[-4:] == turn(9, 200)


@pytest.mark.anyio
async def test_messages_before_first_user_belong_to_first_turn():
    seen = {}

    async def summ(old, note):
        seen["old"] = old
        return "note"

    h = [{"role": "assistant", "content": "hello"}, *turns(5, 200)]
    out, _ = await compact(h, 0, 400, "", summ)
    assert seen["old"][0] == {"role": "assistant", "content": "hello"}
    assert out[0]["role"] == "user"


@pytest.mark.anyio
async def test_single_turn_over_budget_returns_without_summarizing():
    h = turn(1, 4000)
    calls, summ = recorder()
    out, note = await compact(h, 0, 100, "keep", summ)
    assert calls == []
    assert note == "keep"
    assert len(out) == len(h)


@pytest.mark.anyio
async def test_nonpositive_target_moves_all_but_last_turn():
    seen = {}

    async def summ(old, note):
        seen["old"] = old
        return "n"

    h = turns(4, 200)
    out, note = await compact(h, 1000, 600, "", summ)
    assert out == turn(3, 200) and note == "n"
    assert len(seen["old"]) == 12


@pytest.mark.anyio
async def test_summarize_failure_keeps_step2_result(caplog):
    async def boom(old, note):
        raise RuntimeError("down")

    h = turns(10, 200)
    with caplog.at_level(logging.WARNING, logger="companion.context"):
        out, note = await compact(h, 0, 600, "prev", boom)
    assert note == "prev"
    assert len(out) == len(h)
    assert any("summar" in r.message.lower() for r in caplog.records)


@pytest.mark.anyio
async def test_compaction_keeps_reasoning_details_on_recent_turns():
    details = [{"type": "reasoning.encrypted", "index": 0, "data": "d" * 400}]
    h = turns(4, 4000)
    for message in h:
        if message.get("tool_calls"):
            message["reasoning_details"] = details
    calls, summ = recorder()
    out, note = await compact(h, 0, 900, "", summ)
    assert note == "x" and len(calls) == 1
    assert out[1]["reasoning_details"] == details


def photo(size: int) -> dict:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "[Photos from the look tool: front]"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * size}},
        ],
    }


def test_image_part_counts_fixed_tokens():
    assert estimate_tokens(photo(300_000)) < 2000
    assert estimate_tokens(photo(300_000)) == estimate_tokens(photo(10))
    assert estimate_tokens([photo(300_000), photo(300_000)]) >= 3000


def test_photo_message_stays_in_its_turn():
    call = {"id": "t1", "type": "function", "function": {"name": "look", "arguments": "{}"}}
    history = [
        {"role": "user", "content": "look at this"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "t1", "content": "Took 1 photo: front; it follows."},
        photo(10),
        {"role": "assistant", "content": "A cup"},
    ]
    assert split_turns(history) == [history]


@pytest.mark.parametrize(
    "note",
    [
        PHOTO_PLACEHOLDER,
        "[The photos could not be sent: the current model does not accept images]",
        "[The photos could not be sent: 413 from the model provider]",
    ],
)
def test_look_note_stays_in_its_turn(note):
    call = {"id": "t1", "type": "function", "function": {"name": "look", "arguments": "{}"}}
    history = [
        {"role": "user", "content": "look at this"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "t1", "content": "Took 1 photo: front; it follows."},
        {"role": "user", "content": note},
        {"role": "assistant", "content": "A cup"},
        {"role": "user", "content": "thanks"},
    ]
    assert split_turns(history) == [history[:5], history[5:]]
