import asyncio
import json
import os
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fakes import FakeLLM, Pause
from openai import DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT
from openai.types.chat import ChatCompletionChunk

from companion.llm import (
    Completion,
    OpenAIChatClient,
    TextDelta,
    ToolCall,
    accumulate,
    merge_reasoning_details,
)


def chunk(content=None, tool_calls=None, finish=None, **extra: Any) -> ChatCompletionChunk:
    return ChatCompletionChunk.model_validate(
        {
            "id": "c",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "delta": {"content": content, "tool_calls": tool_calls, **extra},
                }
            ],
        }
    )


def usage_chunk() -> ChatCompletionChunk:
    return ChatCompletionChunk.model_validate(
        {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m", "choices": []}
    )


async def collect(chunks):
    async def gen():
        for c in chunks:
            yield c

    return [item async for item in accumulate(gen())]


def tool_fragment(index, id=None, name=None, arguments=None) -> dict[str, Any]:
    function: dict[str, Any] = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    fragment: dict[str, Any] = {"index": index, "function": function}
    if id is not None:
        fragment["id"] = id
        fragment["type"] = "function"
    return fragment


@pytest.mark.anyio
async def test_text_only():
    items = await collect([chunk("Hel"), chunk("lo"), chunk(finish="stop")])
    assert items == [TextDelta("Hel"), TextDelta("lo"), Completion("Hello", [])]


@pytest.mark.anyio
async def test_empty_choices_and_empty_content_skipped():
    items = await collect([chunk(""), usage_chunk(), chunk("a"), usage_chunk()])
    assert items == [TextDelta("a"), Completion("a", [])]


@pytest.mark.anyio
async def test_tool_call_fragments_merge():
    items = await collect(
        [
            chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "ha__on", "arguments": '{"na'},
                    }
                ]
            ),
            chunk(tool_calls=[{"index": 0, "function": {"arguments": 'me": "lamp"}'}}]),
            chunk(finish="tool_calls"),
        ]
    )
    assert items[-1] == Completion("", [ToolCall("t1", "ha__on", '{"name": "lamp"}')])


@pytest.mark.anyio
async def test_repeated_id_and_name_not_concatenated():
    items = await collect(
        [
            chunk(tool_calls=[tool_fragment(0, "t1", "x", '{"a"')]),
            chunk(tool_calls=[tool_fragment(0, "t1", "x", ": 1}")]),
        ]
    )
    assert items[-1] == Completion("", [ToolCall("t1", "x", '{"a": 1}')])


@pytest.mark.anyio
async def test_two_parallel_tool_calls():
    items = await collect(
        [
            chunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": "a",
                        "type": "function",
                        "function": {"name": "x", "arguments": "{}"},
                    },
                    {
                        "index": 1,
                        "id": "b",
                        "type": "function",
                        "function": {"name": "y", "arguments": "{}"},
                    },
                ]
            ),
            chunk(finish="tool_calls"),
        ]
    )
    last = items[-1]
    assert isinstance(last, Completion)
    assert [c.id for c in last.tool_calls] == ["a", "b"]


@pytest.mark.anyio
async def test_tool_calls_ordered_by_index_and_missing_id_defaulted():
    items = await collect(
        [
            chunk(tool_calls=[tool_fragment(1, None, "y", "{}")]),
            chunk(tool_calls=[tool_fragment(0, "a", "x", "{}")]),
        ]
    )
    last = items[-1]
    assert isinstance(last, Completion)
    assert last.tool_calls == [ToolCall("a", "x", "{}"), ToolCall("call_1", "y", "{}")]


@pytest.mark.anyio
async def test_fake_llm_replays_scripts():
    llm = FakeLLM([[TextDelta("hi"), Completion("hi", [])]])
    items = [i async for i in llm.stream([{"role": "user", "content": "x"}], [])]
    assert items[-1] == Completion("hi", []) and len(llm.stream_calls) == 1


@pytest.mark.anyio
async def test_fake_llm_records_deep_copies():
    llm = FakeLLM([[Completion("", [])]])
    messages = [{"role": "user", "content": "x"}]
    _ = [i async for i in llm.stream(messages, [])]
    messages[0]["content"] = "changed"
    assert llm.stream_calls[0][0][0]["content"] == "x"


@pytest.mark.anyio
async def test_fake_llm_pause_waits_for_event():
    event = asyncio.Event()
    llm = FakeLLM([[TextDelta("a"), Pause(event), Completion("a", [])]])
    stream = llm.stream([], [])
    assert await anext(stream) == TextDelta("a")
    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    assert not pending.done()
    event.set()
    assert await pending == Completion("a", [])


