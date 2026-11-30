import asyncio
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import VALID, OAuthMcp, wait_for, write_paths
from fakes import FakeClient, FakeLLM, FakeSynthesizer, Pause

from companion.agent import Agent
from companion.cards import CardBoard
from companion.character import load_character
from companion.config import parse_config
from companion.llm import Completion, TextDelta, ToolCall
from companion.mcp_manager import McpTool, ServerStatus
from companion.memory import MemoryStore
from companion.oauth import OAuthLoginError
from companion.runtime import Runtime, RuntimeHolder, TurnRunner
from companion.session_manager import SessionManager
from companion.sessions import SessionStore
from companion.speech import Synthesizer
from companion.tool_usage import ToolUsage

IDLE = {"type": "state", "state": "idle"}
THINKING = {"type": "state", "state": "thinking"}


class NoMcp:
    def tools(self) -> list[McpTool]:
        return []

    def status(self) -> list[ServerStatus]:
        return []

    async def call(self, exposed_name: str, arguments: dict[str, Any]) -> str:
        return "Error: no tools"


def runner_with(
    tmp_path: Path,
    llm: FakeLLM,
    synthesizer: Synthesizer | None = None,
    clock: Callable[[], float] | None = None,
) -> tuple[TurnRunner, list[dict[str, Any]]]:
    paths = write_paths(tmp_path)
    config = parse_config(VALID)
    character = load_character(paths.characters, config.character)
    board = CardBoard()
    sessions = SessionManager(
        config=config,
        llm=llm,
        character=character,
        mcp=NoMcp(),
        store=SessionStore(paths.data / "sessions"),
        usage=ToolUsage(paths.data / "tool_usage.json"),
        memory=MemoryStore(paths.data / "memory", 1500, 2500),
        cards=board,
    )
    runner = TurnRunner(
        Agent(llm, budget_tokens=24000),
        sessions,
        cards=board,
        emotions=character.emotions,
        synthesizer=synthesizer,
        clock=clock or time.monotonic,
    )
    text_client = FakeClient(stage=False)
    runner.subscribe(text_client)
    return runner, text_client.messages


async def wait_idle(rt: Runtime) -> None:
    assert rt.turns is not None
    client = FakeClient(stage=False)
    msgs = client.messages
    unsubscribe = rt.turns.subscribe(client)
    try:
        await wait_for(lambda: THINKING in msgs and IDLE in msgs[msgs.index(THINKING) :])
    finally:
        unsubscribe()


@pytest.mark.anyio
async def test_submit_broadcasts_and_new_submit_cancels(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("slow"), Pause(gate)], [TextDelta("fast"), Completion("fast", [])]])
    runner, msgs = runner_with(tmp_path, llm)
    await runner.submit("first")
    await wait_for(lambda: {"type": "reply_text", "delta": "slow"} in msgs)
    await runner.submit("second")
    await wait_for(
        lambda: (
            msgs[-1] == {"type": "state", "state": "idle"}
            and {"type": "reply_text", "delta": "fast"} in msgs
        )
    )
    assert msgs.count({"type": "state", "state": "thinking"}) == 2


def ticking_clock(step: float = 0.25) -> Callable[[], float]:
    now = 0.0

    def clock() -> float:
        nonlocal now
        now += step
        return now

    return clock


