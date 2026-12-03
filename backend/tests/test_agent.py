import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx2
import openai
import pytest
from fakes import FakeLLM, Pause

from companion.agent import (
    TOO_MANY_STEPS,
    Agent,
    ReplyDelta,
    ToolFinished,
    ToolStarted,
    TurnDone,
    TurnError,
    assistant_message,
    render_for_summary,
)
from companion.builtin_tools import tool_search_tool
from companion.llm import Completion, TextDelta, ToolCall
from companion.look import PHOTO_PLACEHOLDER
from companion.registry import ToolRegistry, ToolSpec

EMPTY_SCHEMA = {"type": "object", "properties": {}}


@dataclass
class FakeConversation:
    registry: ToolRegistry
    history: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""
    images_refused: bool = False
    replaced: list[tuple[list[dict[str, Any]], str]] = field(default_factory=list)

    def system_prompt(self) -> str:
        return f"You are a test assistant. Note: {self.note}"

    def prompt_parts(self) -> dict[str, str]:
        return {
            "system": self.system_prompt(),
            "memory": "",
            "summaries": "",
            "tool_index": "",
            "session_note": "",
        }

    def add(self, message: dict[str, Any]) -> None:
        self.history.append(message)

    def replace_history(self, history: list[dict[str, Any]], note: str) -> None:
        self.replaced.append((history, note))
        self.history = list(history)
        self.note = note


def conv(echo_blocks_on: asyncio.Event | None = None) -> FakeConversation:
    async def echo(arguments: dict[str, Any]) -> str:
        if echo_blocks_on is not None:
            await echo_blocks_on.wait()
        return "echoed"

    spec = ToolSpec("echo", "Echo back.", EMPTY_SCHEMA, echo, "builtin")
    return FakeConversation(ToolRegistry([spec], loaded={"echo"}))


def tool_names(tools: list[dict[str, Any]]) -> set[str]:
    return {tool["function"]["name"] for tool in tools}


@pytest.mark.anyio
async def test_plain_reply():
    llm = FakeLLM([[TextDelta("Hi"), Completion("Hi", [])]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "hello")]
    assert events == [ReplyDelta("Hi"), TurnDone()]
    assert c.history == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "Hi"},
    ]
    assert llm.stream_calls[0][0][0] == {"role": "system", "content": c.system_prompt()}


@pytest.mark.anyio
async def test_tool_round_then_answer():
    call = ToolCall("t1", "echo", "{}")
    llm = FakeLLM([[Completion("", [call])], [TextDelta("done"), Completion("done", [])]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "go")]
    assert events == [
        ToolStarted("echo"),
        ToolFinished("echo", True),
        ReplyDelta("done"),
        TurnDone(),
    ]
    assert c.history[1] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "echo", "arguments": "{}"}}
        ],
    }
    assert c.history[2] == {"role": "tool", "tool_call_id": "t1", "content": "echoed"}
    assert llm.stream_calls[1][0][-1]["role"] == "tool"


@pytest.mark.anyio
async def test_failed_tool_reports_not_ok():
    llm = FakeLLM([[Completion("", [ToolCall("t1", "missing", "{}")])], [Completion("ok", [])]])
    events = [e async for e in Agent(llm, 24000).run_turn(conv(), "go")]
    assert ToolFinished("missing", False) in events


@pytest.mark.anyio
async def test_tools_loaded_mid_turn_are_sent_next_round():
    async def hidden(arguments: dict[str, Any]) -> str:
        return "secret"

    registry = ToolRegistry(
        [ToolSpec("hidden", "A hidden tool.", EMPTY_SCHEMA, hidden, "builtin")], loaded=set()
    )
    registry.register(tool_search_tool(registry), loaded=True)
    c = FakeConversation(registry)
    call = ToolCall("t1", "tool_search", '{"query": "select:hidden"}')
    llm = FakeLLM([[Completion("", [call])], [Completion("ok", [])]])
    [e async for e in Agent(llm, 24000).run_turn(c, "find it")]
    assert "hidden" not in tool_names(llm.stream_calls[0][1])
    assert "hidden" in tool_names(llm.stream_calls[1][1])


