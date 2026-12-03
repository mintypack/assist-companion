import asyncio
import json
import logging
import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from conftest import VALID, app_client, app_client_with_paths, serve_speech, write_paths
from fakes import DEFAULT_AUDIO, FakeLLM, FakeSynthesizer, Pause
from fastapi import WebSocket
from fastapi.testclient import TestClient
from fixtures.ha_ws_server import FakeHaServer
from fixtures.speech_server import SpeechState
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from companion import gateway, runtime
from companion.gateway import create_app, parse_message
from companion.llm import Completion, TextDelta, ToolCall
from companion.runtime import RuntimeHolder
from companion.sessions import SessionStore

IDLE = {"type": "state", "state": "idle"}
THINKING = {"type": "state", "state": "thinking"}
WS_URL = "ws://127.0.0.1/ws"
BAD = {"type": "error", "message": "bad message"}


def test_text_turn_over_websocket(tmp_path):
    with (
        app_client(tmp_path, FakeLLM([[TextDelta("Hi"), Completion("Hi", [])]])) as client,
        client.websocket_connect(WS_URL) as ws,
    ):
        assert ws.receive_json() == {"type": "state", "state": "idle"}
        ws.send_json({"type": "text", "text": "hello"})
        got = [ws.receive_json() for _ in range(3)]
        assert got == [
            {"type": "state", "state": "thinking"},
            {"type": "reply_text", "delta": "Hi"},
            {"type": "state", "state": "idle"},
        ]


def test_bad_message_keeps_connection(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        ws.send_text("not json")
        assert ws.receive_json() == BAD
        ws.send_json({"type": "nope"})
        assert ws.receive_json()["type"] == "error"


def test_malformed_messages_are_rejected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        for message in (
            [1, 2],
            {"type": "text"},
            {"type": "text", "text": ""},
            {"type": "text", "text": 5},
            {"type": "hello", "device": 3},
        ):
            ws.send_json(message)
            assert ws.receive_json() == BAD
        ws.send_bytes(b"\x00\x01")
        assert ws.receive_json() == BAD


def test_hello_is_accepted_silently(tmp_path):
    llm = FakeLLM([[Completion("ok", [])]])
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        ws.send_json({"type": "hello", "device": "tablet"})
        ws.send_json({"type": "hello"})
        ws.send_json({"type": "text", "text": "hi"})
        assert ws.receive_json() == THINKING


def test_unconfigured_backend_explains(tmp_path):
    with (
        app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client,
        client.websocket_connect(WS_URL) as ws,
    ):
        assert ws.receive_json() == IDLE
        error = ws.receive_json()
        assert error["type"] == "error"
        assert error["message"].startswith("Backend is not configured: ")
        assert error["message"].endswith(". Open /settings.")
        ws.send_json({"type": "cancel"})
        ws.send_json({"type": "text", "text": "hello"})
        assert ws.receive_json() == error


def test_chat_page_served(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "<title>" in page.text
        assert 'message.type === "card"' in page.text


def test_all_clients_share_the_conversation(tmp_path):
    llm = FakeLLM([[TextDelta("Hi"), Completion("Hi", [])]])
    with (
        app_client(tmp_path, llm) as client,
        client.websocket_connect(WS_URL) as first,
        client.websocket_connect(WS_URL) as second,
    ):
        first.receive_json()
        second.receive_json()
        first.send_json({"type": "text", "text": "hello"})
        expected = [THINKING, {"type": "reply_text", "delta": "Hi"}, IDLE]
        assert [first.receive_json() for _ in range(3)] == expected
        assert [second.receive_json() for _ in range(3)] == expected


def test_cancel_stops_turn(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("slow"), Pause(gate)]])
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        ws.send_json({"type": "text", "text": "hello"})
        assert ws.receive_json() == THINKING
        assert ws.receive_json() == {"type": "reply_text", "delta": "slow"}
        ws.send_json({"type": "cancel"})
        assert ws.receive_json() == IDLE
        assert not gate.is_set()


def test_reload_resubscribes_open_sockets(tmp_path):
    llm = FakeLLM([[Completion("one", [])], [TextDelta("two"), Completion("two", [])]])
    client, paths = app_client_with_paths(tmp_path, llm)
    with client, client.websocket_connect(WS_URL) as ws:
        holder = client.app.state.holder  # type: ignore[attr-defined]
        assert client.portal is not None
        ws.receive_json()
        ws.send_json({"type": "text", "text": "a"})
        assert [ws.receive_json() for _ in range(2)] == [THINKING, IDLE]

        paths.config.write_text("llm: {}\n")
        client.portal.call(holder.reload)
        error = ws.receive_json()
        assert error["message"].startswith("Backend is not configured: ")
        ws.send_json({"type": "text", "text": "b"})
        assert ws.receive_json() == error

        paths.config.write_text(VALID)
        client.portal.call(holder.reload)
        assert ws.receive_json() == {"type": "character", "id": "default"}
        ws.send_json({"type": "text", "text": "c"})
        got = [ws.receive_json() for _ in range(3)]
        assert got == [THINKING, {"type": "reply_text", "delta": "two"}, IDLE]


