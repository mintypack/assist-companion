import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeLLM

from companion.character import Character
from companion.config import Config, LLMConfig, McpServerConfig, SessionConfig
from companion.look import PHOTO_PLACEHOLDER
from companion.mcp_manager import McpTool, ServerStatus, ToolInfo
from companion.media import MediaService
from companion.memory import MemoryStore
from companion.message_time import strip_stamp
from companion.quiet import QuietStore
from companion.reminders import ReminderStore
from companion.scheduler import is_reminder_note
from companion.session_manager import SUMMARY_FAILED, SessionManager, transcript_text
from companion.sessions import SessionStore, Summary
from companion.tool_usage import ToolUsage

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
SCHEMA = {"type": "object", "properties": {}}


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class StubMcp:
    def __init__(self, tools: list[McpTool], disabled: list[McpTool] | None = None) -> None:
        self._tools = tools
        self._disabled = disabled or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def tools(self) -> list[McpTool]:
        return list(self._tools)

    def status(self) -> list[ServerStatus]:
        infos: dict[str, list[ToolInfo]] = {}
        for t in self._tools:
            infos.setdefault(t.server, []).append(
                ToolInfo(t.name, t.exposed_name, t.description, False)
            )
        for t in self._disabled:
            infos.setdefault(t.server, []).append(
                ToolInfo(t.name, t.exposed_name, t.description, True)
            )
        return [
            ServerStatus(name, "http", "connected", None, "none", tools)
            for name, tools in infos.items()
        ]

    async def call(self, exposed_name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((exposed_name, arguments))
        return "ok"


def tool(server: str, name: str) -> McpTool:
    return McpTool(server, name, f"{server}__{name}", f"The {name} tool.", SCHEMA)


def server(always: list[str] | None) -> McpServerConfig:
    return McpServerConfig(type="http", url="http://mcp.test", always=always)


def manager(
    tmp_path: Path,
    llm: FakeLLM,
    mcp: StubMcp | None = None,
    servers: dict[str, McpServerConfig] | None = None,
    clock: Clock | None = None,
    summary_timeout: float = 30,
    reminders: ReminderStore | None = None,
    media: MediaService | None = None,
    quiet: QuietStore | None = None,
    timezone: str = "UTC",
    retention_days: int = 180,
    user_max_chars: int = 1500,
) -> SessionManager:
    data = tmp_path / "data"
    config = Config(
        llm=LLMConfig(base_url="http://llm.test", model="m"),
        mcpServers=servers if servers is not None else {"ha": server(None)},
        timezone=timezone,
        session=SessionConfig(retention_days=retention_days),
    )
    return SessionManager(
        config=config,
        llm=llm,
        character=Character(id="test", name="Test", persona="You are Test."),
        mcp=mcp or StubMcp([tool("ha", "on")]),
        store=SessionStore(data / "sessions"),
        usage=ToolUsage(data / "tool_usage.json"),
        memory=MemoryStore(data / "memory", user_max_chars=user_max_chars, memory_max_chars=2500),
        clock=clock or Clock(NOW),
        summary_timeout=summary_timeout,
        reminders=reminders,
        media=media,
        quiet=quiet,
    )


def summaries(m: SessionManager) -> list[str]:
    return [s.text for s in m.store.summaries_since(NOW - timedelta(days=1))]


@pytest.mark.anyio
async def test_idle_session_ends_with_summary_and_usage(tmp_path):
    t = Clock(NOW)
    m = manager(tmp_path, FakeLLM([], summary="Asked about lights."), clock=t)
    s = m.current()
    s.add({"role": "user", "content": "lights?"})
    await s.registry.call("ha__on", "{}")
    t.advance(minutes=24)
    assert await m.end_if_idle() is False
    t.advance(minutes=2)
    assert await m.end_if_idle() is True
    assert summaries(m) == ["Asked about lights."]
    assert m.usage.counts(10) == {"ha__on": 1}
    assert m.current() is not s


@pytest.mark.anyio
async def test_empty_session_not_summarized(tmp_path):
    llm = FakeLLM([])
    m = manager(tmp_path, llm)
    m.current()
    await m.end_current()
    assert m.store.summaries_since(NOW - timedelta(days=1)) == []
    assert llm.complete_calls == []
    assert m.usage.counts(10) == {}


@pytest.mark.anyio
async def test_end_current_without_session_is_noop(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    await m.end_current()
    assert await m.end_if_idle() is False


@pytest.mark.anyio
async def test_new_session_prompt_has_recent_summaries_and_fixed_memory(tmp_path):
    m = manager(tmp_path, FakeLLM([], summary="Added milk to list."))
    s = m.current()
    s.add({"role": "user", "content": "add milk"})
    await m.end_current()
    s2 = m.current()
    assert "Added milk to list." in s2.system_prompt()
    m.memory.add("user", "has a cat")
    assert "has a cat" not in s2.system_prompt()


def test_loaded_set_always_all_promoted(tmp_path):
    m = manager(
        tmp_path,
        FakeLLM([]),
        mcp=StubMcp(
            [tool("ha", "on"), tool("ha", "off"), tool("cal", "list"), tool("web", "search")]
        ),
        servers={
            "ha": server(["on"]),
            "cal": server(None),
            "web": server([]),
        },
    )
    for i in range(3):
        m.usage.record_session(f"s{i}", NOW, {"web__search"})
    s = m.current()
    loaded = {spec.name for spec in s.registry.loaded_specs()}
    assert loaded == {
        "tool_search",
        "memory_add",
        "memory_replace",
        "memory_remove",
        "get_datetime",
        "show_card",
        "session_search",
        "ha__on",
        "cal__list",
        "web__search",
    }
    assert [spec.name for spec in s.registry.deferred_specs()] == ["ha__off"]
    assert "ha__off" in s.system_prompt()
    mcp_states = [
        (e["name"], e["server"], e["state"], e["uses"])
        for e in m.tool_states()
        if e["server"] != "built-in"
    ]
    assert mcp_states == [
        ("ha__on", "ha", "always", 0),
        ("ha__off", "ha", "deferred", 0),
        ("cal__list", "cal", "all", 0),
        ("web__search", "web", "promoted", 3),
    ]


def test_reminder_tools_are_always_loaded_when_store_given(tmp_path):
    store = ReminderStore(tmp_path / "reminders.json", ZoneInfo("UTC"))
    m = manager(tmp_path, FakeLLM([]), reminders=store)
    states = {e["name"]: e["state"] for e in m.tool_states()}
    names = ("create", "list", "done", "cancel", "snooze")
    assert all(states[f"reminder_{n}"] == "always" for n in names)
    registered = {spec.name for spec in m.current().registry.loaded_specs()}
    assert "reminder_create" in registered
    plain = {e["name"] for e in manager(tmp_path, FakeLLM([])).tool_states()}
    assert "reminder_create" not in plain


def test_quiet_tools_are_loaded_when_store_given(tmp_path):
    store = QuietStore(tmp_path / "quiet.json", ZoneInfo("UTC"))
    m = manager(tmp_path, FakeLLM([]), quiet=store)
    registered = {spec.name for spec in m.current().registry.loaded_specs()}
    assert {"quiet_on", "quiet_off", "quiet_status"} <= registered
    plain = {e["name"] for e in manager(tmp_path, FakeLLM([])).tool_states()}
    assert "quiet_on" not in plain


def test_tool_states_include_builtins_and_disabled(tmp_path):
    m = manager(
        tmp_path,
        FakeLLM([]),
        mcp=StubMcp([tool("ha", "on")], disabled=[tool("ha", "off")]),
    )
    entries = {e["name"]: e for e in m.tool_states()}
    for name in (
        "memory_add",
        "memory_replace",
        "memory_remove",
        "get_datetime",
        "tool_search",
        "show_card",
        "session_search",
    ):
        assert entries[name]["server"] == "built-in"
        assert entries[name]["state"] == "always"
        assert entries[name]["description"]
    assert entries["ha__on"]["state"] == "all"
    assert entries["ha__off"]["state"] == "disabled"
    assert entries["ha__off"]["description"] == "The off tool."
    registered = {spec.name for spec in m.current().registry.loaded_specs()}
    registered |= {spec.name for spec in m.current().registry.deferred_specs()}
    assert "ha__on" in registered and "ha__off" not in registered


@pytest.mark.anyio
async def test_session_search_is_loaded_and_skips_current(tmp_path):
    m = manager(tmp_path, FakeLLM([], summary="Garage door fixed."))
    first = m.current()
    first.add({"role": "user", "content": "the garage door is fixed"})
    await m.end_current()
    s = m.current()
    s.add({"role": "user", "content": "what about the garage?"})
    assert "session_search" in {spec.name for spec in s.registry.loaded_specs()}
    out = await s.registry.call("session_search", '{"query": "garage"}')
    assert "Summary: Garage door fixed." in out
    assert "what about the garage" not in out


def test_promoted_total_is_capped_across_servers(tmp_path):
    m = manager(
        tmp_path,
        FakeLLM([]),
        mcp=StubMcp([tool("a", "x"), tool("b", "y")]),
        servers={"a": server([]), "b": server([])},
    )
    m.config.tool_loading.promote_max_tools = 1
    for i in range(3):
        m.usage.record_session(f"s{i}", NOW, {"a__x", "b__y"})
    m.usage.record_session("s3", NOW, {"b__y"})
    states = {e["name"]: e["state"] for e in m.tool_states() if e["server"] != "built-in"}
    assert states == {"a__x": "deferred", "b__y": "promoted"}


@pytest.mark.anyio
async def test_session_add_writes_transcript_and_replace_keeps_it(tmp_path):
    t = Clock(NOW)
    m = manager(tmp_path, FakeLLM([]), clock=t)
    s = m.current()
    t.advance(minutes=5)
    s.add({"role": "user", "content": "hello"})
    assert s.last_active == NOW + timedelta(minutes=5)
    assert s.has_user_turns()
    s.replace_history([], "the owner said hello")
    assert s.history == []
    assert "the owner said hello" in s.system_prompt()
    assert m.store.read(s.id) == [{"role": "user", "content": "Sent Fri 2026-11-27 12:05\nhello"}]


@pytest.mark.anyio
async def test_mcp_tool_handler_calls_manager(tmp_path):
    mcp = StubMcp([tool("ha", "on")])
    m = manager(tmp_path, FakeLLM([]), mcp=mcp)
    assert await m.current().registry.call("ha__on", '{"entity": "lamp"}') == "ok"
    assert mcp.calls == [("ha__on", {"entity": "lamp"})]


@pytest.mark.anyio
async def test_summary_prompt_shows_tool_calls_and_is_one_line(tmp_path):
    llm = FakeLLM([], summary="Turned on\n  the lamp.\n")
    m = manager(tmp_path, llm)
    s = m.current()
    s.add({"role": "user", "content": "lamp on"})
    call = {"id": "c1", "type": "function", "function": {"name": "lamp_on", "arguments": "{}"}}
    s.add({"role": "assistant", "content": None, "tool_calls": [call]})
    s.add({"role": "tool", "tool_call_id": "c1", "content": "ok"})
    s.add({"role": "assistant", "content": "Done."})
    await m.end_current()
    [messages] = llm.complete_calls
    assert messages[0]["role"] == "system"
    assert messages[1]["content"] == (
        "user: Sent Fri 2026-11-27 12:00\nlamp on\n"
        "assistant called lamp_on {}\ntool result: ok\nassistant: Done."
    )
    assert summaries(m) == ["Turned on the lamp."]


@pytest.mark.anyio
async def test_failed_summary_is_stored_and_session_closed(tmp_path):
    m = manager(tmp_path, FakeLLM([], summary=RuntimeError("down")))
    s = m.current()
    s.add({"role": "user", "content": "hi"})
    await m.end_current()
    assert summaries(m) == [SUMMARY_FAILED]
    assert m.store.unsummarized() == []
    assert m.current() is not s


class HangingSummaryLLM(FakeLLM):
    async def complete(self, messages: list[dict[str, Any]]) -> str:
        self.complete_calls.append(messages)
        await asyncio.sleep(30)
        return "late"


@pytest.mark.anyio
async def test_hanging_summary_times_out(tmp_path):
    m = manager(tmp_path, HangingSummaryLLM([]), summary_timeout=0.05)
    s = m.current()
    s.add({"role": "user", "content": "hi"})
    async with asyncio.timeout(5):
        await m.end_current()
    assert summaries(m) == [SUMMARY_FAILED]


@pytest.mark.anyio
async def test_end_errors_are_logged_not_raised(tmp_path, caplog):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    s.add({"role": "user", "content": "hi"})
    (tmp_path / "data" / "tool_usage.json").mkdir()
    await m.end_current()
    assert "Failed to end session" in caplog.text
    assert m.current() is not s


@pytest.mark.anyio
async def test_recover_summarizes_orphaned_transcripts(tmp_path):
    store = SessionStore(tmp_path / "data" / "sessions")
    sid = store.new_id(NOW)
    store.append(sid, {"role": "user", "content": "remind me"}, NOW)
    m = manager(tmp_path, FakeLLM([], summary="Asked for a reminder."))
    await m.recover()
    assert store.unsummarized() == []
    assert "Asked for a reminder." in m.current().system_prompt()


@pytest.mark.anyio
async def test_recover_marks_unreadable_transcript_without_llm(tmp_path):
    sessions = tmp_path / "data" / "sessions"
    sessions.mkdir(parents=True)
    path = sessions / "2026-11-27-0000abcd.jsonl"
    path.write_text("not json\n", encoding="utf-8")
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    llm = FakeLLM([])
    m = manager(tmp_path, llm)
    await m.recover()
    [summary] = m.store.summaries_since(NOW - timedelta(days=1))
    assert (summary.text, summary.started, summary.ended) == ("(empty transcript)", NOW, NOW)
    assert llm.complete_calls == []
    assert m.store.unsummarized() == []


@pytest.mark.anyio
async def test_idle_watch_ends_idle_session(tmp_path):
    t = Clock(NOW)
    m = manager(tmp_path, FakeLLM([], summary="Chatted."), clock=t)
    s = m.current()
    s.add({"role": "user", "content": "hi"})
    t.advance(minutes=30)
    watch = asyncio.create_task(m.run_idle_watch(interval_s=0.001))
    for _ in range(100):
        if summaries(m):
            break
        await asyncio.sleep(0.005)
    watch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watch
    assert summaries(m) == ["Chatted."]


def ended_session(m: SessionManager, days_ago: int) -> str:
    ended = NOW - timedelta(days=days_ago)
    sid = m.store.new_id(ended)
    m.store.append(sid, {"role": "user", "content": "hi"}, ended)
    m.store.add_summary(Summary(sid, ended, ended, "Said hi."))
    return sid


def test_expire_old_uses_retention_days(tmp_path):
    m = manager(tmp_path, FakeLLM([]), retention_days=30)
    old = ended_session(m, 31)
    ended_session(m, 29)
    assert m.expire_old() == [old]


@pytest.mark.anyio
async def test_run_retention_runs_first_and_survives_errors(tmp_path, monkeypatch, caplog):
    m = manager(tmp_path, FakeLLM([]), retention_days=30)
    old = ended_session(m, 31)
    expire = m.store.expire
    calls: list[datetime] = []

    def flaky(before: datetime) -> list[str]:
        calls.append(before)
        if len(calls) == 1:
            raise OSError("disk")
        return expire(before)

    monkeypatch.setattr(m.store, "expire", flaky)
    task = asyncio.create_task(m.run_retention(interval_s=0.001))
    for _ in range(100):
        if len(calls) >= 2:
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(calls) >= 2
    assert not (tmp_path / "data" / "sessions" / f"{old}.jsonl").exists()
    assert "Session retention failed" in caplog.text


def fill_user_memory(tmp_path: Path) -> Path:
    path = tmp_path / "data" / "memory" / "USER.md"
    path.parent.mkdir(parents=True)
    path.write_text("".join(f"- fact number {i} about the owner\n" for i in range(3)))
    return path


@pytest.mark.anyio
async def test_session_end_compacts_full_memory(tmp_path):
    path = fill_user_memory(tmp_path)
    merged = "- the owner has three facts on file"
    m = manager(tmp_path, FakeLLM([], summary=merged), user_max_chars=100)
    m.current().add({"role": "user", "content": "hi"})
    await m.end_current()
    assert summaries(m) == [merged]
    assert path.read_text() == merged + "\n"


@pytest.mark.anyio
async def test_compaction_failure_does_not_lose_summary(tmp_path, monkeypatch, caplog):
    fill_user_memory(tmp_path)
    m = manager(tmp_path, FakeLLM([], summary="Said hi."), user_max_chars=100)

    async def broken(*args: object) -> list[str]:
        raise RuntimeError("compaction broke")

    monkeypatch.setattr("companion.session_manager.compact_memory", broken)
    m.current().add({"role": "user", "content": "hi"})
    await m.end_current()
    assert summaries(m) == ["Said hi."]
    assert "Memory compaction failed" in caplog.text


@pytest.mark.anyio
async def test_end_without_compaction_leaves_full_memory(tmp_path):
    path = fill_user_memory(tmp_path)
    before = path.read_text()
    m = manager(tmp_path, FakeLLM([], summary="Said hi."), user_max_chars=100)
    m.current().add({"role": "user", "content": "hi"})
    await m.end_current(compact=False)
    assert summaries(m) == ["Said hi."]
    assert path.read_text() == before


def orphan(tmp_path: Path, messages: list[dict[str, Any]]) -> str:
    store = SessionStore(tmp_path / "data" / "sessions")
    sid = store.new_id(NOW)
    for message in messages:
        store.append(sid, message, NOW)
    return sid


@pytest.mark.anyio
async def test_failed_recovery_summary_is_retried_on_next_start(tmp_path):
    sid = orphan(tmp_path, [{"role": "user", "content": "remind me"}])
    failing = manager(tmp_path, FakeLLM([], summary=RuntimeError("down")))
    await failing.recover()
    assert failing.store.unsummarized() == [sid]
    assert failing.usage.counts(10) == {}
    hanging = manager(tmp_path, HangingSummaryLLM([]), summary_timeout=0.05)
    await hanging.recover()
    assert hanging.store.unsummarized() == [sid]
    working = manager(tmp_path, FakeLLM([], summary="Asked for a reminder."))
    await working.recover()
    assert working.store.unsummarized() == []
    assert summaries(working) == ["Asked for a reminder."]


@pytest.mark.anyio
async def test_recover_stops_at_first_failed_summary(tmp_path):
    first = orphan(tmp_path, [{"role": "user", "content": "one"}])
    second = orphan(tmp_path, [{"role": "user", "content": "two"}])
    llm = HangingSummaryLLM([])
    m = manager(tmp_path, llm, summary_timeout=0.05)
    await m.recover()
    assert len(llm.complete_calls) == 1
    assert sorted(m.store.unsummarized()) == sorted([first, second])


@pytest.mark.anyio
async def test_recover_records_tool_usage(tmp_path):
    call = {"id": "c1", "type": "function", "function": {"name": "ha__on", "arguments": "{}"}}
    orphan(
        tmp_path,
        [
            {"role": "user", "content": "lamp on"},
            {"role": "assistant", "content": None, "tool_calls": [call, {"bad": 1}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "assistant", "content": "Done."},
        ],
    )
    m = manager(tmp_path, FakeLLM([], summary="Lamp on."))
    await m.recover()
    usage = ToolUsage(tmp_path / "data" / "tool_usage.json")
    assert usage.counts(10) == {"ha__on": 1}
    assert m.store.unsummarized() == []


def test_transcript_text_includes_tool_calls_and_results():
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "remember that I like black coffee"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "memory_add",
                        "arguments": '{"text": "Likes black coffee."}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "Saved."},
        {"role": "assistant", "content": "Got it."},
    ]
    assert transcript_text(messages).splitlines() == [
        "user: remember that I like black coffee",
        'assistant called memory_add {"text": "Likes black coffee."}',
        "tool result: Saved.",
        "assistant: Got it.",
    ]


def test_transcript_text_shortens_long_tool_output():
    messages: list[dict[str, Any]] = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "a" * 500}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "b" * 500},
    ]
    call, result = transcript_text(messages).splitlines()
    assert call == "assistant called f " + "a" * 200 + "..."
    assert result == "tool result: " + "b" * 200 + "..."


