import asyncio
import logging
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import VALID, OAuthMcp, wait_for, write_paths
from fakes import FakeClient, FakeLLM, FakeSynthesizer, FakeTranscriber, Pause

from companion.agent import Agent
from companion.cards import CardBoard
from companion.character import load_character
from companion.config import parse_config
from companion.llm import Completion, TextDelta, ToolCall
from companion.look import LookBroker
from companion.mcp_manager import McpTool, ServerStatus
from companion.memory import MemoryStore
from companion.message_time import is_stamped, strip_stamp
from companion.oauth import OAuthLoginError
from companion.runtime import (
    STT_MISSING,
    TTS_MISSING,
    VOICE_MISSING,
    ProactiveOutcome,
    Runtime,
    RuntimeHolder,
    TurnRunner,
    voice_notice,
)
from companion.session_manager import SessionManager
from companion.sessions import SessionStore
from companion.speech import SpeechError, Synthesizer, Transcriber
from companion.tool_usage import ToolUsage

IDLE = {"type": "state", "state": "idle"}
THINKING = {"type": "state", "state": "thinking"}
LISTENING = {"type": "state", "state": "listening"}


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
    transcriber: Transcriber | None = None,
    look: LookBroker | None = None,
) -> tuple[TurnRunner, list[dict[str, Any]]]:
    paths = write_paths(tmp_path)
    look = look if look is not None else LookBroker()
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
        look=look,
    )
    runner = TurnRunner(
        Agent(llm, budget_tokens=24000),
        sessions,
        cards=board,
        look=look,
        emotions=character.emotions,
        synthesizer=synthesizer,
        transcriber=transcriber,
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
    assert text_msgs == [THINKING, {"type": "reply_text", "delta": "Hello there."}, IDLE]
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


STOP = {"type": "stop"}


def hello_replies(count: int) -> FakeLLM:
    return FakeLLM([[TextDelta("Hello."), Completion("Hello.", [])] for _ in range(count)])


@pytest.mark.anyio
async def test_next_turn_stops_device_still_playing_finished_reply(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(3), FakeSynthesizer())
    a, b = FakeClient(), FakeClient()
    runner.subscribe(a)
    runner.subscribe(b)
    await runner.submit("hi", a)
    await wait_for(lambda: IDLE in a.messages)
    finished = len(a.messages)
    await runner.submit("hi", b)
    await wait_for(lambda: IDLE in b.messages)
    assert a.messages[finished:] == [STOP, {"type": "reply_text", "delta": "Hello."}]
    assert STOP not in b.messages
    await runner.submit("hi", None)
    assert a.messages.count(STOP) == 1
    assert b.messages.count(STOP) == 1


@pytest.mark.anyio
async def test_cancel_stops_device_still_playing_finished_reply(tmp_path):
    runner, text_msgs = runner_with(tmp_path, hello_replies(1), FakeSynthesizer())
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    finished = len(device.messages)
    await runner.cancel()
    await runner.cancel()
    assert device.messages[finished:] == [STOP]
    assert STOP not in text_msgs


@pytest.mark.anyio
async def test_same_device_new_turn_stops_its_finished_reply_first(tmp_path):
    runner, _ = runner_with(
        tmp_path, hello_replies(2), FakeSynthesizer(), transcriber=FakeTranscriber("hi")
    )
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    finished = len(device.messages)
    await runner.submit("again", device)
    assert device.messages[finished:] == [STOP]
    await wait_for(lambda: device.messages[-1] == IDLE and len(device.messages) > finished + 1)
    assert device.messages[finished + 1] == THINKING
    finished = len(device.messages)
    assert await runner.start_utterance(device) is True
    assert device.messages[finished:] == [STOP, LISTENING]


@pytest.mark.anyio
async def test_cancelled_device_turn_gets_one_stop(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)], [TextDelta("Hi."), Completion("Hi.", [])]])
    runner, _ = runner_with(tmp_path, llm, FakeSynthesizer())
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: {"type": "reply_text", "delta": "Wait"} in device.messages)
    await runner.cancel()
    await runner.submit("hi", None)
    await runner.cancel()
    assert device.messages.count(STOP) == 1


@pytest.mark.anyio
async def test_text_client_turn_sends_no_stop(tmp_path):
    runner, text_msgs = runner_with(tmp_path, hello_replies(1), FakeSynthesizer())
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", None)
    await wait_for(lambda: IDLE in text_msgs)
    await runner.cancel()
    assert STOP not in device.messages and STOP not in text_msgs


@pytest.mark.anyio
async def test_unsubscribed_device_is_not_stopped_later(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(1), FakeSynthesizer())
    device = FakeClient()
    unsubscribe = runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    unsubscribe()
    runner.subscribe(device)
    await runner.cancel()
    assert STOP not in device.messages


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
async def test_utterance_turn_sends_transcript_and_stt_timing(tmp_path):
    llm = FakeLLM([[TextDelta("Noon."), Completion("Noon.", [])]])
    transcriber = FakeTranscriber("what time is it")
    runner, text_msgs = runner_with(tmp_path, llm, FakeSynthesizer(), ticking_clock(), transcriber)
    device = FakeClient()
    runner.subscribe(device)
    assert await runner.start_utterance(device) is True
    await runner.submit_utterance(device, b"\x01\x00\x02\x00")
    await wait_for(lambda: IDLE in device.messages)
    assert transcriber.calls == [(b"\x01\x00\x02\x00", 16000)]
    assert device.messages[:3] == [
        LISTENING,
        THINKING,
        {"type": "transcript", "text": "what time is it"},
    ]
    assert device.messages.count(THINKING) == 1
    [timing] = [msg for msg in device.messages if msg["type"] == "timing"]
    stt, first_token, total = timing["stt_ms"], timing["first_token_ms"], timing["total_ms"]
    assert all(isinstance(value, int) for value in (stt, first_token, total))
    assert 0 < stt < first_token < total
    assert text_msgs == [THINKING, {"type": "reply_text", "delta": "Noon."}, IDLE]