@pytest.mark.anyio
async def test_stops_after_max_tool_rounds():
    call = ToolCall("t", "echo", "{}")
    llm = FakeLLM([[Completion("", [call])]] * 3)
    c = conv()
    events = [e async for e in Agent(llm, 24000, max_tool_rounds=3).run_turn(c, "loop")]
    assert events[-2:] == [ReplyDelta("I stopped after too many tool steps."), TurnDone()]
    assert c.history[-1] == {"role": "assistant", "content": "I stopped after too many tool steps."}
    assert len(llm.stream_calls) == 3


@pytest.mark.anyio
async def test_cancel_mid_tool_round_keeps_history_valid():
    gate = asyncio.Event()
    c = conv(echo_blocks_on=gate)
    llm = FakeLLM([[Completion("", [ToolCall("t1", "echo", "{}"), ToolCall("t2", "echo", "{}")])]])

    async def consume():
        async for _ in Agent(llm, 24000).run_turn(c, "go"):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    ids = {tc["id"] for m in c.history if m.get("tool_calls") for tc in m["tool_calls"]}
    answered = {m["tool_call_id"] for m in c.history if m["role"] == "tool"}
    assert ids == answered == {"t1", "t2"}
    assert [m["content"] for m in c.history if m["role"] == "tool"] == [
        "Error: cancelled",
        "Error: cancelled",
    ]


@pytest.mark.anyio
async def test_cancel_mid_stream_keeps_partial_text():
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Hel"), Pause(gate), TextDelta("lo"), Completion("Hello", [])]])
    c = conv()

    async def consume():
        async for _ in Agent(llm, 24000).run_turn(c, "hi"):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert c.history == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Hel"},
    ]


@pytest.mark.anyio
async def test_aclose_mid_stream_keeps_partial_text():
    llm = FakeLLM([[TextDelta("Hel"), TextDelta("lo"), Completion("Hello", [])]])
    c = conv()
    turn = Agent(llm, 24000).run_turn(c, "hi")
    assert await anext(turn) == ReplyDelta("Hel")
    await turn.aclose()
    assert c.history[-1] == {"role": "assistant", "content": "Hel"}


@pytest.mark.anyio
async def test_llm_error_yields_turn_error():
    llm = FakeLLM([[TextDelta("Par"), RuntimeError("down")]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "hi")]
    assert events == [ReplyDelta("Par"), TurnError("down")]
    assert c.history == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Par"},
    ]


@pytest.mark.anyio
async def test_llm_error_without_message_uses_type_name():
    llm = FakeLLM([[RuntimeError()]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "hi")]
    assert events == [TurnError("RuntimeError")]
    assert c.history == [{"role": "user", "content": "hi"}]


@pytest.mark.anyio
async def test_compaction_inside_turn_updates_history_and_note():
    llm = FakeLLM([[Completion("fine", [])]], summary="User likes tea.")
    c = conv()
    c.note = "Old note."
    for i in range(6):
        c.history.append({"role": "user", "content": f"question {i} " + "x" * 200})
        c.history.append({"role": "assistant", "content": f"answer {i} " + "y" * 200})
    [e async for e in Agent(llm, 400).run_turn(c, "next")]
    assert len(c.replaced) == 1
    assert c.note == "User likes tea."
    summary_messages = llm.complete_calls[0]
    assert summary_messages[0]["role"] == "system"
    assert "Old note." in summary_messages[1]["content"]
    assert "user: question 0" in summary_messages[1]["content"]
    sent = llm.stream_calls[0][0]
    assert "User likes tea." in sent[0]["content"]
    assert sent[-1] == {"role": "user", "content": "next"}
    assert len(sent) < 14


@pytest.mark.anyio
async def test_stream_without_completion_yields_turn_error():
    llm = FakeLLM([[TextDelta("Hal")]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "hi")]
    assert events == [ReplyDelta("Hal"), TurnError("LLM stream ended without a completion")]
    assert c.history[-1] == {"role": "assistant", "content": "Hal"}