def test_disabled_tool_is_never_promoted(tmp_path):
    m = manager(
        tmp_path,
        FakeLLM([]),
        mcp=StubMcp([tool("a", "y")], disabled=[tool("a", "x")]),
        servers={"a": server([])},
    )
    m.config.tool_loading.promote_max_tools = 1
    for i in range(4):
        m.usage.record_session(f"s{i}", NOW, {"a__x", "a__y"})
    m.usage.record_session("s4", NOW, {"a__x"})
    states = {e["name"]: e["state"] for e in m.tool_states() if e["server"] != "built-in"}
    assert states == {"a__x": "disabled", "a__y": "promoted"}


def test_reasoning_fields_persist_and_stay_out_of_transcript(tmp_path):
    store = SessionStore(tmp_path)
    sid = store.new_id(datetime(2026, 11, 29, 10, tzinfo=UTC))
    details = [{"type": "reasoning.encrypted", "index": 0, "data": "opaque", "signature": "sig"}]
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "lamp on"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "on", "arguments": "{}"}}
            ],
            "reasoning_details": details,
        },
        {"role": "tool", "tool_call_id": "c1", "content": "Done."},
        {"role": "assistant", "content": "It is on.", "reasoning": "hidden thought"},
    ]
    for message in messages:
        store.append(sid, message, datetime(2026, 11, 29, 10, tzinfo=UTC))
    assert store.read(sid) == messages
    text = transcript_text(store.read(sid))
    assert "opaque" not in text and "sig" not in text and "hidden thought" not in text
    assert text.splitlines() == [
        "user: lamp on",
        "assistant called on {}",
        "tool result: Done.",
        "assistant: It is on.",
    ]