@pytest.mark.anyio
async def test_start_utterance_without_transcriber(tmp_path):
    runner, text_msgs = runner_with(tmp_path, FakeLLM([]))
    device = FakeClient()
    runner.subscribe(device)
    assert await runner.start_utterance(device) is False
    assert device.messages == [{"type": "notice", "message": STT_MISSING}]
    assert text_msgs == []


@pytest.mark.anyio
async def test_start_utterance_on_closed_runner(tmp_path):
    runner, text_msgs = runner_with(tmp_path, FakeLLM([]), transcriber=FakeTranscriber())
    device = FakeClient()
    runner.subscribe(device)
    runner.close()
    assert await runner.start_utterance(device) is False
    assert text_msgs == [
        {"type": "error", "message": "Backend is restarting, try again in a moment."}
    ]


@pytest.mark.anyio
async def test_double_wake_window(tmp_path):
    now = 0.0
    runner, text_msgs = runner_with(
        tmp_path, FakeLLM([]), clock=lambda: now, transcriber=FakeTranscriber()
    )
    a, b = FakeClient(), FakeClient()
    runner.subscribe(a)
    runner.subscribe(b)
    assert await runner.start_utterance(a) is True
    now = 0.49
    assert await runner.start_utterance(b) is False
    assert b.messages == [{"type": "stand_down"}]
    now = 0.5
    assert await runner.start_utterance(b) is True
    assert a.messages == [LISTENING, IDLE]
    assert b.messages == [{"type": "stand_down"}, LISTENING]
    await runner.submit_utterance(a, b"\x00\x00")
    assert a.messages[-1] == IDLE
    assert text_msgs == []


@pytest.mark.anyio
async def test_same_device_restarts_utterance(tmp_path):
    runner, _ = runner_with(tmp_path, FakeLLM([]), transcriber=FakeTranscriber())
    device = FakeClient()
    runner.subscribe(device)
    assert await runner.start_utterance(device) is True
    assert await runner.start_utterance(device) is True
    assert device.messages == [LISTENING, LISTENING]


@pytest.mark.anyio
async def test_stt_error_goes_to_device(tmp_path):
    llm = FakeLLM([])
    transcriber = FakeTranscriber(SpeechError("HTTP 500: boom"))
    runner, text_msgs = runner_with(tmp_path, llm, transcriber=transcriber)
    device = FakeClient()
    runner.subscribe(device)
    await runner.start_utterance(device)
    await runner.submit_utterance(device, b"\x00\x00")
    await wait_for(lambda: IDLE in device.messages)
    assert device.messages == [
        LISTENING,
        THINKING,
        {"type": "error", "message": "Speech to text failed: HTTP 500: boom"},
        IDLE,
    ]
    assert text_msgs == []
    assert llm.stream_calls == []


@pytest.mark.anyio
async def test_unexpected_stt_failure_goes_to_device(tmp_path, caplog):
    transcriber = FakeTranscriber(RuntimeError("socket gone"))
    runner, text_msgs = runner_with(tmp_path, FakeLLM([]), transcriber=transcriber)
    device = FakeClient()
    runner.subscribe(device)
    await runner.start_utterance(device)
    with caplog.at_level(logging.ERROR):
        await runner.submit_utterance(device, b"\x00\x00")
        await wait_for(lambda: IDLE in device.messages)
    assert device.messages[1:] == [
        THINKING,
        {"type": "error", "message": "Speech to text failed: RuntimeError: socket gone"},
        IDLE,
    ]
    assert text_msgs == []
    assert any(r.exc_info for r in caplog.records)


@pytest.mark.anyio
async def test_cancel_during_stt_sends_idle_only(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([])
    transcriber = FakeTranscriber("hello", gate)
    runner, text_msgs = runner_with(tmp_path, llm, transcriber=transcriber)
    device = FakeClient()
    runner.subscribe(device)
    await runner.start_utterance(device)
    await runner.submit_utterance(device, b"\x00\x00")
    await wait_for(lambda: transcriber.calls != [])
    await runner.cancel()
    assert device.messages == [LISTENING, THINKING, IDLE]
    assert text_msgs == []
    assert llm.stream_calls == []


@pytest.mark.anyio
async def test_submit_utterance_from_non_listener_gets_idle(tmp_path):
    transcriber = FakeTranscriber("hello")
    runner, text_msgs = runner_with(tmp_path, FakeLLM([]), transcriber=transcriber)
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit_utterance(device, b"\x00\x00")
    assert device.messages == [IDLE]
    assert transcriber.calls == []
    assert text_msgs == []


@pytest.mark.anyio
async def test_drop_utterance_forgets_listener(tmp_path):
    transcriber = FakeTranscriber("hello")
    runner, _ = runner_with(tmp_path, FakeLLM([]), transcriber=transcriber)
    device = FakeClient()
    runner.subscribe(device)
    await runner.start_utterance(device)
    await runner.drop_utterance(device)
    await runner.submit_utterance(device, b"\x00\x00")
    assert device.messages == [LISTENING, IDLE, IDLE]
    assert transcriber.calls == []


@pytest.mark.anyio
async def test_unsubscribed_listener_is_forgotten(tmp_path):
    now = 0.0
    runner, _ = runner_with(tmp_path, FakeLLM([]), clock=lambda: now, transcriber=FakeTranscriber())
    a, b = FakeClient(), FakeClient()
    unsubscribe = runner.subscribe(a)
    runner.subscribe(b)
    await runner.start_utterance(a)
    unsubscribe()
    assert await runner.start_utterance(b) is True


NOTE = '[Timer done, id r3] "stove"'


def segment_texts(client: FakeClient) -> list[str]:
    return [msg["text"] for msg in client.messages if msg["type"] == "segment"]


@pytest.mark.anyio
async def test_run_proactive_speaks_on_last_used_stage_only(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2), FakeSynthesizer())
    a, b = FakeClient(), FakeClient()
    runner.subscribe(a)
    runner.subscribe(b)
    await runner.submit("hi", b)
    await wait_for(lambda: IDLE in b.messages)
    finished_a, finished_b = len(a.messages), len(b.messages)
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome == ProactiveOutcome(heard=True, failed=False, device=b)
    assert b.messages[finished_b] == STOP
    assert segment_texts(b) == ["Hello.", "Hello."]
    assert all(msg["type"] != "segment" for msg in a.messages[finished_a:])
    assert b.messages[-1] == IDLE