@pytest.mark.anyio
async def test_device_turn_speaks_and_sends_timing(tmp_path):
    llm = FakeLLM([[TextDelta("[joy] Hello there."), Completion("[joy] Hello there.", [])]])
    synthesizer = FakeSynthesizer()
    runner, text_msgs = runner_with(tmp_path, llm, synthesizer, ticking_clock())
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    kinds = [kind if kind == "bytes" else msg["type"] for kind, msg in device.entries]
    assert kinds == ["state", "reply_text", "segment", "bytes", "segment_end", "timing", "state"]
    segment = device.messages[2]
    assert segment["text"] == "Hello there." and segment["emotion"] == "joy"
    assert segment["audio"] is True and segment["sample_rate"] == 22050
    timing = device.messages[-2]
    assert set(timing) == {"type", "stt_ms", "first_token_ms", "first_audio_ms", "total_ms"}
    assert timing["stt_ms"] is None
    first_token, first_audio, total = (
        timing["first_token_ms"],
        timing["first_audio_ms"],
        timing["total_ms"],
    )
    assert all(isinstance(value, int) for value in (first_token, first_audio, total))
    assert 0 < first_token < first_audio < total
    assert text_msgs == [THINKING, {"type": "reply_text", "delta": " Hello there."}, IDLE]
    assert synthesizer.calls == ["Hello there."]


@pytest.mark.anyio
async def test_device_turn_without_synthesizer_has_captions_only(tmp_path):
    llm = FakeLLM([[TextDelta("Hello there."), Completion("Hello there.", [])]])
    runner, _ = runner_with(tmp_path, llm)
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    assert all(kind == "json" for kind, _ in device.entries)
    [segment] = [msg for msg in device.messages if msg["type"] == "segment"]
    assert segment["audio"] is False
    [timing] = [msg for msg in device.messages if msg["type"] == "timing"]
    assert timing["first_audio_ms"] is None and timing["stt_ms"] is None
    assert isinstance(timing["first_token_ms"], int) and isinstance(timing["total_ms"], int)


@pytest.mark.anyio
async def test_cancelled_device_turn_sends_stop_to_device_only(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)]])
    runner, text_msgs = runner_with(tmp_path, llm, FakeSynthesizer())
    device = FakeClient()
    other_stage = FakeClient()
    runner.subscribe(device)
    runner.subscribe(other_stage)
    await runner.submit("hi", device)
    await wait_for(lambda: {"type": "reply_text", "delta": "Wait"} in device.messages)
    await runner.cancel()
    assert device.messages[-2:] == [{"type": "stop"}, IDLE]
    assert text_msgs == [THINKING, {"type": "reply_text", "delta": "Wait"}, IDLE]
    assert other_stage.messages == [{"type": "reply_text", "delta": "Wait"}]


@pytest.mark.anyio
async def test_device_turn_cancelled_before_it_runs_sends_idle_to_device(tmp_path):
    llm = FakeLLM([])
    runner, text_msgs = runner_with(tmp_path, llm)
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await runner.cancel()
    assert device.messages == [IDLE]
    assert text_msgs == [IDLE]


@pytest.mark.anyio
async def test_runtime_with_invalid_config_has_error(tmp_path):
    paths = write_paths(tmp_path, config_text="llm: {}\n")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.error and "llm" in rt.error and rt.turns is None
    await rt.stop()


@pytest.mark.anyio
async def test_stop_summarizes_open_session(tmp_path):
    paths = write_paths(tmp_path, config_text=VALID)
    llm = FakeLLM([[TextDelta("hi"), Completion("hi", [])]], summary="Said hi.")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: llm)
    assert rt.turns is not None
    await rt.turns.submit("hello")
    await wait_idle(rt)
    await rt.stop()
    assert SessionStore(paths.data / "sessions").unsummarized() == []


@pytest.mark.anyio
async def test_tool_and_error_events_are_broadcast(tmp_path):
    call = ToolCall("c1", "get_datetime", "{}")
    unknown = ToolCall("c2", "nope", "{}")
    llm = FakeLLM([[Completion("", [call, unknown])], [RuntimeError("boom")]])
    runner, msgs = runner_with(tmp_path, llm)
    await runner.submit("time?")
    await wait_for(lambda: IDLE in msgs)
    assert msgs == [
        THINKING,
        {"type": "tool", "name": "get_datetime", "status": "start"},
        {"type": "tool", "name": "get_datetime", "status": "done"},
        {"type": "tool", "name": "nope", "status": "start"},
        {"type": "tool", "name": "nope", "status": "error"},
        {"type": "error", "message": "boom"},
        IDLE,
    ]


