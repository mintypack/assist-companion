import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

Summarize = Callable[[list[dict[str, Any]], str], Awaitable[str]]

TOOL_RESULT_KEEP = 300
KEEP_FULL_TURNS = 2
TARGET_RATIO = 0.6


def estimate_tokens(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False)) // 4 + 1


def split_turns(history: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group messages into turns; a turn starts at a user message.

    Messages before the first user message belong to the first turn.
    """
    turns: list[list[dict[str, Any]]] = []
    for message in history:
        if message.get("role") == "user" and turns and _has_user(turns[-1]):
            turns.append([])
        if not turns:
            turns.append([])
        turns[-1].append(message)
    return turns


def _has_user(turn: list[dict[str, Any]]) -> bool:
    return any(m.get("role") == "user" for m in turn)


def _shorten(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if (
        message.get("role") == "tool"
        and isinstance(content, str)
        and len(content) > TOOL_RESULT_KEEP
    ):
        return {**message, "content": content[:TOOL_RESULT_KEEP] + " [shortened]"}
    return message


async def compact(
    history: list[dict[str, Any]],
    fixed_tokens: int,
    budget: int,
    note: str,
    summarize: Summarize,
) -> tuple[list[dict[str, Any]], str]:
    if fixed_tokens + estimate_tokens(history) <= budget:
        return list(history), note

    turns = split_turns(history)
    cutoff = max(len(turns) - KEEP_FULL_TURNS, 0)
    shortened = [[_shorten(m) for m in t] if i < cutoff else list(t) for i, t in enumerate(turns)]
    flat = [m for t in shortened for m in t]
    if fixed_tokens + estimate_tokens(flat) <= budget:
        return flat, note

    if len(shortened) < 2:
        return flat, note

    target = TARGET_RATIO * budget - fixed_tokens
    moved = 0
    while moved < len(shortened) - 1:
        rest = [m for t in shortened[moved:] for m in t]
        if target > 0 and estimate_tokens(rest) <= target:
            break
        moved += 1

    old = [m for t in shortened[:moved] for m in t]
    rest = [m for t in shortened[moved:] for m in t]
    try:
        new_note = await summarize(old, note)
    except Exception:
        logger.warning("Context summarization failed; keeping full history", exc_info=True)
        return flat, note
    return rest, new_note
