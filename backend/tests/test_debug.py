import asyncio
import io
import json
import logging
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
import uvicorn
import yaml
from conftest import VALID, free_port, write_paths
from fakes import FakeLLM

from companion.context import estimate_tokens
from companion.debug import DebugLog, console_handler, make_redactor
from companion.gateway import Server, create_app, server_config
from companion.runtime import RuntimeHolder
from companion.secret_store import SecretStore


def same(text: str) -> str:
    return text


@pytest.fixture
def logger() -> Iterator[logging.Logger]:
    log = logging.getLogger("companion.test_debug")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    yield log
    log.handlers.clear()
    log.propagate = True
    log.setLevel(logging.NOTSET)


def test_turn_buffer_keeps_last_20():
    debug = DebugLog(same)
    for index in range(25):
        recorder = debug.start_turn("s1", f"turn {index}", 1000)
        recorder.reply(f"reply {index}")
        recorder.done()
    turns = debug.turns()
    assert len(turns) == 20
    assert [t["user"] for t in turns[:2]] == ["turn 24", "turn 23"]
    assert turns[-1]["user"] == "turn 5"
    assert turns[0]["reply"] == "reply 24" and turns[0]["budget"] == 1000
    assert turns[0]["session_id"] == "s1" and isinstance(turns[0]["duration_ms"], int)


def sections(**changes: str) -> dict[str, str]:
    base = {"system": "", "memory": "", "summaries": "", "tool_index": "", "session_note": ""}
    return base | changes


def test_turn_records_rounds_with_token_split():
    debug = DebugLog(same)
    recorder = debug.start_turn("s1", "hi", 5000)
    parts = sections(
        system="You are Nova.",
        memory="## About the owner\nlikes tea",
        summaries="## Recent conversations\n- a",
        tool_index="## Other tools\n- ha__x: does x",
        session_note="## Earlier in this session\nnote",
    )
    history = [{"role": "user", "content": "hi"}]
    tools = [{"type": "function", "function": {"name": "echo", "parameters": {}}}]
    recorder.round(parts, history, tools)
    recorder.tool_call("echo", "{}", "echoed", 12, True)
    recorder.error("boom")
    recorder.done()
    [turn] = debug.turns()
    [round_] = turn["rounds"]
    summaries = parts["summaries"] + "\n\n" + parts["session_note"]
    assert round_["tokens"] == {
        "system": estimate_tokens(parts["system"]),
        "memory": estimate_tokens(parts["memory"]),
        "summaries": estimate_tokens(summaries),
        "tools": estimate_tokens(tools) + estimate_tokens(parts["tool_index"]),
        "conversation": estimate_tokens(history),
    }
    assert round_["parts"] == {
        "system": parts["system"],
        "memory": parts["memory"],
        "summaries": summaries,
        "tools": parts["tool_index"],
    }
    assert round_["messages"] == 1 and turn["history"] == history
    assert round_["tools"] == ["echo"]
    assert turn["calls"] == [
        {"name": "echo", "arguments": "{}", "result": "echoed", "duration_ms": 12, "ok": True}
    ]
    assert turn["error"] == "boom"


def test_large_tool_index_counts_as_tools_not_summaries():
    debug = DebugLog(same)
    recorder = debug.start_turn("s1", "hi", 5000)
    small = sections(system="p", summaries="## Recent conversations\n- a")
    large = small | {"tool_index": "## Other tools\n" + "- ha__x: does x\n" * 500}
    recorder.round(small, [], [])
    recorder.round(large, [], [])
    first, second = (r["tokens"] for r in debug.turns()[0]["rounds"])
    assert second["summaries"] == first["summaries"]
    assert second["tools"] > first["tools"] + 1000


def test_turn_stores_history_once_with_round_counts():
    calls: list[str] = []

    def counting(text: str) -> str:
        calls.append(text)
        return text

    debug = DebugLog(counting)
    recorder = debug.start_turn("s1", "go", 5000)
    history: list[dict] = [{"role": "user", "content": "go"}]
    recorder.round(sections(), list(history), [])
    history += [
        {"role": "assistant", "content": None, "tool_calls": []},
        {"role": "tool", "tool_call_id": "t", "content": "result one"},
    ]
    recorder.round(sections(), list(history), [])
    history += [{"role": "tool", "tool_call_id": "u", "content": "result two"}]
    recorder.round(sections(), list(history), [])
    recorder.done()
    [turn] = debug.turns()
    assert [r["messages"] for r in turn["rounds"]] == [1, 3, 4]
    assert all("history" not in r for r in turn["rounds"])
    assert turn["history"] == history
    # Each message is redacted once, not again for every later round
    assert calls.count("go") == 2 and calls.count("result one") == 1