@pytest.mark.anyio
async def test_cancel_sends_idle_once(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("a"), Pause(gate)]])
    runner, msgs = runner_with(tmp_path, llm)
    await runner.submit("hi")
    await wait_for(lambda: {"type": "reply_text", "delta": "a"} in msgs)
    await runner.cancel()
    await runner.cancel()
    await asyncio.sleep(0.05)
    assert msgs == [THINKING, {"type": "reply_text", "delta": "a"}, IDLE]


@pytest.mark.anyio
async def test_cancel_during_idle_broadcast_still_delivers_idle(tmp_path):
    llm = FakeLLM([[Completion("one", [])]])
    runner, msgs = runner_with(tmp_path, llm)
    gate = asyncio.Event()
    slow: list[dict[str, Any]] = []

    class SlowClient(FakeClient):
        async def send(self, message: dict[str, Any]) -> None:
            if message == IDLE:
                await gate.wait()
            slow.append(message)

    runner.subscribe(SlowClient(stage=False))
    await runner.submit("a")
    await wait_for(lambda: IDLE in msgs)
    cancelling = asyncio.create_task(runner.cancel())
    await asyncio.sleep(0.02)
    gate.set()
    await cancelling
    assert slow[-1] == IDLE and slow.count(IDLE) == 1


@pytest.mark.anyio
async def test_cancel_right_after_second_submit_cancels(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[Completion("one", [])], [TextDelta("b"), Pause(gate)]])
    runner, msgs = runner_with(tmp_path, llm)
    await runner.submit("a")
    await wait_for(lambda: IDLE in msgs)
    await runner.submit("b")
    await asyncio.wait_for(runner.cancel(), 1)
    assert msgs[-1] == IDLE and msgs.count(IDLE) == 2
    assert not gate.is_set()


@pytest.mark.anyio
async def test_cancel_before_turn_runs_sends_one_idle(tmp_path):
    llm = FakeLLM([[Completion("one", [])]])
    runner, msgs = runner_with(tmp_path, llm)
    await runner.submit("a")
    await wait_for(lambda: IDLE in msgs)
    msgs.clear()
    await runner.submit("b")
    await runner.cancel()
    await runner.cancel()
    await asyncio.sleep(0.02)
    assert msgs == [IDLE]
    assert len(llm.stream_calls) == 1


@pytest.mark.anyio
async def test_failing_client_is_unsubscribed(tmp_path, caplog):
    llm = FakeLLM([[Completion("one", [])], [Completion("two", [])]])
    runner, msgs = runner_with(tmp_path, llm)
    calls = 0

    class BrokenClient(FakeClient):
        async def send(self, message: dict[str, Any]) -> None:
            nonlocal calls
            calls += 1
            raise RuntimeError("socket gone")

    runner.subscribe(BrokenClient(stage=False))
    with caplog.at_level(logging.INFO, logger="companion.runtime"):
        await runner.submit("a")
        await wait_for(lambda: IDLE in msgs)
        msgs.clear()
        await runner.submit("b")
        await wait_for(lambda: IDLE in msgs)
    assert calls == 1
    [record] = [r for r in caplog.records if "socket gone" in r.getMessage()]
    assert record.levelno == logging.INFO and record.exc_info is None
    assert msgs[-1] == IDLE


@pytest.mark.anyio
async def test_unsubscribe_stops_messages(tmp_path):
    llm = FakeLLM([[Completion("one", [])]])
    runner, msgs = runner_with(tmp_path, llm)
    other = FakeClient(stage=False)
    unsubscribe = runner.subscribe(other)
    unsubscribe()
    unsubscribe()
    await runner.submit("a")
    await wait_for(lambda: IDLE in msgs)
    assert other.entries == []