def test_show_card_always_loaded(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    assert "show_card" in {spec.name for spec in m.current().registry.loaded_specs()}
    states = {e["name"]: e["state"] for e in m.tool_states()}
    assert states["show_card"] == "always"


REMINDER_NOTE = '[Reminder due, id r3] "drink water"'
TIMER_NOTE = '[Timer done, id r4] "stove"'
BATCH_NOTE = '[Reminders due]\n- r5: "a"\n- r6: "b"'


def test_reminder_notes_are_not_user_turns(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    for note in (REMINDER_NOTE, TIMER_NOTE, BATCH_NOTE):
        s.add({"role": "user", "content": note})
        s.add({"role": "assistant", "content": "Time for it."})
    assert s.has_user_turns() is False
    s.add({"role": "user", "content": "thanks"})
    assert s.has_user_turns() is True


@pytest.mark.anyio
async def test_reminders_only_session_gets_fixed_summary_without_llm(tmp_path):
    llm = FakeLLM([], summary="Should not be used.")
    m = manager(tmp_path, llm)
    s = m.current()
    s.add({"role": "user", "content": REMINDER_NOTE})
    await s.registry.call("ha__on", "{}")
    s.add({"role": "assistant", "content": "Time to drink water."})
    await m.end_current()
    assert summaries(m) == ["(reminders only)"]
    assert llm.complete_calls == []
    assert m.usage.counts(10) == {"ha__on": 1}
    assert m.store.unsummarized() == []
    prompt = m.current().system_prompt()
    assert "(reminders only)" not in prompt
    assert "Recent conversations" not in prompt


@pytest.mark.anyio
async def test_mixed_session_is_summarized(tmp_path):
    llm = FakeLLM([], summary="Talked after a reminder.")
    m = manager(tmp_path, llm)
    s = m.current()
    s.add({"role": "user", "content": TIMER_NOTE})
    s.add({"role": "user", "content": "ok, what next?"})
    await m.end_current()
    assert summaries(m) == ["Talked after a reminder."]
    assert "Talked after a reminder." in m.current().system_prompt()


@pytest.mark.anyio
async def test_recover_gives_reminders_only_transcript_fixed_summary(tmp_path):
    call = {"id": "c1", "type": "function", "function": {"name": "ha__on", "arguments": "{}"}}
    orphan(
        tmp_path,
        [
            {"role": "user", "content": BATCH_NOTE},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "assistant", "content": "Two things are due."},
        ],
    )
    llm = FakeLLM([], summary="Should not be used.")
    m = manager(tmp_path, llm)
    await m.recover()
    assert summaries(m) == ["(reminders only)"]
    assert llm.complete_calls == []
    assert m.usage.counts(10) == {"ha__on": 1}
    assert m.store.unsummarized() == []
    assert "Recent conversations" not in m.current().system_prompt()


def test_is_reminder_note():
    for note in (REMINDER_NOTE, TIMER_NOTE, BATCH_NOTE):
        assert is_reminder_note(note)
    for other in ("remind me", " [Reminder due", None, ["[Timer done"]):
        assert not is_reminder_note(other)


def test_user_message_is_stamped_in_local_time(tmp_path):
    # 00:15 UTC on Dec 3 is still the evening of Dec 2 in New York
    clock = Clock(datetime(2026, 12, 3, 0, 15, tzinfo=UTC))
    m = manager(tmp_path, FakeLLM([]), clock=clock, timezone="America/New_York")
    s = m.current()
    s.add({"role": "user", "content": "rain tomorrow?"})
    expected = "Sent Wed 2026-12-02 19:15\nrain tomorrow?"
    assert s.history[-1]["content"] == expected
    assert m.store.read(s.id) == [{"role": "user", "content": expected}]


def test_other_roles_are_not_stamped(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    s.add({"role": "assistant", "content": "Hi."})
    s.add({"role": "tool", "tool_call_id": "c1", "content": "ok"})
    assert [message["content"] for message in s.history] == ["Hi.", "ok"]


def test_already_stamped_message_is_not_stamped_again(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    s.add({"role": "user", "content": "Sent Fri 2026-11-27 11:00\nhello"})
    assert s.history[-1]["content"] == "Sent Fri 2026-11-27 11:00\nhello"


def test_non_string_user_content_is_unchanged(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    s.add({"role": "user", "content": None})
    assert s.history[-1]["content"] is None


def test_stamped_note_still_counts_as_note(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    s.add({"role": "user", "content": REMINDER_NOTE})
    assert s.history[-1]["content"].startswith("Sent Fri 2026-11-27 12:00\n")
    assert s.has_reminder_notes() is True
    assert s.has_user_turns() is False


def test_photo_message_not_stored_in_transcript(tmp_path):
    m = manager(tmp_path, FakeLLM([]))
    s = m.current()
    photo = {
        "role": "user",
        "content": [
            {"type": "text", "text": "[Photos from the look tool: front]"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
        ],
    }
    s.add(photo)
    assert s.history[-1] == photo
    assert m.store.read(s.id) == [{"role": "user", "content": PHOTO_PLACEHOLDER}]


@pytest.mark.anyio
async def test_carry_detaches_without_summary(tmp_path):
    llm = FakeLLM([], summary="Should not be used.")
    m = manager(tmp_path, llm)
    s = m.current()
    s.add({"role": "user", "content": "hello"})
    carry = m.carry()
    assert carry is not None
    assert (carry.id, carry.started, carry.user_turns, carry.notes) == (s.id, NOW, True, False)
    assert m.carry() is None
    assert llm.complete_calls == []
    assert summaries(m) == []
    assert m.store.unsummarized() == [s.id]
    assert m.current() is not s


def test_carry_without_open_session_is_none(tmp_path):
    assert manager(tmp_path, FakeLLM([])).carry() is None


def test_adopt_keeps_id_history_and_note(tmp_path):
    first = manager(tmp_path, FakeLLM([]))
    s = first.current()
    s.add({"role": "user", "content": REMINDER_NOTE})
    s.add({"role": "user", "content": "hello"})
    s.add({"role": "assistant", "content": "Hi."})
    s.replace_history(s.history[1:], "the owner said hello")
    s.images_refused = True
    carry = first.carry()
    assert carry is not None
    t = Clock(NOW + timedelta(minutes=3))
    second = manager(tmp_path, FakeLLM([]), mcp=StubMcp([tool("ha", "off")]), clock=t)
    adopted = second.adopt(carry)
    assert second.current() is adopted
    assert (adopted.id, adopted.started, adopted.last_active) == (s.id, NOW, t.now)
    assert adopted.history == s.history and adopted.history is not s.history
    assert adopted.note == "the owner said hello"
    assert "the owner said hello" in adopted.system_prompt()
    assert adopted.images_refused is True
    assert adopted.has_user_turns() and adopted.has_reminder_notes()
    assert [spec.name for spec in adopted.registry.loaded_specs() if spec.source == "ha"] == [
        "ha__off"
    ]


def test_adopted_session_appends_to_same_transcript(tmp_path):
    first = manager(tmp_path, FakeLLM([]))
    s = first.current()
    s.add({"role": "user", "content": "one"})
    carry = first.carry()
    assert carry is not None
    second = manager(tmp_path, FakeLLM([]))
    second.adopt(carry).add({"role": "user", "content": "two"})
    assert [strip_stamp(m["content"]) for m in second.store.read(s.id)] == ["one", "two"]
    assert second.store.unsummarized() == [s.id]


@pytest.mark.anyio
async def test_recover_skips_carried_session(tmp_path):
    first = manager(tmp_path, FakeLLM([]))
    first.current().add({"role": "user", "content": "keep me open"})
    carry = first.carry()
    assert carry is not None
    other = orphan(tmp_path, [{"role": "user", "content": "old"}])
    llm = FakeLLM([], summary="Old talk.")
    second = manager(tmp_path, llm)
    await second.recover(skip=carry.id)
    assert len(llm.complete_calls) == 1
    assert second.store.unsummarized() == [carry.id]
    assert [s.session_id for s in second.store.summaries_since(NOW - timedelta(days=1))] == [other]