@pytest.mark.anyio
async def test_run_proactive_falls_back_to_any_stage(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(1))
    device = FakeClient()
    runner.subscribe(device)
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome == ProactiveOutcome(heard=True, failed=False, device=device)
    assert device.messages[0] == THINKING
    assert segment_texts(device) == ["Hello."]


@pytest.mark.anyio
async def test_run_proactive_prefers_app_stage_over_recently_used_browser(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2))
    app = FakeClient(app=True)
    browser = FakeClient()
    runner.subscribe(app)
    runner.subscribe(browser)
    await runner.submit("hi", browser)
    await wait_for(lambda: IDLE in browser.messages)
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome is not None and outcome.heard
    assert segment_texts(app) == ["Hello."]
    assert segment_texts(browser) == ["Hello."]


@pytest.mark.anyio
async def test_run_proactive_uses_browser_stage_when_no_app(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2))
    used, other = FakeClient(), FakeClient()
    runner.subscribe(used)
    runner.subscribe(other)
    await runner.submit("hi", used)
    await wait_for(lambda: IDLE in used.messages)
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome is not None and outcome.heard
    assert segment_texts(used) == ["Hello.", "Hello."]
    assert segment_texts(other) == []


@pytest.mark.anyio
async def test_run_proactive_returns_none_when_busy_listening_in_grace_or_no_stage(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)], [Completion("Hi.", [])]])
    runner, _ = runner_with(tmp_path, llm, clock=ticking_clock(), transcriber=FakeTranscriber("hi"))
    assert await runner.run_proactive("Remind me", grace_s=0) is None
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: {"type": "reply_text", "delta": "Wait"} in device.messages)
    assert await runner.run_proactive("Remind me", grace_s=0) is None
    gate.set()
    await wait_for(lambda: IDLE in device.messages)
    assert await runner.run_proactive("Remind me", grace_s=60) is None
    assert await runner.start_utterance(device) is True
    assert await runner.run_proactive("Remind me", grace_s=0) is None
    assert len(llm.stream_calls) == 1


@pytest.mark.anyio
async def test_run_proactive_cancelled_before_any_segment_is_not_heard(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[Pause(gate), TextDelta("Hello."), Completion("Hello.", [])]])
    runner, _ = runner_with(tmp_path, llm, transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    proactive = asyncio.create_task(runner.run_proactive("Remind me", grace_s=0))
    await wait_for(lambda: THINKING in device.messages)
    assert await runner.start_utterance(device) is True
    assert await proactive == ProactiveOutcome(heard=False, failed=False, device=device)
    assert device.messages[-3:] == [STOP, IDLE, LISTENING]


@pytest.mark.anyio
async def test_run_proactive_cancelled_after_a_segment_is_heard(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Hello there. More"), Pause(gate)]])
    runner, _ = runner_with(tmp_path, llm, transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    proactive = asyncio.create_task(runner.run_proactive("Remind me", grace_s=0))
    await wait_for(lambda: segment_texts(device) == ["Hello there."])
    assert await runner.start_utterance(device) is True
    assert await proactive == ProactiveOutcome(heard=True, failed=False, device=device)
    assert device.messages.count(STOP) == 1


@pytest.mark.anyio
async def test_run_proactive_llm_error_is_failed_and_not_heard(tmp_path):
    llm = FakeLLM([[RuntimeError("LLM down")]])
    runner, text_msgs = runner_with(tmp_path, llm)
    device = FakeClient()
    runner.subscribe(device)
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome == ProactiveOutcome(heard=False, failed=True, device=device)
    assert {"type": "error", "message": "LLM down"} in text_msgs


@pytest.mark.anyio
async def test_run_proactive_device_gone_mid_turn_is_not_heard(tmp_path):
    llm = FakeLLM([[TextDelta("Hello there. "), TextDelta("More."), Completion("x", [])]])
    runner, _ = runner_with(tmp_path, llm)

    class DroppingClient(FakeClient):
        async def send(self, message: dict[str, Any]) -> None:
            await super().send(message)
            if message["type"] == "segment":
                self.fail = True

    device = DroppingClient()
    runner.subscribe(device)
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome == ProactiveOutcome(heard=False, failed=False, device=device)
    assert segment_texts(device) == ["Hello there."]


@pytest.mark.anyio
async def test_announce_speaks_fixed_line_without_llm(tmp_path):
    llm = FakeLLM([])
    runner, text_msgs = runner_with(tmp_path, llm, FakeSynthesizer())
    device = FakeClient()
    runner.subscribe(device)
    assert await runner.announce("Stove timer is done.", NOTE) is not None
    await wait_for(lambda: IDLE in device.messages)
    kinds = [kind if kind == "bytes" else msg["type"] for kind, msg in device.entries]
    assert kinds == ["state", "reply_text", "segment", "bytes", "segment_end", "state"]
    assert device.messages[0] == THINKING
    assert device.messages[2]["text"] == "Stove timer is done."
    assert device.messages[2]["emotion"] == "neutral"
    assert text_msgs == [
        THINKING,
        {"type": "reply_text", "delta": "Stove timer is done."},
        IDLE,
    ]
    history = runner._sessions.current().history
    assert is_stamped(history[-2]["content"])
    assert [{**history[-2], "content": strip_stamp(history[-2]["content"])}, history[-1]] == [
        {"role": "user", "content": NOTE},
        {"role": "assistant", "content": "Stove timer is done."},
    ]
    assert llm.stream_calls == []
    finished = len(device.messages)
    await runner.cancel()
    assert device.messages[finished:] == [STOP]


@pytest.mark.anyio
async def test_announce_refuses_while_turn_running(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)]])
    runner, text_msgs = runner_with(tmp_path, llm, transcriber=FakeTranscriber("hi"))
    assert await runner.announce("Stove timer is done.", NOTE) is None
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: {"type": "reply_text", "delta": "Wait"} in device.messages)
    assert await runner.announce("Stove timer is done.", NOTE) is None
    await runner.cancel()
    assert await runner.start_utterance(device) is True
    assert await runner.announce("Stove timer is done.", NOTE) is None
    runner.close()
    assert await runner.announce("Stove timer is done.", NOTE) is None
    assert all("Stove" not in str(msg) for msg in text_msgs + device.messages)