def test_compacted_history_drops_earlier_round_counts():
    debug = DebugLog(same)
    recorder = debug.start_turn("s1", "go", 5000)
    old = [{"role": "user", "content": "old"}, {"role": "user", "content": "go"}]
    recorder.round(sections(), old, [])
    compacted = [{"role": "user", "content": "go"}]
    recorder.round(sections(), compacted, [])
    [turn] = debug.turns()
    assert [r["messages"] for r in turn["rounds"]] == [None, 1]
    assert turn["history"] == compacted


def test_turns_returns_copies():
    debug = DebugLog(same)
    debug.start_turn("s1", "hi", 10).done()
    debug.turns()[0]["user"] = "changed"
    assert debug.turns()[0]["user"] == "hi"


def test_log_buffer_keeps_last_1000(logger: logging.Logger):
    debug = DebugLog(same)
    logger.addHandler(debug.handler())
    for index in range(1005):
        logger.info("message %d", index)
    logs = debug.logs()
    assert len(logs) == 1000
    assert logs[0]["seq"] == 6 and logs[0]["message"] == "message 5"
    assert logs[-1]["seq"] == 1005
    assert logs[-1]["level"] == "INFO" and logs[-1]["logger"] == "companion.test_debug"
    assert [r["seq"] for r in debug.logs(after=1003)] == [1004, 1005]


def test_log_record_includes_exception_text(logger: logging.Logger):
    debug = DebugLog(same)
    logger.addHandler(debug.handler())
    try:
        raise ValueError("bad value")
    except ValueError:
        logger.exception("Failed")
    [record] = debug.logs()
    assert record["message"].startswith("Failed\nTraceback")
    assert "ValueError: bad value" in record["message"]


def test_redaction_in_turns_and_logs(tmp_path: Path, logger: logging.Logger):
    secrets_path = tmp_path / "secrets.yaml"
    secrets_path.write_text(yaml.safe_dump({"HA_TOKEN": "abcdefgh123", "SHORT": "abcd"}))
    oauth_dir = tmp_path / "oauth"
    oauth_dir.mkdir()
    (oauth_dir / "o.json").write_text(
        json.dumps({"tokens": {"access_token": "access-token-1", "token_type": "Bearer"}})
    )
    (oauth_dir / "broken.json").write_text("{")
    config = tmp_path / "config.yaml"
    config.write_text("llm:\n  api_key: ${FROM_ENV}\n")
    store = SecretStore(secrets_path, environ={"FROM_ENV": "env-secret-value"})
    debug = DebugLog(make_redactor(store, oauth_dir, config))
    logger.addHandler(debug.handler())

    recorder = debug.start_turn("s1", "token abcdefgh123", 1000)
    recorder.round(
        {"system": "x abcdefgh123", "memory": "", "summaries": ""},
        [{"role": "tool", "tool_call_id": "t", "content": "abcdefgh123"}],
        [],
    )
    recorder.tool_call("ha__x", '{"t": "abcdefgh123"}', "env HA_TOKEN=abcdefgh123 abcd", 3, True)
    recorder.reply("the token is abcdefgh123")
    recorder.error("failed with access-token-1")
    recorder.done()
    logger.warning("server echoed HA_TOKEN=abcdefgh123 and abcd and env-secret-value")

    text = json.dumps(debug.turns()) + json.dumps(debug.logs())
    assert "abcdefgh123" not in text and "access-token-1" not in text
    assert "env-secret-value" not in text
    [turn] = debug.turns()
    assert turn["calls"][0]["result"] == "env HA_TOKEN=[secret HA_TOKEN] abcd"
    assert turn["error"] == "failed with [oauth token]"
    [record] = debug.logs()
    assert record["message"] == (
        "server echoed HA_TOKEN=[secret HA_TOKEN] and abcd and [secret FROM_ENV]"
    )


def test_redactor_reads_current_values(tmp_path: Path):
    store = SecretStore(tmp_path / "secrets.yaml", environ={})
    redact = make_redactor(store, tmp_path / "oauth", tmp_path / "config.yaml")
    assert redact("new-secret-value") == "new-secret-value"
    store.set("NEW", "new-secret-value")
    assert redact("new-secret-value") == "[secret NEW]"
    (tmp_path / "oauth").mkdir()
    token = {"access_token": "fresh-token-1", "token_type": "Bearer"}
    (tmp_path / "oauth" / "o.json").write_text(json.dumps({"tokens": token}))
    assert redact("fresh-token-1") == "[oauth token]"


def test_redactor_survives_broken_secrets_file(tmp_path: Path):
    (tmp_path / "secrets.yaml").write_text("a: [\n")
    redact = make_redactor(
        SecretStore(tmp_path / "secrets.yaml", environ={}), tmp_path, tmp_path / "missing.yaml"
    )
    assert redact("plain text") == "plain text"


