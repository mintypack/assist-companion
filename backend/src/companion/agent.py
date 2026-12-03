import re
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import openai

from companion.context import compact, estimate_tokens
from companion.llm import Completion, LLMClient, StreamItem, TextDelta
from companion.look import LOOK_TOOL, PHOTO_PLACEHOLDER, PHOTOS_NOT_SENT, is_photo_message
from companion.registry import ToolRegistry

SUMMARIZE_PROMPT = (
    "Summarize the earlier part of this conversation for your own reference. "
    "Merge it with the existing note if there is one. "
    "Keep names, decisions, requests and their outcomes. At most 5 short lines."
)
TOO_MANY_STEPS = "I stopped after too many tool steps."
CANCELLED_RESULT = "Error: cancelled"
NO_COMPLETION = "LLM stream ended without a completion"
IMAGES_REFUSED_NOTE = f"{PHOTOS_NOT_SENT}: the current model does not accept images]"
# Provider statuses that may mean the request with photos was refused; retried once without them
PHOTO_REJECT_STATUSES = frozenset({400, 404, 413, 415, 422})
IMAGE_ERROR = re.compile(r"image|vision|multimodal", re.IGNORECASE)


@dataclass(frozen=True)
class ReplyDelta:
    text: str


@dataclass(frozen=True)
class ToolStarted:
    name: str


@dataclass(frozen=True)
class ToolFinished:
    name: str
    ok: bool


@dataclass(frozen=True)
class TurnDone:
    pass


@dataclass(frozen=True)
class TurnError:
    message: str


AgentEvent = ReplyDelta | ToolStarted | ToolFinished | TurnDone | TurnError


class TurnRecorder(Protocol):
    def round(
        self, parts: dict[str, str], history: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> None: ...

    def reply(self, text: str) -> None: ...

    def tool_call(
        self, name: str, arguments: str, result: str, duration_ms: int, ok: bool
    ) -> None: ...

    def error(self, message: str) -> None: ...

    def done(self) -> None: ...


class Conversation(Protocol):
    history: list[dict[str, Any]]
    note: str
    registry: ToolRegistry
    images_refused: bool

    def system_prompt(self) -> str: ...

    def prompt_parts(self) -> dict[str, str]: ...

    def add(self, message: dict[str, Any]) -> None: ...

    def replace_history(self, history: list[dict[str, Any]], note: str) -> None: ...


def render_for_summary(messages: list[dict[str, Any]]) -> str:
    lines = []
    for message in messages:
        role = message.get("role", "")
        content = message.get("content")
        if content:
            lines.append(f"{role}: {content}")
        for call in message.get("tool_calls") or []:
            function = call["function"]
            lines.append(f"assistant called {function['name']}({function['arguments']})")
    return "\n".join(lines)


def assistant_message(completion: Completion) -> dict[str, Any]:
    if not completion.tool_calls:
        message: dict[str, Any] = {"role": "assistant", "content": completion.text}
    else:
        message = {
            "role": "assistant",
            "content": completion.text or None,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in completion.tool_calls
            ],
        }
    # Providers need the reasoning back unchanged to continue it across tool calls
    if completion.reasoning_details:
        message["reasoning_details"] = completion.reasoning_details
    elif completion.reasoning:
        message["reasoning"] = completion.reasoning
    return message


def fill_missing_tool_results(conv: Conversation) -> None:
    """Answer every tool call of the last assistant message that has no tool message."""
    last = None
    for index in range(len(conv.history) - 1, -1, -1):
        if conv.history[index].get("role") == "assistant":
            last = index
            break
    if last is None:
        return
    answered = {
        message.get("tool_call_id")
        for message in conv.history[last + 1 :]
        if message.get("role") == "tool"
    }
    for call in conv.history[last].get("tool_calls") or []:
        if call["id"] not in answered:
            conv.add({"role": "tool", "tool_call_id": call["id"], "content": CANCELLED_RESULT})