@pytest.mark.anyio
async def test_cancelled_announcement_gets_one_stop_then_idle(tmp_path):
    synthesizer = FakeSynthesizer(delays={"Stove timer is done.": 10})
    runner, _ = runner_with(tmp_path, FakeLLM([]), synthesizer)
    device = FakeClient()
    runner.subscribe(device)
    announcing = asyncio.create_task(runner.announce("Stove timer is done.", NOTE))
    await wait_for(lambda: synthesizer.calls == ["Stove timer is done."])
    await runner.cancel()
    await runner.cancel()
    outcome = await announcing
    assert outcome is not None and outcome.heard is False
    assert device.messages[-2:] == [STOP, IDLE]
    assert device.messages.count(STOP) == 1
    assert runner._sessions.current().history == []


@pytest.mark.anyio
async def test_run_proactive_skips_stage_whose_stop_failed(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2), FakeSynthesizer())
    healthy = FakeClient()
    broken = FakeClient(app=True)
    runner.subscribe(healthy)
    runner.subscribe(broken)
    await runner.submit("hi", broken)
    await wait_for(lambda: IDLE in broken.messages)
    broken.fail = True
    outcome = await runner.run_proactive("Remind me", grace_s=0)
    assert outcome == ProactiveOutcome(heard=True, failed=False, device=healthy)
    assert segment_texts(healthy) == ["Hello."]


@pytest.mark.anyio
async def test_run_proactive_returns_none_when_every_stage_failed_stop(tmp_path):
    llm = hello_replies(1)
    runner, _ = runner_with(tmp_path, llm, FakeSynthesizer())
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    device.fail = True
    assert await runner.run_proactive("Remind me", grace_s=0) is None
    assert len(llm.stream_calls) == 1


@pytest.mark.anyio
async def test_failed_announcement_reports_error_and_ends_idle(tmp_path, monkeypatch):
    runner, text_msgs = runner_with(tmp_path, FakeLLM([]))
    device = FakeClient()
    runner.subscribe(device)

    def broken() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(runner._sessions, "current", broken)
    assert await runner.announce("Stove timer is done.", NOTE) is not None
    await wait_for(lambda: IDLE in device.messages)
    assert {"type": "error", "message": "disk full"} in text_msgs
    assert text_msgs[-1] == IDLE


class ManualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# 22050 Hz, 16-bit mono
def audio(seconds: float) -> bytes:
    return b"\x00" * round(22050 * 2 * seconds)


class ClockedSynthesizer(FakeSynthesizer):
    """Moves the clock to a set time before synthesizing a given text."""

    def __init__(self, clock: ManualClock, moves: dict[str, float], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._clock = clock
        self._moves = moves

    async def synthesize(self, text: str):
        if text in self._moves:
            self._clock.now = self._moves[text]
        async for chunk in super().synthesize(text):
            yield chunk


async def finished_long_reply(tmp_path: Path, clock: ManualClock) -> tuple[TurnRunner, FakeClient]:
    """A turn whose audio (10 s from t=0, then 2 s more sent at t=6) plays until t=12."""
    llm = FakeLLM(
        [
            [TextDelta("Hello there. More."), Completion("Hello there. More.", [])],
            [TextDelta("Hello."), Completion("Hello.", [])],
        ]
    )
    synthesizer = ClockedSynthesizer(
        clock, {"More.": 6.0}, scripts={"Hello there.": [audio(10)], "More.": [audio(2)]}
    )
    runner, _ = runner_with(tmp_path, llm, synthesizer, clock)
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: IDLE in device.messages)
    return runner, device


