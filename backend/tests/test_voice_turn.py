import asyncio
import contextlib
import io
import time
import wave
from collections.abc import Iterator
from pathlib import Path

import yaml
from conftest import VALID, app_client, serve_speech, write_paths
from fakes import FakeLLM, Pause
from fastapi.testclient import TestClient
from fixtures.speech_server import SpeechState
from starlette.testclient import WebSocketTestSession
from test_gateway_ws import (
    BAD,
    IDLE,
    THINKING,
    WS_URL,
    Entry,
    drain,
    kinds,
    receive_until_idle,
    stage_hello,
    without_reply_text,
)

from companion import gateway, runtime
from companion.gateway import create_app
from companion.llm import Completion, TextDelta
from companion.message_time import is_stamped, strip_stamp
from companion.paths import Paths
from companion.runtime import RuntimeHolder

LISTENING = {"type": "state", "state": "listening"}
STOP = {"type": "stop"}
AUDIO_START = {"type": "audio_start", "sample_rate": 16000}
AUDIO_END = {"type": "audio_end"}
FRAMES = [b"\x01\x00" * 160, b"\x02\x00" * 160]


def voice_config(url: str) -> str:
    return (
        VALID
        + f"stt:\n  base_url: {url}\n  model: whisper-1\n"
        + f"tts:\n  base_url: {url}\n  model: tts-1\n  voice: alloy\n"
    )


@contextlib.contextmanager
def voice_app(
    tmp_path: Path, llm: FakeLLM, state: SpeechState
) -> Iterator[tuple[TestClient, Paths]]:
    """Serve the app with stt and tts pointed at the fake speech server."""
    with serve_speech(state) as url:
        paths = write_paths(tmp_path, config_text=voice_config(url))
        holder = RuntimeHolder(paths, llm_factory=lambda c, s: llm)
        client = TestClient(create_app(holder), base_url="http://127.0.0.1")
        try:
            with client:
                yield client, paths
        finally:
            # Lets a paused fake synthesis finish so the server can shut down
            state.slow.set()


def save_same_config(client: TestClient, paths: Paths) -> None:
    config = yaml.safe_load(paths.config.read_text())
    response = client.put("/api/settings/config", json={"config": config})
    assert response.status_code == 200


def speak(ws: WebSocketTestSession, frames: list[bytes] = FRAMES) -> None:
    ws.send_json(AUDIO_START)
    for frame in frames:
        ws.send_bytes(frame)
    ws.send_json(AUDIO_END)


def squash_bytes(entries: list[Entry]) -> list[str]:
    """Return the entry kinds with each run of binary frames as one entry."""
    result: list[str] = []
    for kind in kinds(entries):
        if kind == "bytes" and result and result[-1] == "bytes":
            continue
        result.append(kind)
    return result


def test_voice_turn_end_to_end(tmp_path):
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("It is noon."), Completion("It is noon.", [])]])
    with voice_app(tmp_path, llm, state) as (client, _), client.websocket_connect(WS_URL) as a:
        stage_hello(a, "Desk")
        speak(a)
        got = without_reply_text(receive_until_idle(a))
        assert got[:3] == [
            LISTENING,
            THINKING,
            {"type": "transcript", "text": "what time is it"},
        ]
        assert squash_bytes(got[3:]) == ["segment", "bytes", "segment_end", "timing", "state"]
        timing = got[-2]
        assert isinstance(timing, dict) and isinstance(timing["stt_ms"], int)
        assert all(isinstance(timing[key], int) for key in ("first_token_ms", "total_ms"))
    [upload] = state.uploads
    with wave.open(io.BytesIO(upload)) as wav:
        assert wav.getframerate() == 16000 and wav.getnchannels() == 1
        assert wav.readframes(wav.getnframes()) == b"".join(FRAMES)
    assert state.fields[0]["model"] == "whisper-1"
    messages, _ = llm.stream_calls[0]
    assert messages[-1]["role"] == "user" and is_stamped(messages[-1]["content"])
    assert strip_stamp(messages[-1]["content"]) == "what time is it"