def test_console_handler_redacts_messages_and_tracebacks(logger: logging.Logger):
    stream = io.StringIO()
    logger.addHandler(console_handler(lambda t: t.replace("hunter2", "[secret S]"), stream))
    logger.info("info hunter2 is not shown")
    logger.warning("failed with %s", "hunter2")
    try:
        raise RuntimeError("boom hunter2")
    except RuntimeError:
        logger.exception("crashed")
    text = stream.getvalue()
    assert "hunter2" not in text
    assert "failed with [secret S]" in text and "RuntimeError: boom [secret S]" in text
    assert "info" not in text


def test_failing_redactor_hides_text(logger: logging.Logger):
    def broken(text: str) -> str:
        raise RuntimeError("no")

    debug = DebugLog(broken)
    logger.addHandler(debug.handler())
    logger.warning("secret maybe")
    debug.start_turn("s1", "secret maybe", 10).done()
    assert debug.logs()[0]["message"] == "[redaction failed]"
    assert debug.turns()[0]["user"] == "[redaction failed]"


def test_log_handler_does_not_recurse(logger: logging.Logger):
    def logging_redactor(text: str) -> str:
        logger.warning("redacting")
        return text

    debug = DebugLog(logging_redactor)
    logger.addHandler(debug.handler())
    logger.warning("first")
    assert [r["message"] for r in debug.logs()] == ["first"]


@pytest.mark.anyio
async def test_subscribe_receives_records_from_other_threads(logger: logging.Logger):
    debug = DebugLog(same)
    logger.addHandler(debug.handler())
    stream = debug.subscribe()
    first = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    thread = threading.Thread(target=logger.warning, args=("from a thread",))
    thread.start()
    thread.join()
    record = await asyncio.wait_for(first, 2)
    assert record["message"] == "from a thread" and record["seq"] == 1
    await stream.aclose()
    logger.warning("after close")
    assert debug._subscribers == []


@pytest.mark.anyio
async def test_subscribe_after_replays_buffered_records(logger: logging.Logger):
    debug = DebugLog(same)
    logger.addHandler(debug.handler())
    for index in range(3):
        logger.warning("old %d", index)
    stream = debug.subscribe(after=1)
    assert (await anext(stream))["seq"] == 2
    assert (await anext(stream))["seq"] == 3
    logger.warning("new")
    assert (await asyncio.wait_for(anext(stream), 2))["message"] == "new"
    await stream.aclose()


@pytest.mark.anyio
async def test_close_ends_subscriptions():
    debug = DebugLog(same)
    stream = debug.subscribe()
    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    debug.close()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending, 2)


def test_log_stream_ends_on_server_shutdown(tmp_path: Path):
    paths = write_paths(tmp_path, VALID)
    holder = RuntimeHolder(paths, llm_factory=lambda config, store: FakeLLM([]))
    port = free_port()
    server = Server(
        uvicorn.Config(create_app(holder), host="127.0.0.1", port=port, log_level="warning"),
        holder.debug,
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = 100
    while not server.started and deadline:
        threading.Event().wait(0.05)
        deadline -= 1
    assert server.started
    logging.getLogger("companion.test_debug").warning("streamed")
    url = f"http://127.0.0.1:{port}/api/debug/logs/stream?after=0"
    with httpx2.stream("GET", url, timeout=10) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        records = (
            json.loads(line.removeprefix("data: ")) for line in lines if line.startswith("data: ")
        )
        messages = (record.get("message") for record in records)
        assert "streamed" in messages
        server.should_exit = True
        for _ in lines:
            pass
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_recorder_failure_is_logged_not_raised(caplog: pytest.LogCaptureFixture):
    log = DebugLog(same)
    turn = log.start_turn("s1", "hi", 1000)
    parts = {"system": "sys"}
    with caplog.at_level(logging.WARNING, logger="companion.debug"):
        turn.round(parts, [{"role": "user", "content": b"not json"}], [])
        turn.reply("ok")
        turn.done()
    assert "Debug recorder failed" in caplog.text
    [entry] = log.turns()
    assert entry["reply"] == "ok" and entry["duration_ms"] is not None


def test_uvicorn_errors_reach_the_debug_log(tmp_path: Path):
    paths = write_paths(tmp_path, VALID)
    holder = RuntimeHolder(paths, llm_factory=lambda config, store: FakeLLM([]))
    root = logging.getLogger()
    handler = holder.debug.handler()
    root.addHandler(handler)
    try:
        config = server_config(create_app(holder), "127.0.0.1", free_port())
        assert not config.access_log
        logging.getLogger("uvicorn.error").error("Exception in ASGI application")
    finally:
        root.removeHandler(handler)
    assert "Exception in ASGI application" in [r["message"] for r in holder.debug.logs()]