@pytest.mark.anyio
async def test_missing_llm_secret_gives_error(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_KEY", raising=False)
    text = VALID.replace('api_key: ""', "api_key: ${LLM_KEY}")
    paths = write_paths(tmp_path, config_text=text)
    rt = await Runtime.start(paths)
    assert rt.error == "Secret LLM_KEY is not set"
    assert rt.turns is None and rt.sessions is None and rt.mcp is None
    rt.secrets.set("LLM_KEY", "k")
    assert rt.secrets.get("LLM_KEY") == "k"
    await rt.stop()


@pytest.mark.anyio
async def test_default_factory_accepts_empty_api_key(tmp_path):
    rt = await Runtime.start(write_paths(tmp_path))
    try:
        assert rt.error is None and rt.turns is not None
    finally:
        await rt.stop()


@pytest.mark.anyio
async def test_missing_secret_logs_one_line(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("LLM_KEY", raising=False)
    text = VALID.replace('api_key: ""', "api_key: ${LLM_KEY}")
    with caplog.at_level(logging.WARNING, logger="companion.runtime"):
        rt = await Runtime.start(write_paths(tmp_path, config_text=text))
    [record] = [r for r in caplog.records if r.name == "companion.runtime"]
    assert record.levelno == logging.WARNING and record.exc_info is None
    assert "Secret LLM_KEY is not set" in record.getMessage()
    await rt.stop()


@pytest.mark.anyio
async def test_unexpected_start_failure_logs_traceback(tmp_path, monkeypatch, caplog):
    async def broken_recover(self: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("companion.session_manager.SessionManager.recover", broken_recover)
    with caplog.at_level(logging.WARNING, logger="companion.runtime"):
        await Runtime.start(write_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    [record] = [r for r in caplog.records if r.name == "companion.runtime"]
    assert record.levelno == logging.ERROR and record.exc_info is not None


@pytest.mark.anyio
async def test_malformed_secrets_gives_error(tmp_path):
    paths = write_paths(tmp_path)
    (paths.data / "secrets.yaml").write_text("A: [unclosed\n")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.error is not None and "secrets.yaml" in rt.error
    await rt.stop()
    await rt.stop()


@pytest.mark.anyio
async def test_missing_character_gives_error(tmp_path):
    paths = write_paths(tmp_path, config_text=VALID + "character: nobody\n")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.error is not None and "nobody" in rt.error


@pytest.mark.anyio
async def test_failure_after_mcp_start_closes_mcp(tmp_path, monkeypatch):
    closed: list[bool] = []

    async def fake_aclose(self: Any) -> None:
        closed.append(True)

    async def broken_recover(self: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("companion.mcp_manager.McpManager.aclose", fake_aclose)
    monkeypatch.setattr("companion.session_manager.SessionManager.recover", broken_recover)
    rt = await Runtime.start(write_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    assert rt.error is not None and "disk full" in rt.error
    assert rt.mcp is None
    assert closed == [True]


@pytest.mark.anyio
async def test_start_recovers_unsummarized_sessions(tmp_path):
    paths = write_paths(tmp_path)
    store = SessionStore(paths.data / "sessions")
    at = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
    store.append(store.new_id(at), {"role": "user", "content": "old"}, at)
    llm = FakeLLM([], summary="Old talk.")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: llm)
    try:
        assert store.unsummarized() == []
        assert len(llm.complete_calls) == 1
    finally:
        await rt.stop()


@pytest.mark.anyio
async def test_stop_cancels_running_turn_before_ending_session(tmp_path):
    paths = write_paths(tmp_path)
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("partial"), Pause(gate)]], summary="Cut off.")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: llm)
    assert rt.turns is not None
    client = FakeClient(stage=False)
    msgs = client.messages
    rt.turns.subscribe(client)
    await rt.turns.submit("hello")
    await wait_for(lambda: {"type": "reply_text", "delta": "partial"} in msgs)
    await rt.stop()
    assert msgs[-1] == IDLE and msgs.count(IDLE) == 1
    store = SessionStore(paths.data / "sessions")
    assert store.unsummarized() == []
    [summary] = store.summaries_since(datetime(2000, 1, 1, tzinfo=UTC))
    transcript = store.read(summary.session_id)
    assert transcript[-1] == {"role": "assistant", "content": "partial"}


@pytest.mark.anyio
async def test_submit_after_stop_is_rejected(tmp_path):
    paths = write_paths(tmp_path)
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.turns is not None
    client = FakeClient(stage=False)
    msgs = client.messages
    rt.turns.subscribe(client)
    await rt.stop()
    await rt.turns.submit("hello")
    await rt.turns.cancel()
    await asyncio.sleep(0.02)
    assert msgs == [{"type": "error", "message": "Backend is restarting, try again in a moment."}]
    sessions_dir = paths.data / "sessions"
    assert not sessions_dir.exists() or list(sessions_dir.iterdir()) == []


@pytest.mark.anyio
async def test_holder_reload_swaps_runtime_and_calls_hooks(tmp_path):
    paths = write_paths(tmp_path, config_text="llm: {}\n")
    holder = RuntimeHolder(paths, llm_factory=lambda c, s: FakeLLM([]))
    await holder.start()
    first = holder.current
    assert first.error is not None
    seen: list[Runtime] = []
    remove = holder.add_reload_hook(seen.append)
    paths.config.write_text(VALID)
    await holder.reload()
    assert holder.current is not first and holder.current.error is None
    assert seen == [holder.current]
    remove()
    await holder.reload()
    assert len(seen) == 1
    await holder.current.stop()


def oauth_config(url: str) -> str:
    return f"{VALID}mcpServers:\n  o:\n    type: http\n    url: {url}\n"


async def follow(authorization_url: str) -> str:
    async with httpx2.AsyncClient() as http:
        response = await http.get(authorization_url)
    return response.headers["location"]


@pytest.mark.anyio
async def test_login_finish_wakes_server_connection(tmp_path, oauth_mcp: OAuthMcp):
    paths = write_paths(tmp_path, config_text=oauth_config(oauth_mcp.url))
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    try:
        assert rt.error is None and rt.mcp is not None and rt.logins is not None
        assert rt.config is not None
        assert rt.mcp.status()[0].state == "needs_login"
        pending = await rt.logins.start("o", rt.config.mcp_servers["o"])
        await rt.logins.finish("o", await follow(pending.authorization_url))
        await wait_for(lambda: rt.mcp is not None and rt.mcp.status()[0].state == "connected")
    finally:
        await rt.stop()


@pytest.mark.anyio
async def test_reload_cancels_pending_login(tmp_path, oauth_mcp: OAuthMcp):
    paths = write_paths(tmp_path, config_text=oauth_config(oauth_mcp.url))
    holder = RuntimeHolder(paths, llm_factory=lambda c, s: FakeLLM([]))
    await holder.start()
    old = holder.current
    assert old.logins is not None and old.config is not None
    pending = await old.logins.start("o", old.config.mcp_servers["o"])
    location = await follow(pending.authorization_url)
    await holder.reload()
    assert old.logins.pending("o") is None
    new = holder.current
    assert new.logins is not None and new.logins is not old.logins
    with pytest.raises(OAuthLoginError) as err:
        await new.logins.finish("o", location)
    assert str(err.value) == "No login in progress. Start again."
    with pytest.raises(OAuthLoginError) as err:
        await old.logins.finish("o", location)
    assert str(err.value) == "No login in progress. Start again."
    await holder.current.stop()


@pytest.mark.anyio
async def test_malformed_token_file_does_not_stop_runtime(tmp_path, oauth_mcp: OAuthMcp):
    paths = write_paths(tmp_path, config_text=oauth_config(oauth_mcp.url))
    (paths.data / "oauth").mkdir()
    (paths.data / "oauth" / "o.json").write_text("{broken")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    try:
        assert rt.error is None and rt.mcp is not None
        assert rt.mcp.status()[0].state == "error"
    finally:
        await rt.stop()