def test_empty_transcript_goes_idle(tmp_path):
    state = SpeechState(transcript="")
    llm = FakeLLM([])
    with voice_app(tmp_path, llm, state) as (client, _), client.websocket_connect(WS_URL) as a:
        stage_hello(a, "Desk")
        speak(a)
        assert receive_until_idle(a) == [
            LISTENING,
            THINKING,
            {"type": "transcript", "text": ""},
            IDLE,
        ]
        assert drain(a) == []
    assert len(state.uploads) == 1
    assert llm.stream_calls == []


def test_stt_missing_gives_a_notice(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as a:
        assert stage_hello(a, "Desk") == [{"type": "notice", "message": runtime.VOICE_MISSING}]
        a.send_json(AUDIO_START)
        assert a.receive_json() == {"type": "notice", "message": runtime.STT_MISSING}
        a.send_bytes(FRAMES[0])
        a.send_json(AUDIO_END)
        assert drain(a) == []


def test_no_voice_notice_when_voice_is_configured(tmp_path):
    with (
        voice_app(tmp_path, FakeLLM([]), SpeechState()) as (client, _),
        client.websocket_connect(WS_URL) as a,
    ):
        assert stage_hello(a, "Desk") == []


def test_double_wake_stand_down(tmp_path, monkeypatch):
    # A long window keeps the two starts inside it however slow the test runs
    monkeypatch.setattr(runtime, "DOUBLE_WAKE_SECONDS", 60)
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("It is noon."), Completion("It is noon.", [])]])
    with (
        voice_app(tmp_path, llm, state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        a.send_json(AUDIO_START)
        assert a.receive_json() == LISTENING
        speak(b, [b"\x09\x00" * 160])
        assert b.receive_json() == {"type": "stand_down"}
        assert drain(b) == []
        a.send_bytes(FRAMES[0])
        a.send_json(AUDIO_END)
        got = without_reply_text(receive_until_idle(a))
        assert got[:2] == [THINKING, {"type": "transcript", "text": "what time is it"}]
        assert squash_bytes(got[2:]) == [
            "segment",
            "bytes",
            "segment_end",
            "timing",
            "state",
        ]
        assert drain(b) == [{"type": "reply_text", "delta": "It is noon."}]
    [upload] = state.uploads
    with wave.open(io.BytesIO(upload)) as wav:
        assert wav.readframes(wav.getnframes()) == FRAMES[0]


def test_audio_start_after_window_cancels(tmp_path, monkeypatch):
    # A zero window makes the second start fall outside it
    monkeypatch.setattr(runtime, "DOUBLE_WAKE_SECONDS", 0)
    gate = asyncio.Event()
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)]])
    with (
        voice_app(tmp_path, llm, state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        speak(a)
        assert a.receive_json() == LISTENING
        assert a.receive_json() == THINKING
        assert a.receive_json() == {"type": "transcript", "text": "what time is it"}
        assert a.receive_json() == {"type": "reply_text", "delta": "Wait"}
        b.send_json(AUDIO_START)
        assert a.receive_json() == STOP
        assert a.receive_json() == IDLE
        assert b.receive_json() == {"type": "reply_text", "delta": "Wait"}
        assert b.receive_json() == LISTENING
        assert not gate.is_set()


def test_text_while_listening(tmp_path):
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("Hi."), Completion("Hi.", [])]])
    with (
        voice_app(tmp_path, llm, state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        assert c.receive_json() == IDLE
        a.send_json(AUDIO_START)
        assert a.receive_json() == LISTENING
        c.send_json({"type": "text", "text": "hello"})
        assert receive_until_idle(c) == [THINKING, {"type": "reply_text", "delta": "Hi."}, IDLE]
        assert a.receive_json() == IDLE
        a.send_bytes(FRAMES[0])
        a.send_json(AUDIO_END)
        assert drain(a) == [{"type": "reply_text", "delta": "Hi."}, IDLE]
    assert state.uploads == []
    assert len(llm.stream_calls) == 1


def test_cancel_while_listening_ends_utterance(tmp_path):
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("It is noon."), Completion("It is noon.", [])]])
    with (
        voice_app(tmp_path, llm, state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        assert c.receive_json() == IDLE
        a.send_json(AUDIO_START)
        assert a.receive_json() == LISTENING
        a.send_bytes(FRAMES[0])
        a.send_json({"type": "cancel"})
        assert a.receive_json() == IDLE
        a.send_bytes(FRAMES[1])
        a.send_json(AUDIO_END)
        assert drain(a) == []
        assert drain(c) == []
        assert state.uploads == []
        assert llm.stream_calls == []
        speak(a)
        got = without_reply_text(receive_until_idle(a))
        assert got[:3] == [
            LISTENING,
            THINKING,
            {"type": "transcript", "text": "what time is it"},
        ]
    [upload] = state.uploads
    with wave.open(io.BytesIO(upload)) as wav:
        assert wav.readframes(wav.getnframes()) == b"".join(FRAMES)


def test_cancel_while_listening_frees_the_other_device(tmp_path, monkeypatch):
    # A zero window keeps the second device's start from standing down
    monkeypatch.setattr(runtime, "DOUBLE_WAKE_SECONDS", 0)
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("It is noon."), Completion("It is noon.", [])]])
    with (
        voice_app(tmp_path, llm, state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        a.send_json(AUDIO_START)
        assert a.receive_json() == LISTENING
        a.send_json({"type": "cancel"})
        assert a.receive_json() == IDLE
        speak(b)
        assert receive_until_idle(b)[:2] == [LISTENING, THINKING]
        assert drain(a) == [{"type": "reply_text", "delta": "It is noon."}]
    assert len(llm.stream_calls) == 1


def test_cancel_without_utterance_sends_nothing(tmp_path):
    state = SpeechState()
    with (
        voice_app(tmp_path, FakeLLM([]), state) as (client, _),
        client.websocket_connect(WS_URL) as a,
    ):
        stage_hello(a, "Desk")
        a.send_json({"type": "cancel"})
        assert drain(a) == []
        a.send_json(AUDIO_END)
        assert a.receive_json() == BAD


def test_utterance_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_UTTERANCE_BYTES", 640)
    state = SpeechState(transcript="what time is it")
    with (
        voice_app(tmp_path, FakeLLM([]), state) as (client, _),
        client.websocket_connect(WS_URL) as a,
    ):
        stage_hello(a, "Desk")
        speak(a, [b"\x01\x00" * 160] * 5)
        assert receive_until_idle(a) == [
            LISTENING,
            {"type": "error", "message": "utterance too long"},
            IDLE,
        ]
        assert drain(a) == []
        a.send_json(AUDIO_START)
        assert a.receive_json() == LISTENING
    assert state.uploads == []


class RecordingBuffer(bytearray):
    """An utterance buffer that remembers the most bytes it ever held."""

    largest = 0

    def __iadd__(self, data):
        result = super().__iadd__(data)
        RecordingBuffer.largest = max(RecordingBuffer.largest, len(self))
        return result


def test_oversized_frame_is_not_buffered(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_UTTERANCE_BYTES", 640)
    monkeypatch.setattr(gateway, "bytearray", RecordingBuffer, raising=False)
    RecordingBuffer.largest = 0
    state = SpeechState(transcript="what time is it")
    with (
        voice_app(tmp_path, FakeLLM([]), state) as (client, _),
        client.websocket_connect(WS_URL) as a,
    ):
        stage_hello(a, "Desk")
        speak(a, [b"\x01\x00" * 321])
        assert receive_until_idle(a) == [
            LISTENING,
            {"type": "error", "message": "utterance too long"},
            IDLE,
        ]
        assert drain(a) == []
    assert RecordingBuffer.largest == 0
    assert state.uploads == []


def test_utterance_at_cap_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_UTTERANCE_BYTES", 640)
    state = SpeechState(transcript="")
    with (
        voice_app(tmp_path, FakeLLM([]), state) as (client, _),
        client.websocket_connect(WS_URL) as a,
    ):
        stage_hello(a, "Desk")
        speak(a)
        assert receive_until_idle(a) == [
            LISTENING,
            THINKING,
            {"type": "transcript", "text": ""},
            IDLE,
        ]
    assert len(state.uploads) == 1


def test_frames_without_start_and_from_chat_client(tmp_path):
    state = SpeechState()
    with (
        voice_app(tmp_path, FakeLLM([]), state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        assert c.receive_json() == IDLE
        a.send_bytes(FRAMES[0])
        assert a.receive_json() == BAD
        c.send_json(AUDIO_START)
        assert c.receive_json() == {
            "type": "error",
            "message": "audio_start needs hello with stage: true",
        }
        c.send_bytes(FRAMES[0])
        assert c.receive_json() == BAD
        c.send_json(AUDIO_END)
        assert c.receive_json() == BAD
    assert state.uploads == []


def test_cancel_mid_synthesis(tmp_path):
    state = SpeechState(transcript="read it slowly")
    reply = "SLOW reply here."
    llm = FakeLLM([[TextDelta(reply), Completion(reply, [])]])
    with voice_app(tmp_path, llm, state) as (client, _), client.websocket_connect(WS_URL) as a:
        stage_hello(a, "Desk")
        speak(a)
        deadline = time.monotonic() + 5
        while not state.inputs:
            assert time.monotonic() < deadline, "synthesis did not start"
            time.sleep(0.01)
        a.send_json({"type": "cancel"})
        got = receive_until_idle(a)
        assert got[:3] == [
            LISTENING,
            THINKING,
            {"type": "transcript", "text": "read it slowly"},
        ]
        assert got[-2:] == [STOP, IDLE]
        assert "segment_end" not in kinds(got)
        state.slow.set()
        assert drain(a) == []
    assert state.inputs == [reply]


CHARACTER = {"type": "character", "id": "default"}


def test_reload_during_voice_turn(tmp_path):
    gate = asyncio.Event()
    state = SpeechState(transcript="what time is it")
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)]])
    with voice_app(tmp_path, llm, state) as (client, paths), client.websocket_connect(WS_URL) as a:
        stage_hello(a, "Desk")
        speak(a)
        assert a.receive_json() == LISTENING
        assert a.receive_json() == THINKING
        assert a.receive_json() == {"type": "transcript", "text": "what time is it"}
        assert a.receive_json() == {"type": "reply_text", "delta": "Wait"}
        save_same_config(client, paths)
        assert a.receive_json() == STOP
        assert a.receive_json() == IDLE
        assert a.receive_json() == CHARACTER
        a.send_json(AUDIO_START)
        assert a.receive_json() == LISTENING
        a.send_bytes(FRAMES[0])
        save_same_config(client, paths)
        a.send_json(AUDIO_END)
        assert drain(a) == [CHARACTER, IDLE]
    assert len(state.uploads) == 1
    assert len(llm.stream_calls) == 1
    assert not gate.is_set()


def test_chat_cancel_stops_device_still_playing(tmp_path):
    state = SpeechState()
    llm = FakeLLM([[TextDelta("It is noon."), Completion("It is noon.", [])]])
    with (
        voice_app(tmp_path, llm, state) as (client, _),
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        assert c.receive_json() == IDLE
        a.send_json({"type": "text", "text": "what time is it"})
        assert squash_bytes(without_reply_text(receive_until_idle(a)))[-1] == "state"
        assert receive_until_idle(c)[-1] == IDLE
        c.send_json({"type": "cancel"})
        assert a.receive_json() == STOP
        c.send_json({"type": "cancel"})
        assert drain(c) == []
        assert drain(a) == []
