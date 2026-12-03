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


class FakeClient:
    def __init__(
        self, stage: bool = True, fail: bool = False, app: bool = False, camera: bool = False
    ) -> None:
        self.stage = stage
        self.app = app
        self.camera = camera
        self.fail = fail
        self.entries: list[tuple[str, Any]] = []
        self.messages: list[dict[str, Any]] = []

    async def send(self, message: dict[str, Any]) -> None:
        if self.fail:
            raise ConnectionError("closed")
        self.entries.append(("json", message))
        self.messages.append(message)

    async def send_bytes(self, data: bytes) -> None:
        if self.fail:
            raise ConnectionError("closed")
        self.entries.append(("bytes", len(data)))


DEFAULT_AUDIO = b"\x01\x00" * 4


class FakeSynthesizer:
    """Yields scripted chunks per text, after an optional delay, or raises.

    A text without a script yields DEFAULT_AUDIO.
    """

    def __init__(
        self,
        scripts: dict[str, list[bytes | Exception]] | None = None,
        delays: dict[str, float] | None = None,
    ) -> None:
        self.sample_rate = 22050
        self._scripts = scripts or {}
        self._delays = delays or {}
        self.calls: list[str] = []

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        self.calls.append(text)
        await asyncio.sleep(self._delays.get(text, 0))
        for item in self._scripts.get(text, [DEFAULT_AUDIO]):
            if isinstance(item, Exception):
                raise item
            yield item


class FakeTranscriber:
    """Returns a fixed transcript, or raises, after an optional gate opens."""

    def __init__(self, result: str | Exception = "", gate: asyncio.Event | None = None) -> None:
        self._result = result
        self._gate = gate
        self.calls: list[tuple[bytes, int]] = []

    async def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        self.calls.append((pcm, sample_rate))
        if self._gate is not None:
            await self._gate.wait()
        if isinstance(self._result, Exception):
            raise self._result
        return self._result