def test_reload_tells_open_sockets_the_active_character(tmp_path):
    client, _ = app_client_with_paths(tmp_path, FakeLLM([]))
    with client, client.websocket_connect(WS_URL) as ws:
        holder = client.app.state.holder  # type: ignore[attr-defined]
        assert client.portal is not None
        assert ws.receive_json() == IDLE
        client.portal.call(holder.reload)
        assert ws.receive_json() == {"type": "character", "id": "default"}
        ws.send_json({"type": "probe"})
        assert ws.receive_json() == {"type": "error", "message": "bad message"}


class StalledSocket:
    async def send_json(self, message: dict[str, Any]) -> None:
        await asyncio.Event().wait()


@pytest.mark.anyio
async def test_stalled_client_send_times_out(monkeypatch):
    monkeypatch.setattr(gateway, "SEND_TIMEOUT_SECONDS", 0.05)
    connection = gateway.Connection(cast(WebSocket, StalledSocket()))
    with pytest.raises(TimeoutError):
        await connection.send(IDLE)
    assert connection.broken.is_set()


def test_same_origin_socket_is_accepted(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        for origin in ("http://127.0.0.1", "http://127.0.0.1:80"):
            with client.websocket_connect(WS_URL, headers={"origin": origin}) as ws:
                assert ws.receive_json() == IDLE


def test_socket_without_origin_is_accepted(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE


def test_cross_origin_socket_is_rejected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        for origin in ("http://evil.example", "http://127.0.0.1:8080", "null"):
            with (
                pytest.raises(WebSocketDisconnect) as info,
                client.websocket_connect(WS_URL, headers={"origin": origin}),
            ):
                pass
            assert info.value.code == 1008


def test_ip_and_localhost_hosts_are_allowed(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        for host in ("192.168.1.10:8765", "localhost:8765", "LOCALHOST", "[::1]:8765"):
            assert client.get("/", headers={"host": host}).status_code == 200
            with client.websocket_connect(WS_URL, headers={"host": host}) as ws:
                assert ws.receive_json() == IDLE


def test_untrusted_host_is_rejected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        for host in ("evil.example:8765", "nas.local", ""):
            assert client.get("/", headers={"host": host}).status_code == 421
            with (
                pytest.raises(WebSocketDisconnect) as info,
                client.websocket_connect(WS_URL, headers={"host": host}),
            ):
                pass
            assert info.value.code == 1008


def test_rebinding_with_matching_origin_is_rejected(tmp_path):
    headers = {"host": "evil.example:8765", "origin": "http://evil.example:8765"}
    with app_client(tmp_path, FakeLLM([])) as client:
        with (
            pytest.raises(WebSocketDisconnect) as info,
            client.websocket_connect(WS_URL, headers=headers),
        ):
            pass
        assert info.value.code == 1008


def test_listed_host_is_allowed(tmp_path):
    config = VALID + "allowed_hosts:\n  - NAS.local\n"
    with app_client(tmp_path, FakeLLM([]), config_text=config) as client:
        assert client.get("/", headers={"host": "nas.local:8765"}).status_code == 200
        assert client.get("/", headers={"host": "other.local"}).status_code == 421
        headers = {"host": "nas.local:8765", "origin": "http://nas.local:8765"}
        with client.websocket_connect(WS_URL, headers=headers) as ws:
            assert ws.receive_json() == IDLE


def test_error_runtime_allows_only_ip_and_localhost(tmp_path):
    config = "llm: {}\nallowed_hosts: [nas.local]\n"
    with app_client(tmp_path, FakeLLM([]), config_text=config) as client:
        assert client.get("/", headers={"host": "127.0.0.1:8765"}).status_code == 200
        assert client.get("/", headers={"host": "nas.local"}).status_code == 421


def test_error_runtime_keeps_parsed_allowed_hosts(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_KEY", raising=False)
    config = VALID.replace('api_key: ""', "api_key: ${LLM_KEY}") + "allowed_hosts: [nas.local]\n"
    holder = RuntimeHolder(write_paths(tmp_path, config_text=config))
    with TestClient(create_app(holder), base_url="http://127.0.0.1") as client:
        assert holder.current.error == "Secret LLM_KEY is not set"
        assert client.get("/settings", headers={"host": "nas.local"}).status_code == 200
        assert client.get("/", headers={"host": "other.local"}).status_code == 421


UNAUTHORIZED = 4401


def test_token_hello_opens_the_socket(tmp_path, monkeypatch):
    monkeypatch.setenv("WS_TOKEN", "s3cret")
    llm = FakeLLM([[Completion("ok", [])]])
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as ws:
        ws.send_json({"type": "hello", "device": "tablet", "token": "s3cret"})
        assert ws.receive_json() == IDLE
        ws.send_json({"type": "text", "text": "hi"})
        assert ws.receive_json() == THINKING


@pytest.mark.parametrize(
    "first",
    [
        {"type": "hello", "token": "wrong"},
        {"type": "hello"},
        {"type": "text", "text": "hi"},
        {"type": "hello", "token": 5},
    ],
)
def test_socket_without_valid_token_is_closed(tmp_path, monkeypatch, first):
    monkeypatch.setenv("WS_TOKEN", "s3cret")
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.send_json(first)
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
        assert info.value.code == UNAUTHORIZED


def test_silent_client_is_closed_when_token_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("WS_TOKEN", "s3cret")
    monkeypatch.setattr(gateway, "AUTH_TIMEOUT_SECONDS", 0.05)
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
        assert info.value.code == UNAUTHORIZED


def test_token_is_ignored_when_not_set(tmp_path):
    llm = FakeLLM([[Completion("ok", [])]])
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        ws.send_json({"type": "hello", "token": "anything"})
        ws.send_json({"type": "hello", "token": 5})
        assert ws.receive_json() == BAD
        ws.send_json({"type": "text", "text": "hi"})
        assert ws.receive_json() == THINKING


Entry = dict[str, Any] | tuple[str, int]


def stage_hello(ws: WebSocketTestSession, name: str) -> list[dict[str, Any]]:
    """Read the connect idle, make the socket a stage device, and return what arrives meanwhile."""
    assert ws.receive_json() == IDLE
    ws.send_json({"type": "hello", "device": name, "stage": True})
    ws.send_text("probe")
    received: list[dict[str, Any]] = []
    while (message := ws.receive_json()) != BAD:
        received.append(message)
    return received


def receive_until_idle(ws: WebSocketTestSession) -> list[Entry]:
    entries: list[Entry] = []
    while True:
        frame = ws.receive()
        data = frame.get("bytes")
        if data is not None:
            entries.append(("bytes", len(data)))
            continue
        message = json.loads(frame["text"])
        entries.append(message)
        if message == IDLE:
            return entries


def drain(ws: WebSocketTestSession) -> list[Entry]:
    """Return everything the socket received before a probe sent now is answered."""
    ws.send_text("probe")
    entries: list[Entry] = []
    while True:
        frame = ws.receive()
        data = frame.get("bytes")
        if data is not None:
            entries.append(("bytes", len(data)))
            continue
        message = json.loads(frame["text"])
        if message == BAD:
            return entries
        entries.append(message)


def without_reply_text(entries: list[Entry]) -> list[Entry]:
    return [e for e in entries if not (isinstance(e, dict) and e["type"] == "reply_text")]


def kinds(entries: list[Entry]) -> list[str]:
    return [e["type"] if isinstance(e, dict) else e[0] for e in entries]


def test_stage_text_turn_is_spoken_on_that_device_only(tmp_path):
    llm = FakeLLM([[TextDelta("Hello there."), Completion("Hello there.", [])]])
    synthesizer = FakeSynthesizer()
    with (
        app_client(tmp_path, llm, synthesizer=synthesizer) as client,
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        assert c.receive_json() == IDLE
        a.send_json({"type": "text", "text": "hello"})
        got = without_reply_text(receive_until_idle(a))
        assert kinds(got) == ["state", "segment", "bytes", "segment_end", "timing", "state"]
        assert got[0] == THINKING
        assert got[1] == {
            "type": "segment",
            "id": 1,
            "text": "Hello there.",
            "emotion": "neutral",
            "cards": [],
            "sample_rate": 22050,
            "audio": True,
        }
        assert got[2] == ("bytes", len(DEFAULT_AUDIO))
        assert got[3] == {"type": "segment_end", "id": 1}
        assert receive_until_idle(c) == [
            THINKING,
            {"type": "reply_text", "delta": "Hello there."},
            IDLE,
        ]
        assert drain(b) == [{"type": "reply_text", "delta": "Hello there."}]
        assert synthesizer.calls == ["Hello there."]


def test_reply_text_is_cleaned(tmp_path):
    llm = FakeLLM([[TextDelta("[joy] Hi."), Completion("[joy] Hi.", [])]])
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as c:
        assert c.receive_json() == IDLE
        c.send_json({"type": "text", "text": "hello"})
        got = receive_until_idle(c)
        deltas = [e["delta"] for e in got if isinstance(e, dict) and e["type"] == "reply_text"]
        assert "".join(deltas) == "Hi."


def test_working_state_only_to_device(tmp_path):
    call = ToolCall("t1", "get_datetime", "{}")
    llm = FakeLLM([[Completion("", [call])], [TextDelta("Done."), Completion("Done.", [])]])
    with (
        app_client(tmp_path, llm) as client,
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        assert c.receive_json() == IDLE
        a.send_json({"type": "text", "text": "time?"})
        got = receive_until_idle(a)
        states = [e["state"] for e in got if isinstance(e, dict) and e["type"] == "state"]
        assert states == ["thinking", "working", "thinking", "idle"]
        assert receive_until_idle(c) == [
            THINKING,
            {"type": "tool", "name": "get_datetime", "status": "start"},
            {"type": "tool", "name": "get_datetime", "status": "done"},
            {"type": "reply_text", "delta": "Done."},
            IDLE,
        ]


def test_card_broadcast_and_reveal(tmp_path):
    arguments = {"type": "list", "title": "Todo", "data": {"items": [{"text": "milk"}]}}
    call = ToolCall("t1", "show_card", json.dumps(arguments))
    llm = FakeLLM(
        [[Completion("", [call])], [TextDelta("Here [card]."), Completion("Here [card].", [])]]
    )
    card = {
        "type": "card",
        "id": "c1",
        "card_type": "list",
        "title": "Todo",
        "subtitle": None,
        "data": {"items": [{"text": "milk"}]},
        "text": "Todo\n- milk",
    }
    with (
        app_client(tmp_path, llm) as client,
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        assert c.receive_json() == IDLE
        a.send_json({"type": "text", "text": "list?"})
        got = receive_until_idle(a)
        assert card in got
        [segment] = [e for e in got if isinstance(e, dict) and e["type"] == "segment"]
        assert segment["text"] == "Here." and segment["cards"] == ["c1"]
        assert card in receive_until_idle(c)
        assert card in drain(b)


def test_chat_turn_not_spoken(tmp_path):
    llm = FakeLLM([[TextDelta("Hello there."), Completion("Hello there.", [])]])
    synthesizer = FakeSynthesizer()
    with (
        app_client(tmp_path, llm, synthesizer=synthesizer) as client,
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
        client.websocket_connect(WS_URL) as c,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        assert c.receive_json() == IDLE
        c.send_json({"type": "text", "text": "hello"})
        assert receive_until_idle(c) == [
            THINKING,
            {"type": "reply_text", "delta": "Hello there."},
            IDLE,
        ]
        assert drain(a) == [{"type": "reply_text", "delta": "Hello there."}]
        assert drain(b) == [{"type": "reply_text", "delta": "Hello there."}]
        assert synthesizer.calls == []


def test_cross_device_cancel_sends_stop(tmp_path):
    gate = asyncio.Event()
    llm = FakeLLM([[TextDelta("Wait"), Pause(gate)], [TextDelta("Sure."), Completion("Sure.", [])]])
    with (
        app_client(tmp_path, llm, synthesizer=FakeSynthesizer()) as client,
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
    ):
        stage_hello(a, "Desk")
        stage_hello(b, "Kitchen")
        a.send_json({"type": "text", "text": "first"})
        assert a.receive_json() == THINKING
        assert a.receive_json() == {"type": "reply_text", "delta": "Wait"}
        b.send_json({"type": "text", "text": "second"})
        assert a.receive_json() == {"type": "stop"}
        assert a.receive_json() == IDLE
        got = receive_until_idle(b)
        assert got[0] == {"type": "reply_text", "delta": "Wait"}
        assert kinds(without_reply_text(got[1:])) == [
            "state",
            "segment",
            "bytes",
            "segment_end",
            "timing",
            "state",
        ]
        assert drain(a) == [{"type": "reply_text", "delta": "Sure."}]
        assert not gate.is_set()


def test_device_disconnect_mid_turn(tmp_path, caplog):
    state = SpeechState()
    reply = "SLOW reply here."
    llm = FakeLLM([[TextDelta(reply), Completion(reply, [])]])
    with serve_speech(state) as url:
        config = VALID + f"tts:\n  base_url: {url}\n  model: tts-1\n  voice: alloy\n"
        paths = write_paths(tmp_path, config_text=config)
        holder = RuntimeHolder(paths, llm_factory=lambda c, s: llm)
        client = TestClient(create_app(holder), base_url="http://127.0.0.1")
        clients = client.app.state.clients  # type: ignore[attr-defined]
        with (
            caplog.at_level(logging.INFO),
            client,
            client.websocket_connect(WS_URL) as c,
        ):
            assert c.receive_json() == IDLE
            with client.websocket_connect(WS_URL) as a:
                stage_hello(a, "Desk")
                a.send_json({"type": "text", "text": "hello"})
                deadline = time.monotonic() + 5
                while not state.inputs:
                    assert time.monotonic() < deadline, "synthesis did not start"
                    time.sleep(0.01)
            deadline = time.monotonic() + 5
            while len(clients) > 1:
                assert time.monotonic() < deadline, "device socket did not close"
                time.sleep(0.01)
            state.slow.set()
            assert receive_until_idle(c) == [THINKING, {"type": "reply_text", "delta": reply}, IDLE]
            store = SessionStore(paths.data / "sessions")
            [session_id] = store.unsummarized()
            assert store.read(session_id)[-1] == {"role": "assistant", "content": reply}
    assert state.inputs == [reply]
    assert any("device is gone" in r.getMessage() for r in caplog.records)
    assert [r for r in caplog.records if r.exc_info] == []


def test_token_hello_sets_stage(tmp_path, monkeypatch):
    monkeypatch.setenv("WS_TOKEN", "s3cret")
    llm = FakeLLM([[TextDelta("Hello there."), Completion("Hello there.", [])]])
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as ws:
        ws.send_json({"type": "hello", "device": "Desk", "stage": True, "token": "s3cret"})
        assert ws.receive_json() == IDLE
        assert ws.receive_json() == {"type": "notice", "message": runtime.VOICE_MISSING}
        ws.send_json({"type": "text", "text": "hi"})
        got = receive_until_idle(ws)
        [segment] = [e for e in got if isinstance(e, dict) and e["type"] == "segment"]
        assert segment["text"] == "Hello there." and segment["audio"] is False


def test_unconfigured_backend_ignores_refused_audio(tmp_path):
    with (
        app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client,
        client.websocket_connect(WS_URL) as ws,
    ):
        [error] = stage_hello(ws, "Desk")
        ws.send_json({"type": "audio_start", "sample_rate": 16000})
        assert ws.receive_json() == error
        ws.send_bytes(b"\x00\x00" * 160)
        ws.send_json({"type": "audio_end"})
        assert drain(ws) == []


def test_hello_stage_must_be_bool(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        ws.send_json({"type": "hello", "stage": "yes"})
        assert ws.receive_json() == BAD


@pytest.mark.parametrize(
    ("message", "accepted"),
    [
        ({"type": "audio_start", "sample_rate": 16000}, True),
        ({"type": "audio_start"}, False),
        ({"type": "audio_start", "sample_rate": 8000}, False),
        ({"type": "audio_start", "sample_rate": 16000.0}, False),
        ({"type": "audio_start", "sample_rate": "16000"}, False),
        ({"type": "audio_end"}, True),
    ],
)
def test_parse_audio_messages(message, accepted):
    assert (parse_message(json.dumps(message)) is not None) is accepted


def reminder_items(message: dict[str, Any]) -> list[str]:
    assert message["type"] == "reminders"
    return [item["text"] for item in message["items"]]


@pytest.mark.reminder_frames
def test_reminders_list_sent_on_connect(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        message = ws.receive_json()
        assert message["type"] == "reminders"
        assert message["items"] == []
        assert isinstance(message["now"], str)


@pytest.mark.reminder_frames
def test_reminders_list_sent_again_after_reload(tmp_path):
    client = app_client(tmp_path, FakeLLM([]))
    with client, client.websocket_connect(WS_URL) as ws:
        holder = client.app.state.holder  # type: ignore[attr-defined]
        assert client.portal is not None
        assert ws.receive_json() == IDLE
        assert ws.receive_json()["type"] == "reminders"
        client.portal.call(holder.reload)
        assert ws.receive_json() == {"type": "character", "id": "default"}
        assert ws.receive_json()["type"] == "reminders"


def test_hello_app_flag_is_stored_and_bad_type_rejected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        ws.send_json({"type": "hello", "stage": True, "app": True})
        assert ws.receive_json() == {"type": "notice", "message": runtime.VOICE_MISSING}
        ws.send_json({"type": "hello", "app": "yes"})
        assert ws.receive_json() == BAD
    assert gateway.parse_message('{"type":"hello","app":true}') is not None
    assert gateway.parse_message('{"type":"hello"}') is not None
    assert gateway.parse_message('{"type":"hello","app":1}') is None


@pytest.mark.anyio
async def test_apply_hello_sets_app_from_hello():
    connection = gateway.Connection(cast(WebSocket, None))
    assert connection.app is False
    connection.apply_hello({"type": "hello", "app": True})
    assert connection.app is True
    connection.apply_hello({"type": "hello"})
    assert connection.app is False


@pytest.mark.anyio
async def test_hello_camera_flag():
    connection = gateway.Connection(cast(WebSocket, None))
    assert connection.camera is False
    connection.apply_hello({"type": "hello", "camera": True})
    assert connection.camera is True
    connection.apply_hello({"type": "hello"})
    assert connection.camera is False
    assert gateway.parse_message('{"type":"hello","camera":1}') is None


def look_result(**extra):
    message = {"type": "look_result", "id": "l1", "photos": [{"camera": "front", "jpeg": "AAAA"}]}
    return json.dumps({**message, **extra})


def test_look_result_parses():
    assert parse_message(look_result()) is not None
    both = [{"camera": "front", "jpeg": "AA"}, {"camera": "back", "jpeg": "BB"}]
    assert parse_message(look_result(photos=both)) is not None
    assert parse_message(look_result(photos=[])) is not None
    errors = [{"camera": "back", "message": "busy"}]
    assert parse_message(look_result(errors=errors)) is not None


def test_look_result_rejects_bad_camera_and_oversize_photo():
    assert parse_message(look_result(photos=[{"camera": "side", "jpeg": "AA"}])) is None
    assert parse_message(look_result(photos=[{"camera": "front", "jpeg": "A" * 3_000_000}])) is None
    limit = -(-2_000_000 // 3) * 4
    assert parse_message(look_result(photos=[{"camera": "front", "jpeg": "A" * limit}])) is not None
    assert parse_message(look_result(id=" ")) is None
    assert parse_message(look_result(photos="x")) is None
    three = [{"camera": "front", "jpeg": "AA"}] * 3
    assert parse_message(look_result(photos=three)) is None
    assert parse_message(look_result(errors=[{"camera": "side", "message": "x"}])) is None
    assert parse_message(look_result(errors=[{"camera": "back", "message": 1}])) is None


@pytest.mark.anyio
async def test_look_result_goes_to_the_broker():
    class Broker:
        def __init__(self):
            self.calls = []

        def resolve(self, client, message):
            self.calls.append((client, message))

    broker = Broker()
    connection = gateway.Connection(cast(WebSocket, None))
    connection._runtime = cast(Any, SimpleNamespace(look=broker))
    await connection.handle(look_result())
    assert len(broker.calls) == 1
    assert broker.calls[0][0] is connection
    assert broker.calls[0][1]["id"] == "l1"
    connection._runtime = cast(Any, SimpleNamespace(look=None))
    await connection.handle(look_result())
    connection._runtime = None
    await connection.handle(look_result())
    assert len(broker.calls) == 1


def test_look_over_websocket(tmp_path):
    llm = FakeLLM(
        [
            [Completion("", [ToolCall("t1", "look", "{}")])],
            [TextDelta("A cup."), Completion("A cup.", [])],
        ]
    )
    with app_client(tmp_path, llm) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        ws.send_json({"type": "hello", "stage": True, "app": True, "camera": True})
        assert ws.receive_json()["type"] == "notice"
        ws.send_json({"type": "text", "text": "look at this"})
        while (message := ws.receive_json())["type"] != "look":
            pass
        assert message["countdown_s"] == 3
        photos = [{"camera": "front", "jpeg": "AAAA"}]
        ws.send_json({"type": "look_result", "id": message["id"], "photos": photos})
        receive_until_idle(ws)
    sent = llm.stream_calls[1][0]
    assert sent[-2]["content"] == "Took 1 photo: front; it follows."
    assert isinstance(sent[-1]["content"], list)


@pytest.mark.reminder_frames
def test_reminder_action_done_removes_and_broadcasts(tmp_path):
    with (
        app_client(tmp_path, FakeLLM([])) as client,
        client.websocket_connect(WS_URL) as a,
        client.websocket_connect(WS_URL) as b,
    ):
        holder = client.app.state.holder  # type: ignore[attr-defined]
        store = holder.current.reminders
        assert client.portal is not None
        for ws in (a, b):
            assert ws.receive_json() == IDLE
            assert reminder_items(ws.receive_json()) == []
        item = client.portal.call(lambda: store.create("call mom", in_minutes=60))
        for ws in (a, b):
            assert reminder_items(ws.receive_json()) == ["call mom"]
        # The card offers Done only for a ringing item.
        client.portal.call(lambda: store.ring(item.id))
        for ws in (a, b):
            assert reminder_items(ws.receive_json()) == ["call mom"]
        a.send_json({"type": "reminder_action", "id": item.id, "action": "done"})
        for ws in (a, b):
            assert reminder_items(ws.receive_json()) == []
        assert store.all() == []


@pytest.mark.reminder_frames
def test_reminder_action_add_time_and_cancel_a_running_timer(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        store = client.app.state.holder.current.reminders  # type: ignore[attr-defined]
        assert client.portal is not None
        assert ws.receive_json() == IDLE
        assert ws.receive_json()["type"] == "reminders"
        timer = client.portal.call(lambda: store.create("tea", in_minutes=5, kind="timer"))
        [created] = ws.receive_json()["items"]
        ws.send_json(
            {"type": "reminder_action", "id": timer.id, "action": "add_time", "minutes": 5}
        )
        [longer] = ws.receive_json()["items"]
        assert longer["due"] == (timer.due + timedelta(minutes=5)).isoformat()
        assert longer["created"] == created["created"]
        ws.send_json({"type": "reminder_action", "id": timer.id, "action": "cancel"})
        assert ws.receive_json()["items"] == []


@pytest.mark.reminder_frames
def test_reminder_action_unknown_id_is_ignored(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        assert ws.receive_json()["type"] == "reminders"
        ws.send_json({"type": "reminder_action", "id": "r99", "action": "done"})
        ws.send_text("probe")
        assert ws.receive_json() == BAD


@pytest.mark.reminder_frames
def test_reminder_action_seen_reaches_scheduler(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        assert ws.receive_json()["type"] == "reminders"
        scheduler = client.app.state.holder.current.scheduler  # type: ignore[attr-defined]
        calls: list[tuple[str, str, int]] = []

        async def record(reminder_id: str, action: str, minutes: int = 0) -> None:
            calls.append((reminder_id, action, minutes))

        scheduler.action = record
        ws.send_json({"type": "reminder_action", "id": "r1", "action": "seen"})
        ws.send_text("probe")
        assert ws.receive_json() == BAD
        assert calls == [("r1", "seen", 0)]


def test_reminder_action_bad_action_still_rejected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        for action in ("saw", "SEEN", "", None, 1):
            ws.send_json({"type": "reminder_action", "id": "r1", "action": action})
            assert ws.receive_json() == BAD


def test_cancel_passes_sender(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        turns = client.app.state.holder.current.turns  # type: ignore[attr-defined]
        senders: list[object] = []

        async def record(by: object = None) -> None:
            senders.append(by)

        turns.cancel = record
        ws.send_json({"type": "cancel"})
        ws.send_text("probe")
        assert ws.receive_json() == BAD
        assert len(senders) == 1
        assert senders[0] is not None


def test_reminder_action_bad_fields_get_bad_message(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        ws.receive_json()
        for message in (
            {"type": "reminder_action", "action": "done"},
            {"type": "reminder_action", "id": "  ", "action": "done"},
            {"type": "reminder_action", "id": 3, "action": "done"},
            {"type": "reminder_action", "id": "r1", "action": "stop"},
            {"type": "reminder_action", "id": "r1"},
            {"type": "reminder_action", "id": "r1", "action": "add_time"},
            {"type": "reminder_action", "id": "r1", "action": "add_time", "minutes": 0},
            {"type": "reminder_action", "id": "r1", "action": "add_time", "minutes": 61},
            {"type": "reminder_action", "id": "r1", "action": "add_time", "minutes": "5"},
            {"type": "reminder_action", "id": "r1", "action": "add_time", "minutes": True},
            {"type": "reminder_action", "id": "r1", "action": "add_time", "minutes": 1.5},
        ):
            ws.send_json(message)
            assert ws.receive_json() == BAD


def test_reminder_action_without_scheduler_is_ignored(tmp_path):
    with (
        app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client,
        client.websocket_connect(WS_URL) as ws,
    ):
        ws.receive_json()
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "reminder_action", "id": "r1", "action": "done"})
        ws.send_text("probe")
        assert ws.receive_json() == BAD


SPOTIFY = {
    "media_title": "Hyperion",
    "media_artist": "Hans Zimmer",
    "supported_features": 444983,
}


def ha_client(
    tmp_path: Any, ha_ws: FakeHaServer, attributes: dict[str, Any] | None = None
) -> TestClient:
    ha_ws.set_state("media_player.spotify", "playing", attributes or SPOTIFY, time.time())
    text = f"{VALID}home_assistant:\n  url: {ha_ws.base_url}\n"
    return app_client(tmp_path, FakeLLM([]), text, {"HA_TOKEN": ha_ws.token})


@pytest.mark.media_frames
def test_media_on_connect(tmp_path, ha_ws):
    with ha_client(tmp_path, ha_ws) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        message = ws.receive_json()
        while message["type"] != "media" or message["state"] != "playing":
            message = ws.receive_json()
        assert message["title"] == "Hyperion"


def wait_for_service(ha_ws: FakeHaServer, service: str) -> None:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if service in [c.get("service") for c in ha_ws.commands]:
            return
        time.sleep(0.02)


def test_media_action_calls_service(tmp_path, ha_ws):
    with ha_client(tmp_path, ha_ws) as client, client.websocket_connect(WS_URL) as ws:
        holder = client.app.state.holder  # type: ignore[attr-defined]
        deadline = time.monotonic() + 3
        while holder.current.media.shown is None and time.monotonic() < deadline:
            time.sleep(0.02)
        ws.send_json({"type": "media_action", "action": "next"})
        wait_for_service(ha_ws, "media_next_track")
        assert "media_next_track" in [c.get("service") for c in ha_ws.commands]


@pytest.mark.parametrize(
    "extra",
    [
        {"action": "volume", "level": 2},
        {"action": "volume", "level": -0.1},
        {"action": "volume"},
        {"action": "volume", "level": True},
        {"action": "volume", "level": "0.5"},
        {"action": "volume", "level": float("nan")},
        {"action": "volume", "level": 10**400},
        {"action": "volume", "level": -(10**400)},
        {"action": "stop"},
        {},
    ],
)
def test_media_action_bad_message_rejected(extra):
    assert parse_message(json.dumps({"type": "media_action", **extra})) is None


def test_media_action_valid_messages_accepted():
    for extra in (
        {"action": "next"},
        {"action": "volume", "level": 0},
        {"action": "volume", "level": 0.5},
    ):
        assert parse_message(json.dumps({"type": "media_action", **extra})) is not None


def test_media_action_bad_level_rejected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        ws.send_json({"type": "media_action", "action": "volume", "level": 2})
        assert ws.receive_json() == {"type": "error", "message": "bad message"}


@pytest.mark.media_frames
def test_no_home_assistant_no_media(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        assert ws.receive_json() == {"type": "media", "state": "none"}
        ws.send_json({"type": "media_action", "action": "next"})
        ws.send_json({"type": "bogus"})
        assert ws.receive_json() == {"type": "error", "message": "bad message"}
        assert client.get("/media/art/x").status_code == 404


@pytest.mark.media_frames
def test_reload_without_media_sends_state_none(tmp_path, ha_ws):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY, time.time())
    text = f"{VALID}home_assistant:\n  url: {ha_ws.base_url}\n"
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]), text, {"HA_TOKEN": ha_ws.token})
    with client, client.websocket_connect(WS_URL) as ws:
        holder = client.app.state.holder  # type: ignore[attr-defined]
        assert client.portal is not None
        paths.config.write_text(VALID)
        client.portal.call(holder.reload)
        message = ws.receive_json()
        while message["type"] != "media":
            message = ws.receive_json()
        assert message == {"type": "media", "state": "none"}

        paths.config.write_text("llm: {}\n")
        client.portal.call(holder.reload)
        message = ws.receive_json()
        while message["type"] != "media":
            message = ws.receive_json()
        assert message == {"type": "media", "state": "none"}


def test_slow_media_action_does_not_block_the_connection(tmp_path, ha_ws):
    with ha_client(tmp_path, ha_ws) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        holder = client.app.state.holder  # type: ignore[attr-defined]
        deadline = time.monotonic() + 3
        while holder.current.media.shown is None and time.monotonic() < deadline:
            time.sleep(0.02)
        ha_ws.silent = True
        ws.send_json({"type": "media_action", "action": "next"})
        wait_for_service(ha_ws, "media_next_track")
        ws.send_json({"type": "bogus"})
        assert ws.receive_json() == {"type": "error", "message": "bad message"}


@pytest.mark.anyio
async def test_volume_actions_coalesce_to_the_latest_level():
    release = asyncio.Event()
    calls: list[tuple[str, float | None]] = []

    class SlowMedia:
        async def action(self, action: str, level: float | None = None) -> None:
            calls.append((action, level))
            await release.wait()

    class FakeRuntime:
        media = SlowMedia()

    connection = gateway.Connection(cast(WebSocket, None))
    connection._runtime = cast(runtime.Runtime, FakeRuntime())
    connection._queue_media_action("volume", 0.1)
    await asyncio.sleep(0)
    for level in (0.2, 0.3, 0.4):
        connection._queue_media_action("volume", level)
    connection._queue_media_action("next", None)
    release.set()
    await asyncio.wait(connection._pending)
    assert calls == [("volume", 0.1), ("volume", 0.4), ("next", None)]


@pytest.mark.quiet_frames
def test_quiet_sent_on_connect_and_set_from_a_client(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client, client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == IDLE
        assert ws.receive_json() == {"type": "quiet", "on": False, "until": None}
        ws.send_json({"type": "quiet_set", "on": True})
        assert ws.receive_json() == {"type": "quiet", "on": True, "until": None}
        ws.send_json({"type": "quiet_set", "on": True, "minutes": 30})
        message = ws.receive_json()
        assert message["on"] is True and isinstance(message["until"], str)
        ws.send_json({"type": "quiet_set", "on": False})
        assert ws.receive_json() == {"type": "quiet", "on": False, "until": None}
    assert (tmp_path / "data" / "quiet.json").exists()


@pytest.mark.parametrize(
    "extra",
    [
        {"on": "yes"},
        {},
        {"on": True, "minutes": 0},
        {"on": True, "minutes": 1441},
        {"on": True, "minutes": 5.5},
        {"on": True, "minutes": True},
        {"on": False, "minutes": 30},
    ],
)
def test_quiet_set_bad_message_rejected(extra):
    assert parse_message(json.dumps({"type": "quiet_set", **extra})) is None


def test_quiet_set_valid_messages_accepted():
    for extra in ({"on": True}, {"on": False}, {"on": True, "minutes": 1440}):
        assert parse_message(json.dumps({"type": "quiet_set", **extra})) is not None
