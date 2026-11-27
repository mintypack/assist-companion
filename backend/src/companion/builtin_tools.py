from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

from companion.memory import MemoryFile, MemoryStore
from companion.registry import ToolRegistry, ToolSpec

FILE_ERROR = "Error: file must be 'user' or 'memory'"
SELECT_PREFIX = "select:"

FILE_PARAMETER = {
    "type": "string",
    "enum": ["user", "memory"],
    "description": (
        "'user' holds lasting facts about the owner. 'memory' holds the assistant's own notes."
    ),
}
CHANGE_NOTE = "Changes appear in the system prompt from the next session."


def missing(name: str) -> str:
    return f"Error: missing argument '{name}'"


def read_arguments(arguments: dict[str, Any], names: list[str]) -> dict[str, str] | str:
    values: dict[str, str] = {}
    for name in names:
        value = arguments.get(name)
        if not isinstance(value, str):
            return missing(name)
        values[name] = value
    return values


def memory_tools(store: MemoryStore) -> list[ToolSpec]:
    def parse(arguments: dict[str, Any], names: list[str]) -> dict[str, str] | str:
        values = read_arguments(arguments, ["file", *names])
        if isinstance(values, str):
            return values
        if values["file"] not in ("user", "memory"):
            return FILE_ERROR
        return values

    async def add(arguments: dict[str, Any]) -> str:
        values = parse(arguments, ["text"])
        if isinstance(values, str):
            return values
        return store.add(cast(MemoryFile, values["file"]), values["text"])

    async def replace(arguments: dict[str, Any]) -> str:
        values = parse(arguments, ["old", "new"])
        if isinstance(values, str):
            return values
        return store.replace(cast(MemoryFile, values["file"]), values["old"], values["new"])

    async def remove(arguments: dict[str, Any]) -> str:
        values = parse(arguments, ["old"])
        if isinstance(values, str):
            return values
        return store.remove(cast(MemoryFile, values["file"]), values["old"])

    def schema(properties: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"file": FILE_PARAMETER, **properties},
            "required": ["file", *properties],
        }

    entry_text = {"type": "string", "description": "Entry text, one short fact."}
    old_text = {
        "type": "string",
        "description": "Part of the existing entry's text. Must match exactly one entry.",
    }
    return [
        ToolSpec(
            name="memory_add",
            description=f"Save a new entry to a memory file. {CHANGE_NOTE}",
            parameters=schema({"text": entry_text}),
            handler=add,
            source="builtin",
        ),
        ToolSpec(
            name="memory_replace",
            description=f"Replace an existing memory entry with new text. {CHANGE_NOTE}",
            parameters=schema({"old": old_text, "new": entry_text}),
            handler=replace,
            source="builtin",
        ),
        ToolSpec(
            name="memory_remove",
            description=f"Delete an existing memory entry. {CHANGE_NOTE}",
            parameters=schema({"old": old_text}),
            handler=remove,
            source="builtin",
        ),
    ]


def utc_now() -> datetime:
    return datetime.now(UTC)


def datetime_tool(tz: ZoneInfo, now: Callable[[], datetime] = utc_now) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> str:
        local = now().astimezone(tz)
        return f"{local:%Y-%m-%d %H:%M}, {local:%A} ({tz.key})"

    return ToolSpec(
        name="get_datetime",
        description="Get the current date, time and weekday in the owner's time zone.",
        parameters={"type": "object", "properties": {}},
        handler=handler,
        source="builtin",
    )


def tool_search_tool(registry: ToolRegistry) -> ToolSpec:
    async def handler(arguments: dict[str, Any]) -> str:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return missing("query")
        query = query.strip()
        notes = ""
        already: list[str] = []
        if query.startswith(SELECT_PREFIX):
            requested = [n.strip() for n in query[len(SELECT_PREFIX) :].split(",") if n.strip()]
            deferred = {spec.name for spec in registry.deferred_specs()}
            loaded_names = registry.load([n for n in requested if n in deferred])
            loaded = {spec.name for spec in registry.loaded_specs()}
            unknown = [n for n in requested if n not in deferred and n not in loaded]
            already = [n for n in requested if n in loaded and n not in loaded_names]
            if unknown:
                notes += f" Not found: {', '.join(unknown)}."
            if already:
                notes += f" Already loaded: {', '.join(already)}."
        else:
            loaded_names = registry.load([spec.name for spec in registry.search(query)])
        if not loaded_names and already:
            return notes.strip()
        if not loaded_names:
            available = ", ".join(spec.name for spec in registry.deferred_specs()) or "none"
            return f"No matching tools. Available: {available}"
        descriptions = {spec.name: spec.description for spec in registry.loaded_specs()}
        lines = [f"Loaded: {', '.join(loaded_names)}. They are now available to call.{notes}"]
        lines.extend(f"{name}: {descriptions[name]}" for name in loaded_names)
        return "\n".join(lines)

    return ToolSpec(
        name="tool_search",
        description=(
            "Load tools that are listed as deferred. Pass keywords to search, "
            "or 'select:name1,name2' to load exact names."
        ),
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Keywords or select:names"}},
            "required": ["query"],
        },
        handler=handler,
        source="builtin",
    )