@pytest.mark.anyio
async def test_fake_llm_raises_exception_item():
    llm = FakeLLM([[TextDelta("a"), RuntimeError("boom")]])
    stream = llm.stream([], [])
    assert await anext(stream) == TextDelta("a")
    with pytest.raises(RuntimeError, match="boom"):
        await anext(stream)


@pytest.mark.anyio
async def test_fake_llm_no_script_left():
    llm = FakeLLM([])
    with pytest.raises(AssertionError, match="FakeLLM: no script left"):
        await anext(llm.stream([], []))


@pytest.mark.anyio
async def test_fake_llm_complete_returns_or_raises_summary():
    llm = FakeLLM([], summary="s")
    assert await llm.complete([{"role": "user", "content": "x"}]) == "s"
    assert llm.complete_calls == [[{"role": "user", "content": "x"}]]
    failing = FakeLLM([], summary=ValueError("bad"))
    with pytest.raises(ValueError, match="bad"):
        await failing.complete([])


class _FakeResponse:
    def __init__(self, chunks: list[ChatCompletionChunk]):
        self._chunks = chunks
        self.closed = False

    def __aiter__(self) -> AsyncIterator[ChatCompletionChunk]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[ChatCompletionChunk]:
        for c in self._chunks:
            yield c

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        self.closed = True