@pytest.mark.anyio
async def test_run_proactive_grace_counts_from_estimated_playback_end(tmp_path):
    clock = ManualClock()
    runner, device = await finished_long_reply(tmp_path, clock)
    clock.now = 31.9
    assert await runner.run_proactive("Remind me", grace_s=20) is None
    assert STOP not in device.messages
    clock.now = 32.0
    outcome = await runner.run_proactive("Remind me", grace_s=20)
    assert outcome == ProactiveOutcome(heard=True, failed=False, device=device)


@pytest.mark.anyio
async def test_announce_waits_for_estimated_playback_end(tmp_path):
    clock = ManualClock()
    runner, device = await finished_long_reply(tmp_path, clock)
    clock.now = 11.9
    assert await runner.announce("Stove timer is done.", NOTE) is None
    assert STOP not in device.messages
    clock.now = 12.0
    assert await runner.announce("Stove timer is done.", NOTE) is not None
    await wait_for(lambda: device.messages[-1] == IDLE and "Stove" in str(device.messages))


@pytest.mark.anyio
async def test_cancelled_reply_leaves_no_playback_to_wait_for(tmp_path):
    clock = ManualClock()
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Hello there. More"), Pause(gate)]])
    synthesizer = FakeSynthesizer(scripts={"Hello there.": [audio(10)]})
    runner, _ = runner_with(tmp_path, llm, synthesizer, clock)
    device = FakeClient()
    runner.subscribe(device)
    await runner.submit("hi", device)
    await wait_for(lambda: segment_texts(device) == ["Hello there."])
    await runner.cancel()
    assert await runner.announce("Stove timer is done.", NOTE) is not None


@pytest.mark.anyio
async def test_runtime_with_invalid_config_has_error(tmp_path):
    paths = write_paths(tmp_path, config_text="llm: {}\n")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.error and "llm" in rt.error and rt.turns is None
    await rt.stop()


@pytest.mark.anyio
async def test_runtime_starts_and_stops_scheduler(tmp_path):
    paths = write_paths(tmp_path, config_text=VALID)
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.scheduler is not None and rt.reminders is not None
    assert rt.sessions is not None and rt.sessions.reminders is rt.reminders
    task = rt._reminder_task
    assert task is not None and not task.done()
    await rt.stop()
    assert task.done()


@pytest.mark.anyio
async def test_runtime_look_countdown_from_config(tmp_path):
    paths = write_paths(tmp_path, config_text=VALID + "look:\n  countdown_s: 7\n")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.look is not None and rt.look.countdown_s == 7
    await rt.stop()


@pytest.mark.anyio
async def test_runtime_starts_and_stops_retention_task(tmp_path):
    paths = write_paths(tmp_path, config_text=VALID)
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    task = rt._retention_task
    assert task is not None and not task.done()
    assert task.get_name() == "session-retention"
    await rt.stop()
    assert task.done()


@pytest.mark.anyio
async def test_stop_does_not_compact_memory(tmp_path, monkeypatch):
    calls: list[object] = []

    async def record(*args: object) -> list[str]:
        calls.append(args)
        return []

    monkeypatch.setattr("companion.session_manager.compact_memory", record)
    paths = write_paths(tmp_path, config_text=VALID)
    llm = FakeLLM([[TextDelta("hi"), Completion("hi", [])]], summary="Said hi.")
    rt = await Runtime.start(paths, llm_factory=lambda c, s: llm)
    assert rt.turns is not None
    await rt.turns.submit("hello")
    await wait_idle(rt)
    await rt.stop()
    assert SessionStore(paths.data / "sessions").unsummarized() == []
    assert calls == []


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
    async def broken_recover(self: Any, skip: str | None = None) -> None:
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

    async def broken_recover(self: Any, skip: str | None = None) -> None:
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


STT_SECTION = "stt:\n  base_url: http://stt.invalid/v1\n  model: whisper-1\n"
TTS_SECTION = "tts:\n  base_url: http://tts.invalid/v1\n  model: tts-1\n  voice: alloy\n"


@pytest.mark.parametrize(
    ("sections", "message"),
    [
        ("", VOICE_MISSING),
        (TTS_SECTION, STT_MISSING),
        (STT_SECTION, TTS_MISSING),
        (STT_SECTION + TTS_SECTION, None),
    ],
)
def test_voice_notice_names_what_is_missing(sections, message):
    notice = voice_notice(parse_config(VALID + sections))
    assert notice == (None if message is None else {"type": "notice", "message": message})


@pytest.mark.anyio
async def test_runtime_stop_stops_media(tmp_path, ha_ws):
    text = f"{VALID}home_assistant:\n  url: {ha_ws.base_url}\n"
    paths = write_paths(tmp_path, config_text=text, secrets={"HA_TOKEN": ha_ws.token})
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.media is not None
    task = rt._media_task
    assert task is not None and not task.done()
    await rt.stop()
    assert task.done()


