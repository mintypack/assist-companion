import asyncio
from typing import Any, cast

import pytest
from conftest import VALID, app_client, app_client_with_paths, write_paths
from fakes import FakeLLM, Pause
from fastapi import WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from companion import gateway
from companion.gateway import create_app
from companion.llm import Completion, TextDelta
from companion.runtime import RuntimeHolder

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
        ws.send_json({"type": "text", "text": "c"})
        got = [ws.receive_json() for _ in range(3)]
        assert got == [THINKING, {"type": "reply_text", "delta": "two"}, IDLE]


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
