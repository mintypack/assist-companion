import asyncio
import copy
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from companion.llm import Completion, StreamItem, TextDelta


@dataclass
class Pause:
    event: asyncio.Event


class FakeLLM:
    def __init__(
        self,
        scripts: list[list[TextDelta | Completion | Pause | Exception]],
        summary: str | Exception = "summary",
    ):
        self._scripts = list(scripts)
        self._summary = summary
        self.stream_calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        self.complete_calls: list[list[dict[str, Any]]] = []

    async def stream(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[StreamItem]:
        self.stream_calls.append((copy.deepcopy(messages), copy.deepcopy(tools)))
        if not self._scripts:
            raise AssertionError("FakeLLM: no script left")
        for item in self._scripts.pop(0):
            if isinstance(item, Exception):
                raise item
            if isinstance(item, Pause):
                await item.event.wait()
                continue
            yield item

    async def complete(self, messages: list[dict[str, Any]]) -> str:
        self.complete_calls.append(copy.deepcopy(messages))
        if isinstance(self._summary, Exception):
            raise self._summary
        return self._summary