@dataclass
class FakeRecorder:
    rounds: list[tuple[dict[str, str], list[dict[str, Any]], list[str]]] = field(
        default_factory=list
    )
    calls: list[tuple[str, str, str, int, bool]] = field(default_factory=list)
    replies: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    finished: int = 0

    def round(
        self, parts: dict[str, str], history: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> None:
        self.rounds.append((parts, list(history), sorted(tool_names(tools))))

    def reply(self, text: str) -> None:
        self.replies.append(text)

    def tool_call(self, name: str, arguments: str, result: str, duration_ms: int, ok: bool) -> None:
        self.calls.append((name, arguments, result, duration_ms, ok))

    def error(self, message: str) -> None:
        self.errors.append(message)

    def done(self) -> None:
        self.finished += 1


@pytest.mark.anyio
async def test_agent_reports_rounds_calls_and_reply():
    call = ToolCall("t1", "echo", '{"a": 1}')
    llm = FakeLLM([[Completion("", [call])], [TextDelta("done"), Completion("done", [])]])
    c = conv()
    recorder = FakeRecorder()
    _ = [e async for e in Agent(llm, 24000).run_turn(c, "go", recorder)]
    assert len(recorder.rounds) == 2
    parts, history, tools = recorder.rounds[0]
    assert parts == c.prompt_parts() and tools == ["echo"]
    assert history == [{"role": "user", "content": "go"}]
    assert len(recorder.rounds[1][1]) == 3
    [(name, arguments, result, duration_ms, ok)] = recorder.calls
    assert (name, arguments, result, ok) == ("echo", '{"a": 1}', "echoed", True)
    assert duration_ms >= 0
    assert recorder.replies == ["done"] and recorder.errors == []
    assert recorder.finished == 1


@pytest.mark.anyio
async def test_agent_reports_llm_error_and_partial_reply():
    llm = FakeLLM([[TextDelta("par"), RuntimeError("down")]])
    recorder = FakeRecorder()
    _ = [e async for e in Agent(llm, 24000).run_turn(conv(), "go", recorder)]
    assert recorder.replies == ["par"] and recorder.errors == ["down"]
    assert recorder.finished == 1


@pytest.mark.anyio
async def test_agent_reports_too_many_steps():
    call = ToolCall("t1", "echo", "{}")
    llm = FakeLLM([[Completion("", [call])]] * 2)
    recorder = FakeRecorder()
    _ = [e async for e in Agent(llm, 24000, max_tool_rounds=2).run_turn(conv(), "go", recorder)]
    assert len(recorder.calls) == 2 and recorder.replies == [TOO_MANY_STEPS]


DETAILS = [{"type": "reasoning.text", "index": 0, "text": "think", "signature": "sig"}]
TOOL_CALLS = [{"id": "t1", "type": "function", "function": {"name": "echo", "arguments": "{}"}}]


def test_assistant_message_carries_reasoning_details():
    call = ToolCall("t1", "echo", "{}")
    message = assistant_message(
        Completion("", [call], reasoning="think", reasoning_details=DETAILS)
    )
    assert message == {
        "role": "assistant",
        "content": None,
        "tool_calls": TOOL_CALLS,
        "reasoning_details": DETAILS,
    }
    plain = assistant_message(Completion("", [call], reasoning="think"))
    assert plain == {
        "role": "assistant",
        "content": None,
        "tool_calls": TOOL_CALLS,
        "reasoning": "think",
    }
    assert assistant_message(Completion("", [call])) == {
        "role": "assistant",
        "content": None,
        "tool_calls": TOOL_CALLS,
    }
    assert assistant_message(Completion("Hi", [], reasoning_details=DETAILS)) == {
        "role": "assistant",
        "content": "Hi",
        "reasoning_details": DETAILS,
    }
    assert assistant_message(Completion("Hi", [])) == {"role": "assistant", "content": "Hi"}


@pytest.mark.anyio
async def test_reasoning_details_sent_back_with_tool_results():
    call = ToolCall("t1", "echo", "{}")
    llm = FakeLLM(
        [
            [Completion("", [call], reasoning_details=DETAILS)],
            [TextDelta("done"), Completion("done", [])],
        ]
    )
    c = conv()
    _ = [e async for e in Agent(llm, 24000).run_turn(c, "go")]
    sent = llm.stream_calls[1][0]
    assert sent[-2]["reasoning_details"] == DETAILS
    assert sent[-1]["role"] == "tool"


def test_render_for_summary_skips_reasoning():
    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": TOOL_CALLS,
            "reasoning_details": DETAILS,
        },
        {"role": "assistant", "content": "ok", "reasoning": "secret thought"},
    ]
    text = render_for_summary(messages)
    assert "think" not in text and "secret thought" not in text and "sig" not in text
    assert text.splitlines() == ["user: go", "assistant called echo({})", "assistant: ok"]