def replace_photos(history: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Copy history with every photo message replaced by a text user message."""
    return [
        {"role": "user", "content": text} if is_photo_message(message) else message
        for message in history
    ]


def photo_rejection(exc: Exception) -> tuple[str, bool] | None:
    """The note for an error that may be a refusal of photos, and whether it names images."""
    if not isinstance(exc, openai.APIStatusError) or exc.status_code not in PHOTO_REJECT_STATUSES:
        return None
    if IMAGE_ERROR.search(str(exc)):
        return IMAGES_REFUSED_NOTE, True
    return f"{PHOTOS_NOT_SENT}: {exc.status_code} from the model provider]", False


async def close_stream(stream: AsyncIterator[StreamItem]) -> None:
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        await aclose()


class Agent:
    def __init__(self, llm: LLMClient, budget_tokens: int, max_tool_rounds: int = 8) -> None:
        self.llm = llm
        self.budget_tokens = budget_tokens
        self.max_tool_rounds = max_tool_rounds

    async def summarize(self, old: list[dict[str, Any]], note: str) -> str:
        parts = []
        if note:
            parts.append(f"Existing note:\n{note}")
        parts.append(f"Earlier conversation:\n{render_for_summary(old)}")
        return await self.llm.complete(
            [
                {"role": "system", "content": SUMMARIZE_PROMPT},
                {"role": "user", "content": "\n\n".join(parts)},
            ]
        )

    async def compact_history(self, conv: Conversation, tools: list[dict[str, Any]]) -> None:
        system = {"role": "system", "content": conv.system_prompt()}
        history, note = await compact(
            conv.history,
            fixed_tokens=estimate_tokens(system) + estimate_tokens(tools),
            budget=self.budget_tokens,
            note=conv.note,
            summarize=self.summarize,
        )
        if history != conv.history or note != conv.note:
            conv.replace_history(history, note)

    async def run_turn(
        self,
        conv: Conversation,
        text: str,
        recorder: TurnRecorder | None = None,
        *,
        hidden: frozenset[str] = frozenset(),
        photos: Callable[[], dict[str, Any] | None] | None = None,
    ) -> AsyncGenerator[AgentEvent]:
        conv.add({"role": "user", "content": text})
        partial: list[str] = []
        replied = False
        photo_retried = False
        try:
            for _ in range(self.max_tool_rounds):
                partial = []
                replied = False
                # Photos refused earlier in this turn mean look is no longer offered
                if conv.images_refused:
                    hidden = hidden | {LOOK_TOOL}
                tools = conv.registry.openai_tools(hidden)
                await self.compact_history(conv, tools)
                system = {"role": "system", "content": conv.system_prompt()}
                completion: Completion | None = None
                while True:
                    if recorder is not None:
                        history = replace_photos(conv.history, PHOTO_PLACEHOLDER)
                        recorder.round(conv.prompt_parts(), history, tools)
                    stream = self.llm.stream([system, *conv.history], tools)
                    try:
                        async for item in stream:
                            if isinstance(item, TextDelta):
                                partial.append(item.text)
                                yield ReplyDelta(item.text)
                            else:
                                completion = item
                        break
                    except Exception as exc:
                        rejection = photo_rejection(exc)
                        if (
                            rejection is not None
                            and not photo_retried
                            and not partial
                            and any(is_photo_message(m) for m in conv.history)
                        ):
                            photo_retried = True
                            note, refused = rejection
                            conv.replace_history(replace_photos(conv.history, note), conv.note)
                            if refused:
                                conv.images_refused = True
                                hidden = hidden | {LOOK_TOOL}
                                tools = conv.registry.openai_tools(hidden)
                            continue
                        message = str(exc) or type(exc).__name__
                        if partial:
                            conv.add({"role": "assistant", "content": "".join(partial)})
                            replied = True
                        if recorder is not None:
                            if partial:
                                recorder.reply("".join(partial))
                            recorder.error(message)
                        yield TurnError(message)
                        return
                    finally:
                        await close_stream(stream)
                if completion is None:
                    if recorder is not None:
                        recorder.error(NO_COMPLETION)
                    yield TurnError(NO_COMPLETION)
                    return

                conv.add(assistant_message(completion))
                replied = True
                if not completion.tool_calls:
                    if recorder is not None:
                        recorder.reply(completion.text)
                    yield TurnDone()
                    return
                for call in completion.tool_calls:
                    yield ToolStarted(call.name)
                    started = time.monotonic()
                    if call.name in hidden:
                        result = f"Error: {call.name} is not available right now."
                    else:
                        result = await conv.registry.call(call.name, call.arguments)
                    ok = not result.startswith("Error:")
                    if recorder is not None:
                        duration_ms = round((time.monotonic() - started) * 1000)
                        recorder.tool_call(call.name, call.arguments, result, duration_ms, ok)
                    conv.add({"role": "tool", "tool_call_id": call.id, "content": result})
                    yield ToolFinished(call.name, ok=ok)
                photo_message = photos() if photos is not None else None
                if photo_message is not None:
                    conv.add(photo_message)

            partial = []
            conv.add({"role": "assistant", "content": TOO_MANY_STEPS})
            if recorder is not None:
                recorder.reply(TOO_MANY_STEPS)
            yield ReplyDelta(TOO_MANY_STEPS)
            yield TurnDone()
        finally:
            if partial and not replied:
                conv.add({"role": "assistant", "content": "".join(partial)})
                if recorder is not None:
                    recorder.reply("".join(partial))
            fill_missing_tool_results(conv)
            if any(is_photo_message(m) for m in conv.history):
                conv.replace_history(replace_photos(conv.history, PHOTO_PLACEHOLDER), conv.note)
            if recorder is not None:
                recorder.done()