class _Recorder:
    def __init__(self, chunks: list[ChatCompletionChunk]):
        self.chunks = chunks
        self.kwargs: dict[str, Any] = {}
        self.response = _FakeResponse([])

    async def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if kwargs.get("stream"):
            chunks = self.chunks

            self.response = _FakeResponse(chunks)
            return self.response

        message = SimpleNamespace(content=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _client_with(recorder: _Recorder, summary_model: str | None) -> OpenAIChatClient:
    client = OpenAIChatClient("http://localhost:1/v1", "key", "main", summary_model)
    client._client.chat.completions.create = recorder.create  # pyright: ignore[reportAttributeAccessIssue]
    client._summary_client.chat.completions.create = recorder.create  # pyright: ignore[reportAttributeAccessIssue]
    return client


def test_summary_client_has_short_timeout_and_one_retry():
    client = OpenAIChatClient("http://localhost:1/v1", "key", "main", None)
    assert client._summary_client.timeout == 30
    assert client._summary_client.max_retries == 1
    assert client._client.timeout == DEFAULT_TIMEOUT
    assert client._client.max_retries == DEFAULT_MAX_RETRIES


@pytest.mark.anyio
async def test_client_stream_omits_empty_tools():
    recorder = _Recorder([chunk("hi")])
    client = _client_with(recorder, None)
    items = [i async for i in client.stream([{"role": "user", "content": "x"}], [])]
    assert items[-1] == Completion("hi", [])
    assert "tools" not in recorder.kwargs and recorder.kwargs["model"] == "main"
    assert recorder.kwargs["stream"] is True


@pytest.mark.anyio
async def test_client_stream_passes_tools():
    recorder = _Recorder([chunk("hi")])
    client = _client_with(recorder, None)
    tools = [{"type": "function", "function": {"name": "t"}}]
    _ = [i async for i in client.stream([], tools)]
    assert recorder.kwargs["tools"] == tools


@pytest.mark.anyio
async def test_client_complete_uses_summary_model_and_handles_none():
    recorder = _Recorder([])
    assert await _client_with(recorder, "small").complete([]) == ""
    assert recorder.kwargs["model"] == "small"
    assert "tools" not in recorder.kwargs
    assert await _client_with(recorder, None).complete([]) == ""
    assert recorder.kwargs["model"] == "main"


@pytest.mark.live
@pytest.mark.anyio
async def test_live_endpoint_streams():
    # Needs LIVE_LLM_BASE_URL, LIVE_LLM_API_KEY, LIVE_LLM_MODEL; run with -m live
    base_url = os.environ.get("LIVE_LLM_BASE_URL")
    api_key = os.environ.get("LIVE_LLM_API_KEY")
    model = os.environ.get("LIVE_LLM_MODEL")
    if not (base_url and api_key and model):
        pytest.skip("LIVE_LLM_BASE_URL, LIVE_LLM_API_KEY, LIVE_LLM_MODEL not all set")
    client = OpenAIChatClient(base_url, api_key, model, None)
    items = [i async for i in client.stream([{"role": "user", "content": "Say ok"}], [])]
    last = items[-1]
    assert isinstance(last, Completion) and last.text


@pytest.mark.anyio
async def test_client_stream_closes_response_on_early_exit():
    recorder = _Recorder([chunk("a"), chunk("b")])
    gen = _client_with(recorder, None).stream([], [])
    assert await anext(gen) == TextDelta("a")
    assert not recorder.response.closed
    await gen.aclose()  # pyright: ignore[reportAttributeAccessIssue]
    assert recorder.response.closed


@pytest.mark.anyio
async def test_accumulate_merges_reasoning_details():
    items = await collect(
        [
            chunk(reasoning_details=[{"type": "reasoning.text", "index": 0, "text": "Let "}]),
            chunk(reasoning_details=[{"type": "reasoning.text", "index": 0, "text": "me"}]),
            chunk(reasoning_details=[{"type": "reasoning.text", "index": 0, "signature": "sig"}]),
            chunk(reasoning_details=[{"type": "reasoning.encrypted", "index": 1, "data": "abc"}]),
            chunk(tool_calls=[tool_fragment(0, "t1", "x", "{}")], finish="tool_calls"),
        ]
    )
    last = items[-1]
    assert isinstance(last, Completion)
    assert last.reasoning_details == [
        {"type": "reasoning.text", "index": 0, "text": "Let me", "signature": "sig"},
        {"type": "reasoning.encrypted", "index": 1, "data": "abc"},
    ]
    assert last.reasoning == ""
    assert last.tool_calls == [ToolCall("t1", "x", "{}")]


@pytest.mark.anyio
async def test_accumulate_collects_plain_reasoning():
    items = await collect([chunk(reasoning="a"), chunk(reasoning="b"), chunk("hi")])
    assert items == [TextDelta("hi"), Completion("hi", [], reasoning="ab")]
    last = items[-1]
    assert isinstance(last, Completion) and last.reasoning_details == []


def test_merge_reasoning_details_rule():
    items: list[dict[str, Any]] = []
    merge_reasoning_details(
        items,
        [
            {"type": "reasoning.summary", "index": 0, "summary": "A", "format": "f1"},
            {"type": "reasoning.text", "text": "loose"},
        ],
    )
    merge_reasoning_details(
        items,
        [
            {"type": "reasoning.summary", "index": 0, "summary": "B", "format": "f2", "id": None},
            {"type": "reasoning.summary", "index": 0, "signature": "s1", "id": "r1"},
            {"type": "reasoning.summary", "index": 0, "signature": "s2", "id": "r2"},
            {"type": "reasoning.text", "text": "loose2"},
        ],
    )
    assert items == [
        {
            "type": "reasoning.summary",
            "index": 0,
            "summary": "AB",
            "format": "f1",
            "id": "r1",
            "signature": "s2",
        },
        {"type": "reasoning.text", "text": "loose"},
        {"type": "reasoning.text", "text": "loose2"},
    ]


def _sse(*payloads: dict[str, Any]) -> bytes:
    lines = [f"data: {json.dumps(payload)}\n\n" for payload in payloads]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def _client_with_transport(reasoning_effort: str | None) -> tuple[OpenAIChatClient, list[dict]]:
    bodies: list[dict] = []
    stream_body = _sse(chunk("ok").model_dump(exclude_none=True))
    completion = {
        "id": "c",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "summary"},
            }
        ],
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if body.get("stream"):
            return httpx2.Response(
                200, content=stream_body, headers={"content-type": "text/event-stream"}
            )
        return httpx2.Response(200, json=completion)

    client = OpenAIChatClient(
        "http://localhost:1/v1", "key", "main", None, reasoning_effort=reasoning_effort
    )
    # Both SDK clients share one httpx client, so swapping its transport covers both
    client._client._client._transport = httpx2.MockTransport(handler)  # pyright: ignore[reportAttributeAccessIssue]
    return client, bodies


@pytest.mark.anyio
async def test_stream_sends_reasoning_effort_only_when_set():
    client, bodies = _client_with_transport("high")
    items = [i async for i in client.stream([{"role": "user", "content": "x"}], [])]
    assert items[-1] == Completion("ok", [])
    assert await client.complete([{"role": "user", "content": "x"}]) == "summary"
    assert bodies[0]["reasoning_effort"] == "high"
    assert "reasoning_effort" not in bodies[1] and "reasoning" not in bodies[1]

    client, bodies = _client_with_transport(None)
    _ = [i async for i in client.stream([{"role": "user", "content": "x"}], [])]
    assert "reasoning_effort" not in bodies[0] and "reasoning" not in bodies[0]
