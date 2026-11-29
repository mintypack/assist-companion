from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Protocol

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionChunk


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Completion:
    text: str
    tool_calls: list[ToolCall]


StreamItem = TextDelta | Completion


class LLMClient(Protocol):
    def stream(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[StreamItem]: ...

    async def complete(self, messages: list[dict[str, Any]]) -> str: ...


@dataclass
class _PartialToolCall:
    id: str | None = None
    name: str | None = None
    arguments: str = ""


async def accumulate(chunks: AsyncIterable[ChatCompletionChunk]) -> AsyncGenerator[StreamItem]:
    text_parts: list[str] = []
    partials: dict[int, _PartialToolCall] = {}
    async for chunk in chunks:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta.content:
            text_parts.append(delta.content)
            yield TextDelta(delta.content)
        for fragment in delta.tool_calls or []:
            partial = partials.setdefault(fragment.index, _PartialToolCall())
            if fragment.id and partial.id is None:
                partial.id = fragment.id
            if fragment.function is None:
                continue
            if fragment.function.name and partial.name is None:
                partial.name = fragment.function.name
            if fragment.function.arguments:
                partial.arguments += fragment.function.arguments
    tool_calls = [
        ToolCall(partial.id or f"call_{index}", partial.name or "", partial.arguments)
        for index, partial in sorted(partials.items())
    ]
    yield Completion("".join(text_parts), tool_calls)


class OpenAIChatClient:
    def __init__(self, base_url: str, api_key: str, model: str, summary_model: str | None):
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key)
        # Summaries run during shutdown and settings reloads, so they must not hang for long
        self._summary_client = self._client.with_options(timeout=30, max_retries=1)
        self._model = model
        self._summary_model = summary_model

    async def stream(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[StreamItem]:
        kwargs: dict[str, Any] = {"model": self._model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        response = await self._client.chat.completions.create(stream=True, **kwargs)
        async with response, aclosing(accumulate(response)) as items:
            async for item in items:
                yield item

    async def complete(self, messages: list[dict[str, Any]]) -> str:
        kwargs: dict[str, Any] = {
            "model": self._summary_model or self._model,
            "messages": messages,
        }
        response = await self._summary_client.chat.completions.create(**kwargs)
        return response.choices[0].message.content or ""


async def list_models(base_url: str, api_key: str, timeout: float = 10) -> list[str]:  # noqa: ASYNC109
    """List the model ids offered by an OpenAI-compatible endpoint, sorted ignoring case."""
    client = AsyncOpenAI(
        base_url=base_url, api_key=api_key or "unused", timeout=timeout, max_retries=0
    )
    try:
        ids = [model.id async for model in client.models.list()]
    finally:
        await client.close()
    return sorted(ids, key=lambda model_id: (model_id.lower(), model_id))
