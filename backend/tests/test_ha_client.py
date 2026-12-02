import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from conftest import wait_for
from fixtures.ha_ws_server import FakeHaServer

from companion import ha_client
from companion.ha_client import EntityState, HaClient, HaError

pytestmark = pytest.mark.anyio


class Recorder:
    def __init__(self) -> None:
        self.changes: list[tuple[str, EntityState | None]] = []
        self.connection: list[bool] = []

    def on_change(self, entity_id: str, state: EntityState | None) -> None:
        self.changes.append((entity_id, state))

    def on_connection(self, up: bool) -> None:
        self.connection.append(up)

    def latest(self, entity_id: str) -> EntityState | None:
        found = [state for key, state in self.changes if key == entity_id]
        return found[-1] if found else None


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ha_client, "BACKOFF_START", 0.05)
    monkeypatch.setattr(ha_client, "BACKOFF_MAX", 0.2)


@contextlib.asynccontextmanager
async def running(client: HaClient) -> AsyncIterator[None]:
    task = asyncio.create_task(client.run())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def make_client(ha: FakeHaServer, recorder: Recorder, token: str | None = None) -> HaClient:
    return HaClient(
        ha.base_url,
        ha.token if token is None else token,
        recorder.on_change,
        recorder.on_connection,
    )


