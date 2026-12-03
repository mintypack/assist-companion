import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from companion.registry import ToolSpec
from companion.sessions import SessionHit, SessionStore

MISSING = "Error: give a query, a date range, or both"
NO_MATCH = "No past conversations matched."
WORD = re.compile(r"\w+")
MIN_WORD_CHARS = 2
SPEAKERS = {"user": "Owner said", "assistant": "You said"}


def query_words(query: object) -> list[str]:
    if not isinstance(query, str):
        return []
    return [w for w in WORD.findall(query.lower()) if len(w) >= MIN_WORD_CHARS]


def parse_day(arguments: dict[str, Any], name: str) -> date | str | None:
    """Return the argument as a date, None when absent, or an error message."""
    value = arguments.get(name)
    if value is None or value == "":
        return None
    error = f"Error: '{name}' must be a date like 2026-12-03"
    if not isinstance(value, str):
        return error
    try:
        return date.fromisoformat(value)
    except ValueError:
        return error


def format_hit(hit: SessionHit, tz: ZoneInfo) -> str:
    lines = [
        f"{hit.started.astimezone(tz):%a %Y-%m-%d %H:%M}",
        f"Summary: {hit.summary or 'no summary yet'}",
    ]
    if hit.excerpt is not None and hit.role in SPEAKERS:
        lines.append(f'{SPEAKERS[hit.role]}: "{hit.excerpt}"')
    return "\n".join(lines)


def session_search_tool(store: SessionStore, tz: ZoneInfo, exclude: str | None) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> str:
        words = query_words(arguments.get("query"))
        first = parse_day(arguments, "from")
        last = parse_day(arguments, "to")
        if isinstance(first, str):
            return first
        if isinstance(last, str):
            return last
        if not words and first is None and last is None:
            return MISSING
        if first is not None and last is not None and first > last:
            return "Error: 'from' is after 'to'"
        start = datetime.combine(first, time(), tz) if first is not None else None
        end = datetime.combine(last + timedelta(days=1), time(), tz) if last is not None else None
        hits = store.search(words, start, end, exclude)
        if not hits:
            return NO_MATCH
        return "\n\n".join(format_hit(hit, tz) for hit in hits)

    day = {"type": "string", "description": "Local date YYYY-MM-DD, inclusive."}
    return ToolSpec(
        name="session_search",
        description=(
            "Search past conversations older than the recent ones in the system prompt. "
            "Give keywords, a date range, or both. Returns up to 5 conversations with "
            "their date, summary and a short excerpt."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords to look for, such as garage door.",
                },
                "from": day,
                "to": day,
            },
        },
        handler=handler,
        source="builtin",
    )