@pytest.mark.anyio
async def test_runtime_without_home_assistant_has_no_media(tmp_path):
    rt = await Runtime.start(write_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    assert rt.media is None and rt._media_task is None
    await rt.stop()


@pytest.mark.anyio
async def test_runtime_missing_ha_token_skips_media_only(tmp_path):
    text = f"{VALID}home_assistant:\n  url: http://ha.invalid:8123\n"
    rt = await Runtime.start(
        write_paths(tmp_path, config_text=text), llm_factory=lambda c, s: FakeLLM([])
    )
    assert rt.error is None and rt.turns is not None and rt.media is None
    await rt.stop()


async def device_confirm(runner: TurnRunner, device: FakeClient) -> asyncio.Event:
    """Run a proactive turn on device with a confirm event; return the event."""
    confirm = asyncio.Event()
    outcome = await runner.run_proactive("Remind me", grace_s=0, confirm=confirm)
    assert outcome is not None and outcome.device is device
    return confirm


async def say(runner: TurnRunner, device: FakeClient) -> None:
    """Send an utterance from device and wait until its turn has ended."""
    assert await runner.start_utterance(device) is True
    await runner.submit_utterance(device, b"\x00\x00")
    # The device got thinking from submit_utterance, so the next idle ends this turn
    seen = len(device.messages)
    await wait_for(lambda: IDLE in device.messages[seen:])


@pytest.mark.anyio
async def test_confirmation_by_words(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2), transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    confirm = await device_confirm(runner, device)
    assert not confirm.is_set()
    await say(runner, device)
    assert confirm.is_set()


@pytest.mark.anyio
async def test_confirmation_by_cancel(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(1), transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    confirm = await device_confirm(runner, device)
    await runner.cancel(by=device)
    assert confirm.is_set()


@pytest.mark.anyio
async def test_audio_start_alone_does_not_confirm(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(1), transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    confirm = await device_confirm(runner, device)
    assert await runner.start_utterance(device) is True
    await runner.drop_utterance(device)
    assert not confirm.is_set()


@pytest.mark.anyio
@pytest.mark.parametrize("result", ["", SpeechError("HTTP 500: boom")])
async def test_no_words_do_not_confirm(tmp_path, result):
    runner, _ = runner_with(tmp_path, hello_replies(1), transcriber=FakeTranscriber(result))
    device = FakeClient()
    runner.subscribe(device)
    confirm = await device_confirm(runner, device)
    await say(runner, device)
    assert not confirm.is_set()


@pytest.mark.anyio
async def test_refused_wake_does_not_confirm(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(1))
    device = FakeClient()
    runner.subscribe(device)
    confirm = await device_confirm(runner, device)
    assert await runner.start_utterance(device) is False
    assert not confirm.is_set()


@pytest.mark.anyio
async def test_confirmation_ignores_other_device(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2), transcriber=FakeTranscriber("hi"))
    speaking, other = FakeClient(), FakeClient()
    runner.subscribe(other)
    runner.subscribe(speaking)
    confirm = await device_confirm(runner, speaking)
    await say(runner, other)
    await runner.cancel(by=other)
    await runner.cancel()
    assert not confirm.is_set()


@pytest.mark.anyio
async def test_confirmation_kept_after_turn_until_end(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2), transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    confirm = await device_confirm(runner, device)
    await runner.cancel(by=device)
    assert confirm.is_set()
    confirm.clear()
    runner.end_confirmation(device)
    await runner.cancel(by=device)
    await say(runner, device)
    assert not confirm.is_set()


@pytest.mark.anyio
async def test_new_confirmation_replaces_old_for_same_device(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(2), transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    first = await device_confirm(runner, device)
    second = await device_confirm(runner, device)
    await runner.cancel(by=device)
    assert second.is_set() and not first.is_set()


@pytest.mark.anyio
async def test_outcome_names_device(tmp_path):
    runner, _ = runner_with(tmp_path, FakeLLM([]), FakeSynthesizer())
    device = FakeClient()
    runner.subscribe(device)
    outcome = await runner.announce("Stove timer is done.", NOTE)
    assert outcome == ProactiveOutcome(heard=True, failed=False, device=device)


@pytest.mark.anyio
async def test_announce_waits_and_reports_heard(tmp_path):
    synthesizer = FakeSynthesizer(delays={"Stove timer is done.": 0.2})
    runner, _ = runner_with(tmp_path, FakeLLM([]), synthesizer)
    device = FakeClient()
    runner.subscribe(device)
    announcing = asyncio.create_task(runner.announce("Stove timer is done.", NOTE))
    await wait_for(lambda: synthesizer.calls == ["Stove timer is done."])
    assert not announcing.done()
    outcome = await announcing
    assert outcome is not None and outcome.heard is True
    assert IDLE in device.messages


@pytest.mark.anyio
async def test_announce_not_heard_when_device_drops(tmp_path):
    runner, _ = runner_with(tmp_path, FakeLLM([]), FakeSynthesizer())

    class DroppingClient(FakeClient):
        async def send(self, message: dict[str, Any]) -> None:
            if message["type"] == "segment":
                self.fail = True
            await super().send(message)

    device = DroppingClient()
    runner.subscribe(device)
    outcome = await runner.announce("Stove timer is done.", NOTE)
    assert outcome is not None and outcome.heard is False


def test_has_stage(tmp_path):
    runner, _ = runner_with(tmp_path, FakeLLM([]))
    assert runner.has_stage() is False
    unsubscribe = runner.subscribe(FakeClient(stage=True))
    assert runner.has_stage() is True
    unsubscribe()
    assert runner.has_stage() is False


@pytest.mark.anyio
async def test_confirmation_dropped_when_device_unsubscribes(tmp_path):
    runner, _ = runner_with(tmp_path, hello_replies(1), transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    unsubscribe = runner.subscribe(device)
    await device_confirm(runner, device)
    unsubscribe()
    assert device not in runner._confirms


@pytest.mark.anyio
async def test_confirmation_live_while_turn_runs(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)], [TextDelta("Hi."), Completion("Hi.", [])]])
    runner, _ = runner_with(tmp_path, llm, transcriber=FakeTranscriber("hi"))
    device = FakeClient()
    runner.subscribe(device)
    confirm = asyncio.Event()
    proactive = asyncio.create_task(runner.run_proactive("Remind me", 0, confirm))
    await wait_for(lambda: {"type": "reply_text", "delta": "Wait"} in device.messages)
    assert not confirm.is_set()
    await say(runner, device)
    assert confirm.is_set()
    await proactive


def offered(llm: FakeLLM, call: int = 0) -> bool:
    return any(tool["function"]["name"] == "look" for tool in llm.stream_calls[call][1])


def has_photo(messages: list[dict[str, Any]]) -> bool:
    return any(isinstance(message.get("content"), list) for message in messages)


def look_call() -> list[Any]:
    return [Completion("", [ToolCall("t1", "look", "{}")])]


LOOK = {"type": "look", "id": "l1", "countdown_s": 5, "camera": "front", "timeout_s": 30}


@pytest.mark.anyio
async def test_look_hidden_for_browser_turn(tmp_path):
    llm = hello_replies(2)
    runner, msgs = runner_with(tmp_path, llm)
    browser = FakeClient()
    runner.subscribe(browser)
    await runner.submit("hi", browser)
    await wait_for(lambda: IDLE in browser.messages)
    await runner.submit("hi")
    await wait_for(lambda: msgs.count(IDLE) == 2)
    assert not offered(llm, 0) and not offered(llm, 1)


@pytest.mark.anyio
async def test_look_offered_for_app_with_camera(tmp_path):
    llm = hello_replies(2)
    look = LookBroker()
    runner, _ = runner_with(tmp_path, llm, look=look)
    app = FakeClient(app=True, camera=True)
    no_camera = FakeClient(app=True)
    runner.subscribe(app)
    runner.subscribe(no_camera)
    await runner.submit("hi", app)
    await wait_for(lambda: IDLE in app.messages)
    assert offered(llm, 0)
    assert look.device is None
    await runner.submit("hi", no_camera)
    await wait_for(lambda: IDLE in no_camera.messages)
    assert not offered(llm, 1)


@pytest.mark.anyio
async def test_look_hidden_after_camera_turned_off(tmp_path):
    llm = hello_replies(2)
    runner, _ = runner_with(tmp_path, llm)
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    await runner.submit("hi", app)
    await wait_for(lambda: app.messages.count(IDLE) == 1)
    # A second hello with camera false
    app.camera = False
    await runner.submit("hi", app)
    await wait_for(lambda: app.messages.count(IDLE) == 2)
    assert offered(llm, 0) and not offered(llm, 1)


@pytest.mark.anyio
async def test_look_hidden_after_images_refused(tmp_path):
    llm = hello_replies(1)
    runner, _ = runner_with(tmp_path, llm)
    runner._sessions.current().images_refused = True
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    await runner.submit("hi", app)
    await wait_for(lambda: IDLE in app.messages)
    assert not offered(llm)


@pytest.mark.anyio
async def test_look_hidden_for_proactive_turn(tmp_path):
    llm = hello_replies(1)
    runner, _ = runner_with(tmp_path, llm)
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    outcome = await runner.run_proactive("[Reminder] stretch", grace_s=0)
    assert outcome is not None and outcome.device is app
    assert not offered(llm)


@pytest.mark.anyio
async def test_cancel_during_look_sends_look_cancel(tmp_path):
    llm = FakeLLM([look_call()])
    look = LookBroker(new_id=lambda: "l1")
    runner, _ = runner_with(tmp_path, llm, look=look)
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    await runner.submit("look at this", app)
    await wait_for(lambda: LOOK in app.messages)
    await runner.cancel()
    assert {"type": "look_cancel", "id": "l1"} in app.messages
    assert app.messages[-1] == IDLE
    assert look.device is None


@pytest.mark.anyio
async def test_cancel_during_look_with_failing_send_still_cancels_turn(tmp_path):
    llm = FakeLLM([look_call()])
    look = LookBroker(new_id=lambda: "l1")
    runner, _ = runner_with(tmp_path, llm, look=look)
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    await runner.submit("look at this", app)
    await wait_for(lambda: LOOK in app.messages)
    task = runner._task
    assert task is not None

    async def failing_send(message: dict[str, Any]) -> None:
        raise RuntimeError("disconnected")

    app.send = failing_send  # type: ignore[method-assign]
    await runner.cancel()
    assert task.done()


@pytest.mark.anyio
async def test_look_end_to_end_with_fake_device(tmp_path):
    llm = FakeLLM([look_call(), [TextDelta("A cup."), Completion("A cup.", [])]])
    look = LookBroker(new_id=lambda: "l1")
    runner, _ = runner_with(tmp_path, llm, look=look)
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    await runner.submit("look at this", app)
    await wait_for(lambda: LOOK in app.messages)
    photos = [{"camera": "front", "jpeg": "AAAA"}]
    look.resolve(app, {"type": "look_result", "id": "l1", "photos": photos})
    await wait_for(lambda: IDLE in app.messages)
    sent = llm.stream_calls[1][0]
    assert sent[-2]["content"] == "Took a photo with the front camera; it follows."
    assert has_photo(sent[-1:])
    session = runner._sessions.current()
    assert not has_photo(session.history)
    stored = (tmp_path / "data" / "sessions").rglob("*")
    text = "".join(path.read_text() for path in stored if path.is_file())
    assert "Took a photo" in text and "base64" not in text
    assert look.device is None


@pytest.mark.anyio
async def test_stale_photos_do_not_attach_to_a_later_turn(tmp_path):
    get_time: list[Any] = [Completion("", [ToolCall("t1", "get_datetime", "{}")])]
    llm = FakeLLM([get_time, [Completion("Noon.", [])]])
    look = LookBroker()
    runner, _ = runner_with(tmp_path, llm, look=look)
    look.photos = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}
    app = FakeClient(app=True, camera=True)
    runner.subscribe(app)
    await runner.submit("what time is it", app)
    await wait_for(lambda: IDLE in app.messages)
    assert not has_photo(llm.stream_calls[1][0])
    assert look.take_photo_message() is None


