from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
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
    reasoning: str = ""
    reasoning_details: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])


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


_CONCATENATED_FIELDS = ("text", "summary", "data")


def merge_reasoning_details(items: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> None:
    """Merge streamed reasoning_details fragments into items, in place.

    Fragments with the same index form one entry; fragments without an index are their own
    entry. text, summary, and data are concatenated, signature keeps the last non-null value,
    and other fields keep the first non-null value.
    """
    for fragment in incoming:
        index = fragment.get("index")
        target = None
        if index is not None:
            target = next((item for item in items if item.get("index") == index), None)
        if target is None:
            items.append(dict(fragment))
            continue
        for key, value in fragment.items():
            if value is None:
                continue
            if key in _CONCATENATED_FIELDS and isinstance(value, str):
                target[key] = (target.get(key) or "") + value
            elif key == "signature" or target.get(key) is None:
                target[key] = value


async def accumulate(chunks: AsyncIterable[ChatCompletionChunk]) -> AsyncGenerator[StreamItem]:
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    reasoning_details: list[dict[str, Any]] = []
    partials: dict[int, _PartialToolCall] = {}
    async for chunk in chunks:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta.content:
            text_parts.append(delta.content)
            yield TextDelta(delta.content)
        # The SDK does not type these provider fields, so pydantic keeps them as extra data
        extra = delta.model_extra or {}
        reasoning = extra.get("reasoning")
        if isinstance(reasoning, str):
            reasoning_parts.append(reasoning)
        details = extra.get("reasoning_details")
        if isinstance(details, list):
            fragments = [item for item in details if isinstance(item, dict)]
            merge_reasoning_details(reasoning_details, fragments)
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
    yield Completion(
        "".join(text_parts),
        tool_calls,
        reasoning="".join(reasoning_parts),
        reasoning_details=reasoning_details,
    )


class OpenAIChatClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        summary_model: str | None,
        reasoning_effort: str | None = None,
    ):
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key)
        # Summaries run during shutdown and settings reloads, so they must not hang for long
        self._summary_client = self._client.with_options(timeout=30, max_retries=1)
        self._model = model
        self._summary_model = summary_model
        self._reasoning_effort = reasoning_effort

    async def stream(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[StreamItem]:
        kwargs: dict[str, Any] = {"model": self._model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        if self._reasoning_effort is not None:
            kwargs["reasoning_effort"] = self._reasoning_effort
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