async def test_initial_states_only_media_players(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", {"media_title": "A", "volume_level": 0.5})
    ha_ws.set_state("light.desk", "on")
    recorder = Recorder()
    client = make_client(ha_ws, recorder)
    async with running(client):
        await wait_for(lambda: client.connected)
    assert [key for key, _ in recorder.changes] == ["media_player.spotify"]
    state = recorder.latest("media_player.spotify")
    assert state is not None
    assert state.state == "playing"
    assert state.attributes == {"media_title": "A", "volume_level": 0.5}
    assert state.last_changed == datetime.fromtimestamp(1_700_000_000.0, UTC)


async def test_compressed_changes_merge(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", {"media_title": "A", "media_artist": "X"})
    recorder = Recorder()
    client = make_client(ha_ws, recorder)
    async with running(client):
        await wait_for(lambda: client.connected)

        ha_ws.push_change(
            "media_player.spotify",
            state="paused",
            attributes={"media_title": "B"},
            last_changed=1_700_000_100.0,
        )
        await wait_for(lambda: len(recorder.changes) == 2)
        state = recorder.latest("media_player.spotify")
        assert state is not None
        assert state.state == "paused"
        assert state.attributes == {"media_title": "B", "media_artist": "X"}
        assert state.last_changed == datetime.fromtimestamp(1_700_000_100.0, UTC)

        ha_ws.push_change("media_player.spotify", removed_attributes=["media_title"])
        await wait_for(lambda: len(recorder.changes) == 3)
        state = recorder.latest("media_player.spotify")
        assert state is not None
        assert state.state == "paused"
        assert state.attributes == {"media_artist": "X"}
        assert state.last_changed == datetime.fromtimestamp(1_700_000_100.0, UTC)

        ha_ws.push_removed("media_player.spotify")
        await wait_for(lambda: len(recorder.changes) == 4)
        assert recorder.changes[-1] == ("media_player.spotify", None)


async def test_call_service_sends_target(ha_ws: FakeHaServer):
    client = make_client(ha_ws, Recorder())
    async with running(client):
        await wait_for(lambda: client.connected)
        await client.call_service("media_player", "media_pause", "media_player.spotify")
        await client.call_service(
            "media_player", "volume_set", "media_player.spotify", {"volume_level": 0.3}
        )
    assert ha_ws.commands == [
        {
            "type": "call_service",
            "domain": "media_player",
            "service": "media_pause",
            "target": {"entity_id": "media_player.spotify"},
        },
        {
            "type": "call_service",
            "domain": "media_player",
            "service": "volume_set",
            "target": {"entity_id": "media_player.spotify"},
            "service_data": {"volume_level": 0.3},
        },
    ]


async def test_call_service_without_target(ha_ws: FakeHaServer):
    client = make_client(ha_ws, Recorder())
    async with running(client):
        await wait_for(lambda: client.connected)
        await client.call_service("notify", "mobile_app_test_phone", None, {"message": "Hi"})
    assert ha_ws.commands == [
        {
            "type": "call_service",
            "domain": "notify",
            "service": "mobile_app_test_phone",
            "service_data": {"message": "Hi"},
        }
    ]


async def test_notify_services_lists_notify_domain(ha_ws: FakeHaServer):
    ha_ws.services = {
        "notify": {"mobile_app_b": {}, "mobile_app_a": {}},
        "light": {"turn_on": {}},
    }
    client = make_client(ha_ws, Recorder())
    async with running(client):
        await wait_for(lambda: client.connected)
        assert await client.notify_services() == [
            "notify.mobile_app_a",
            "notify.mobile_app_b",
        ]


async def test_notify_services_when_disconnected_raises():
    client = HaClient("http://127.0.0.1:1", "token", lambda entity_id, state: None)
    with pytest.raises(HaError, match="not connected"):
        await client.notify_services()


async def test_browse_media_returns_the_result(ha_ws: FakeHaServer):
    ha_ws.browse_results[("media_player.spotify", None)] = {"title": "Library", "children": []}
    ha_ws.browse_results[("media_player.spotify", "playlists")] = {"title": "Playlists"}
    client = make_client(ha_ws, Recorder())
    async with running(client):
        await wait_for(lambda: client.connected)
        assert await client.browse_media("media_player.spotify") == {
            "title": "Library",
            "children": [],
        }
        assert await client.browse_media("media_player.spotify", "playlists", "library") == {
            "title": "Playlists"
        }
        with pytest.raises(HaError):
            await client.browse_media("media_player.spotify", "missing")
    assert ha_ws.commands[0] == {
        "type": "media_player/browse_media",
        "entity_id": "media_player.spotify",
    }
    assert ha_ws.commands[1] == {
        "type": "media_player/browse_media",
        "entity_id": "media_player.spotify",
        "media_content_id": "playlists",
        "media_content_type": "library",
    }


async def test_ha_error_raises(ha_ws: FakeHaServer):
    ha_ws.error_message = "boom"
    client = make_client(ha_ws, Recorder())
    async with running(client):
        await wait_for(lambda: client.connected)
        with pytest.raises(HaError, match="boom"):
            await client.call_service("media_player", "media_pause", "media_player.spotify")


async def test_reconnects_after_drop(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing")
    recorder = Recorder()
    client = make_client(ha_ws, recorder)
    async with running(client):
        await wait_for(lambda: recorder.connection == [True])
        ha_ws.drop()
        await wait_for(lambda: recorder.connection == [True, False, True])
        assert len(recorder.changes) == 2
        assert client.connected


async def test_entities_gone_during_a_drop_are_removed(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing")
    recorder = Recorder()
    client = make_client(ha_ws, recorder)
    async with running(client):
        await wait_for(lambda: recorder.connection == [True])
        ha_ws.states.pop("media_player.spotify")
        ha_ws.drop()
        await wait_for(lambda: recorder.connection == [True, False, True])
    assert recorder.changes[-1] == ("media_player.spotify", None)


async def test_auth_invalid_does_not_log_token(
    ha_ws: FakeHaServer, caplog: pytest.LogCaptureFixture
):
    token = "wrong-secret-token"
    recorder = Recorder()
    client = make_client(ha_ws, recorder, token=token)
    with caplog.at_level(logging.INFO):
        async with running(client):
            await asyncio.sleep(0.5)
    assert not client.connected
    assert recorder.connection == []
    assert token not in caplog.text
    assert ha_ws.token not in caplog.text
    rejected = [r for r in caplog.records if "rejected the token" in r.getMessage()]
    assert len(rejected) == 1


async def test_not_connected_raises():
    client = HaClient("http://127.0.0.1:1", "token", lambda entity_id, state: None)
    with pytest.raises(HaError, match="not connected"):
        await client.call_service("media_player", "media_pause", "media_player.spotify")
    with pytest.raises(HaError, match="not connected"):
        await client.browse_media("media_player.spotify")


async def test_malformed_event_triggers_a_reconnect(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing")
    recorder = Recorder()
    client = make_client(ha_ws, recorder)
    async with running(client):
        await wait_for(lambda: recorder.connection == [True])
        ha_ws.push_event({"a": {"media_player.spotify": {}}})
        await wait_for(lambda: recorder.connection == [True, False, True])
        ha_ws.push_raw("not json")
        await wait_for(lambda: recorder.connection == [True, False, True, False, True])
        assert client.connected


async def test_failing_callback_triggers_a_reconnect(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing")
    recorder = Recorder()
    calls: list[str] = []

    def on_change(entity_id: str, state: EntityState | None) -> None:
        calls.append(entity_id)
        if len(calls) == 1:
            raise RuntimeError("callback failed")
        recorder.on_change(entity_id, state)

    client = HaClient(ha_ws.base_url, ha_ws.token, on_change, recorder.on_connection)
    async with running(client):
        await wait_for(lambda: recorder.connection == [True])
    assert len(calls) == 2
    assert recorder.latest("media_player.spotify") is not None


async def test_unanswered_command_times_out(ha_ws: FakeHaServer, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ha_client, "COMMAND_TIMEOUT", 0.1)
    ha_ws.silent = True
    client = make_client(ha_ws, Recorder())
    async with running(client):
        await wait_for(lambda: client.connected)
        with pytest.raises(HaError, match="did not answer"):
            await client.call_service("media_player", "media_pause", "media_player.spotify")