async def talked_holder(tmp_path: Path, llm: FakeLLM) -> RuntimeHolder:
    holder = RuntimeHolder(write_paths(tmp_path), llm_factory=lambda c, s: llm)
    await holder.start()
    turns = holder.current.turns
    assert turns is not None
    await turns.submit("hello")
    await wait_idle(holder.current)
    return holder


@pytest.mark.anyio
async def test_reload_with_carry_keeps_conversation(tmp_path):
    llm = FakeLLM([[TextDelta("hi"), Completion("hi", [])]], summary="Said hi.")
    holder = await talked_holder(tmp_path, llm)
    first = holder.current.sessions
    assert first is not None
    before = first.current()
    history = list(before.history)
    await holder.reload(carry_session=True)
    sessions = holder.current.sessions
    assert sessions is not None and sessions is not first
    after = sessions.current()
    assert (after.id, after.history) == (before.id, history)
    assert after.has_user_turns()
    assert llm.complete_calls == []
    assert sessions.store.unsummarized() == [before.id]
    await holder.current.stop()
    assert sessions.store.unsummarized() == []


@pytest.mark.anyio
async def test_reload_without_carry_ends_session(tmp_path):
    llm = FakeLLM([[TextDelta("hi"), Completion("hi", [])]], summary="Said hi.")
    holder = await talked_holder(tmp_path, llm)
    first = holder.current.sessions
    assert first is not None
    before = first.current()
    await holder.reload()
    sessions = holder.current.sessions
    assert sessions is not None
    assert sessions.store.unsummarized() == []
    assert [s.text for s in sessions.store.summaries_since(datetime(2000, 1, 1, tzinfo=UTC))] == [
        "Said hi."
    ]
    assert sessions.current().id != before.id
    await holder.current.stop()


