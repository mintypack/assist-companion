import asyncio
from dataclasses import dataclass, field
from typing import Any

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
from companion.registry import ToolRegistry, ToolSpec

EMPTY_SCHEMA = {"type": "object", "properties": {}}


@dataclass
class FakeConversation:
    registry: ToolRegistry
    history: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""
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
