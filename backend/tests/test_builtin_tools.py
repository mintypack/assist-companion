from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from companion.builtin_tools import datetime_tool, memory_tools, tool_search_tool
from companion.memory import MemoryStore
from companion.registry import ToolRegistry, ToolSpec


async def noop(arguments: dict[str, Any]) -> str:
    return "ok"


def fake_spec(name: str, description: str) -> ToolSpec:
    return ToolSpec(name, description, {"type": "object", "properties": {}}, noop, "test")


@pytest.mark.anyio
async def test_get_datetime_format():
    t = datetime_tool(
        ZoneInfo("Europe/Paris"), now=lambda: datetime(2026, 11, 27, 13, 5, tzinfo=UTC)
    )
    assert await t.handler({}) == "2026-11-27 14:05, Friday (Europe/Paris)"


@pytest.mark.anyio
async def test_get_datetime_default_now():
    t = datetime_tool(ZoneInfo("UTC"))
    assert (await t.handler({})).endswith("(UTC)")


@pytest.mark.anyio
async def test_tool_search_loads_and_select():
    r = ToolRegistry(
        [fake_spec("cal__list_events", "List calendar events"), fake_spec("ha__x", "X")],
        loaded=set(),
    )
    ts = tool_search_tool(r)
    r.register(ts, loaded=True)
    out = await ts.handler({"query": "calendar"})
    assert out.startswith("Loaded: cal__list_events")
    assert "List calendar events" in out
    assert (await ts.handler({"query": "select:ha__x"})).startswith("Loaded: ha__x")
    assert (await ts.handler({"query": "zzz"})).startswith("No matching tools")


@pytest.mark.anyio
async def test_tool_search_select_reports_unknown_and_loaded():
    r = ToolRegistry([fake_spec("a", "A"), fake_spec("b", "B")], loaded={"b"})
    ts = tool_search_tool(r)
    out = await ts.handler({"query": "select: a , nope, b"})
    assert (
        out.splitlines()[0]
        == "Loaded: a. They are now available to call. Not found: nope. Already loaded: b."
    )


@pytest.mark.anyio
async def test_tool_search_nothing_new_falls_through():
    r = ToolRegistry([fake_spec("a", "A")], loaded={"a"})
    ts = tool_search_tool(r)
    assert (await ts.handler({"query": "select:a"})) == "Already loaded: a."
    assert (await ts.handler({"query": "select:a,nope"})) == "Not found: nope. Already loaded: a."
    assert (await ts.handler({"query": "select:nope"})) == "No matching tools. Available: none"


@pytest.mark.anyio
async def test_tool_search_lists_available():
    r = ToolRegistry([fake_spec("a", "A"), fake_spec("b", "B")], loaded=set())
    ts = tool_search_tool(r)
    assert await ts.handler({"query": "zzz"}) == "No matching tools. Available: a, b"


@pytest.mark.anyio
async def test_tool_search_missing_query():
    ts = tool_search_tool(ToolRegistry([], loaded=set()))
    assert await ts.handler({}) == "Error: missing argument 'query'"
    assert await ts.handler({"query": ""}) == "Error: missing argument 'query'"


def tools_by_name(store: MemoryStore) -> dict[str, ToolSpec]:
    return {t.name: t for t in memory_tools(store)}


@pytest.mark.anyio
async def test_memory_tools_roundtrip(tmp_path):
    store = MemoryStore(tmp_path, 1500, 2500)
    tools = tools_by_name(store)
    assert set(tools) == {"memory_add", "memory_replace", "memory_remove"}
    assert await tools["memory_add"].handler({"file": "user", "text": "likes tea"}) == "Saved."
    assert (
        await tools["memory_replace"].handler({"file": "user", "old": "tea", "new": "coffee"})
        == "Replaced."
    )
    assert await tools["memory_remove"].handler({"file": "user", "old": "coffee"}) == "Removed."
    assert store.snapshot().user == ""


@pytest.mark.anyio
async def test_memory_tools_validate_arguments(tmp_path):
    tools = tools_by_name(MemoryStore(tmp_path, 1500, 2500))
    add = tools["memory_add"].handler
    assert await add({"file": "user"}) == "Error: missing argument 'text'"
    assert await add({"file": "user", "text": 3}) == "Error: missing argument 'text'"
    assert await add({"text": "x"}) == "Error: missing argument 'file'"
    assert await add({"file": "other", "text": "x"}) == "Error: file must be 'user' or 'memory'"
    replace = tools["memory_replace"].handler
    assert await replace({"file": "user", "old": "a"}) == "Error: missing argument 'new'"


def test_memory_tool_schema(tmp_path):
    tools = tools_by_name(MemoryStore(tmp_path, 1500, 2500))
    add = tools["memory_add"]
    assert add.parameters["properties"]["file"]["enum"] == ["user", "memory"]
    assert add.parameters["required"] == ["file", "text"]
    assert "next session" in add.description