@pytest.mark.anyio
async def test_reload_with_carry_into_failed_start_leaves_transcript_for_recovery(tmp_path):
    llm = FakeLLM([[TextDelta("hi"), Completion("hi", [])]], summary="Said hi.")
    holder = await talked_holder(tmp_path, llm)
    store = SessionStore(holder.paths.data / "sessions")
    holder.paths.config.write_text("llm: {}\n")
    await holder.reload(carry_session=True)
    assert holder.current.error is not None
    [open_id] = store.unsummarized()
    holder.paths.config.write_text(VALID)
    await holder.reload(carry_session=True)
    assert store.unsummarized() == []
    sessions = holder.current.sessions
    assert sessions is not None and sessions.current().id != open_id
    await holder.current.stop()


@pytest.mark.anyio
async def test_stop_keeping_session_without_open_session_returns_none(tmp_path):
    rt = await Runtime.start(write_paths(tmp_path), llm_factory=lambda c, s: FakeLLM([]))
    assert await rt.stop(keep_session=True) is None


@pytest.mark.anyio
async def test_proactive_turn_hides_switch(tmp_path):
    paths = write_paths(tmp_path)
    shutil.copytree(paths.characters / "default", paths.characters / "second")
    llm = hello_replies(2)
    holder = RuntimeHolder(paths, llm_factory=lambda c, s: llm)
    await holder.start()
    turns = holder.current.turns
    assert turns is not None
    stage = FakeClient()
    turns.subscribe(stage)
    outcome = await turns.run_proactive("[Reminder] stretch", grace_s=0)
    assert outcome is not None
    await turns.submit("hello", stage)
    await wait_for(lambda: stage.messages.count(IDLE) == 2)
    names = [{tool["function"]["name"] for tool in call[1]} for call in llm.stream_calls]
    assert "switch_character" not in names[0] and "look" not in names[0]
    assert "switch_character" in names[1]
    await holder.current.stop()


def builtin_names(rt: Runtime) -> set[str]:
    assert rt.sessions is not None
    return {spec.name for spec in rt.sessions._builtin_registry(None).loaded_specs()}


@pytest.mark.anyio
async def test_feature_off_without_calendars(tmp_path, ha_ws):
    text = f"{VALID}home_assistant:\n  url: {ha_ws.base_url}\n"
    paths = write_paths(tmp_path, config_text=text, secrets={"HA_TOKEN": ha_ws.token})
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.calendar is None and rt._calendar_task is None
    assert "scan_calendar" not in builtin_names(rt)
    await rt.stop()


@pytest.mark.anyio
async def test_calendar_scan_off_without_token(tmp_path):
    text = f"{VALID}home_assistant:\n  url: http://ha.invalid:8123\n  calendars: [calendar.work]\n"
    rt = await Runtime.start(
        write_paths(tmp_path, config_text=text), llm_factory=lambda c, s: FakeLLM([])
    )
    assert rt.error is None and rt.calendar is None
    await rt.stop()


@pytest.mark.anyio
async def test_runtime_starts_and_stops_calendar_scan(tmp_path, ha_ws):
    text = (
        f"{VALID}home_assistant:\n  url: {ha_ws.base_url}\n"
        "  calendars: [calendar.work]\n  calendar_scan_time: '03:00'\n"
    )
    paths = write_paths(tmp_path, config_text=text, secrets={"HA_TOKEN": ha_ws.token})
    rt = await Runtime.start(paths, llm_factory=lambda c, s: FakeLLM([]))
    assert rt.calendar is not None and "scan_calendar" in builtin_names(rt)
    task = rt._calendar_task
    assert task is not None and not task.done()
    await rt.stop()
    assert task.done()