PHOTO_MESSAGE: dict[str, Any] = {
    "role": "user",
    "content": [
        {"type": "text", "text": "[Photos from the look tool: front]"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
    ],
}
IMAGES_NOTE = "[The photos could not be sent: the current model does not accept images]"


def status_error(status: int, message: str) -> openai.APIStatusError:
    request = httpx2.Request("POST", "http://llm.test")
    return openai.APIStatusError(
        message, response=httpx2.Response(status, request=request), body=None
    )


def photos_once() -> Any:
    sent: list[bool] = []

    def photos() -> dict[str, Any] | None:
        if sent:
            return None
        sent.append(True)
        return PHOTO_MESSAGE

    return photos


def has_image(messages: list[dict[str, Any]]) -> bool:
    return any(isinstance(m.get("content"), list) for m in messages)


def tool_round() -> list[Any]:
    return [Completion("", [ToolCall("t1", "echo", "{}")])]


@pytest.mark.anyio
async def test_hidden_tool_not_offered():
    async def look(arguments: dict[str, Any]) -> str:
        return "looked"

    c = conv()
    c.registry.register(ToolSpec("look", "Look.", EMPTY_SCHEMA, look, "builtin"), loaded=True)
    llm = FakeLLM([[Completion("ok", [])]])
    _ = [e async for e in Agent(llm, 24000).run_turn(c, "hi", hidden=frozenset({"look"}))]
    assert tool_names(llm.stream_calls[0][1]) == {"echo"}


@pytest.mark.anyio
async def test_hidden_tool_call_is_not_executed():
    calls: list[dict[str, Any]] = []

    async def look(arguments: dict[str, Any]) -> str:
        calls.append(arguments)
        return "looked"

    c = conv()
    c.registry.register(ToolSpec("look", "Look.", EMPTY_SCHEMA, look, "builtin"), loaded=True)
    llm = FakeLLM([[Completion("", [ToolCall("t1", "look", "{}")])], [Completion("ok", [])]])
    events = [e async for e in Agent(llm, 24000).run_turn(c, "hi", hidden=frozenset({"look"}))]
    assert calls == []
    assert ToolFinished("look", ok=False) in events
    tool_message = llm.stream_calls[1][0][-1]
    assert tool_message == {
        "role": "tool",
        "tool_call_id": "t1",
        "content": "Error: look is not available right now.",
    }


@pytest.mark.anyio
async def test_photo_message_follows_tool_results():
    llm = FakeLLM([tool_round(), [Completion("I see a cup", [])]])
    c = conv()
    _ = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    messages = llm.stream_calls[1][0]
    assert messages[-2]["role"] == "tool"
    assert messages[-1] == PHOTO_MESSAGE


@pytest.mark.anyio
async def test_photos_removed_after_turn():
    llm = FakeLLM([tool_round(), [Completion("I see a cup", [])]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    assert events[-1] == TurnDone()
    assert not has_image(c.history)
    assert {"role": "user", "content": PHOTO_PLACEHOLDER} in c.history
    assert c.history[-1] == {"role": "assistant", "content": "I see a cup"}


@pytest.mark.anyio
async def test_image_rejection_retries_without_photos_and_refuses():
    error = status_error(404, "No endpoints found that support image input")
    llm = FakeLLM([tool_round(), [error], [Completion("I cannot see", [])]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    assert events[-1] == TurnDone()
    assert len(llm.stream_calls) == 3
    assert has_image(llm.stream_calls[1][0])
    retried = llm.stream_calls[2][0]
    assert not has_image(retried)
    assert retried[-1] == {"role": "user", "content": IMAGES_NOTE}
    assert c.images_refused is True


@pytest.mark.anyio
async def test_look_hidden_for_rest_of_turn_after_image_refusal():
    calls: list[dict[str, Any]] = []

    async def look(arguments: dict[str, Any]) -> str:
        calls.append(arguments)
        return "looked"

    error = status_error(404, "No endpoints found that support image input")
    look_again: list[Any] = [Completion("", [ToolCall("t2", "look", "{}")])]
    llm = FakeLLM([tool_round(), [error], look_again, [Completion("I cannot see", [])]])
    c = conv()
    c.registry.register(ToolSpec("look", "Look.", EMPTY_SCHEMA, look, "builtin"), loaded=True)
    events = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    assert events[-1] == TurnDone()
    assert "look" in tool_names(llm.stream_calls[0][1])
    assert "look" not in tool_names(llm.stream_calls[2][1])
    assert "look" not in tool_names(llm.stream_calls[3][1])
    assert calls == []
    assert llm.stream_calls[3][0][-1] == {
        "role": "tool",
        "tool_call_id": "t2",
        "content": "Error: look is not available right now.",
    }


@pytest.mark.anyio
async def test_other_400_retries_and_keeps_tool():
    error = status_error(400, "Request too large")
    llm = FakeLLM([tool_round(), [error], [Completion("Too big", [])]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    assert events[-1] == TurnDone()
    retried = llm.stream_calls[2][0]
    assert retried[-1] == {
        "role": "user",
        "content": "[The photos could not be sent: 400 from the model provider]",
    }
    assert c.images_refused is False


@pytest.mark.anyio
async def test_429_is_a_turn_error():
    error = status_error(429, "Rate limited")
    llm = FakeLLM([tool_round(), [error]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    assert isinstance(events[-1], TurnError)
    assert len(llm.stream_calls) == 2
    assert c.images_refused is False
    assert not has_image(c.history)
    assert {"role": "user", "content": PHOTO_PLACEHOLDER} in c.history


@pytest.mark.anyio
async def test_second_rejection_is_a_turn_error():
    error = status_error(404, "No endpoints found that support image input")
    llm = FakeLLM([tool_round(), [error], [status_error(400, "bad")]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "look", photos=photos_once())]
    assert isinstance(events[-1], TurnError)
    assert len(llm.stream_calls) == 3


@pytest.mark.anyio
async def test_rejection_without_photos_is_a_turn_error():
    llm = FakeLLM([[status_error(400, "bad request")]])
    c = conv()
    events = [e async for e in Agent(llm, 24000).run_turn(c, "hi")]
    assert isinstance(events[-1], TurnError)
    assert len(llm.stream_calls) == 1


@pytest.mark.anyio
async def test_cancel_removes_photos():
    gate = asyncio.Event()
    llm = FakeLLM([tool_round(), [Pause(gate), Completion("never", [])]])
    c = conv()

    async def consume():
        async for _ in Agent(llm, 24000).run_turn(c, "look", photos=photos_once()):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    assert has_image(llm.stream_calls[1][0])
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not has_image(c.history)
    assert {"role": "user", "content": PHOTO_PLACEHOLDER} in c.history


@pytest.mark.anyio
async def test_debug_round_has_no_photo_data():
    llm = FakeLLM([tool_round(), [Completion("I see a cup", [])]])
    c = conv()
    recorder = FakeRecorder()
    turn = Agent(llm, 24000).run_turn(c, "look", recorder, photos=photos_once())
    _ = [e async for e in turn]
    history = recorder.rounds[1][1]
    assert not has_image(history)
    assert history[-1] == {"role": "user", "content": PHOTO_PLACEHOLDER}
