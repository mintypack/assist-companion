import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import free_port, serve_app, wait_for
from fastapi import FastAPI, Request, Response
from fixtures.ha_ws_server import FakeHaServer

from companion import ha_client, media
from companion.ha_client import EntityState, HaClient
from companion.media import MediaService, art_key, media_message, pick_player

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SPOTIFY_ATTRIBUTES: dict[str, Any] = {
    "media_title": "Hyperion",
    "media_artist": "Hans Zimmer",
    "media_album_name": "Interstellar",
    "entity_picture": "/api/media_player_proxy/media_player.spotify?token=abc&cache=1",
    "media_duration": 200,
    "media_position": 30,
    "media_position_updated_at": "2026-12-01T11:59:00+00:00",
    "volume_level": 0.4,
    "source": "Kitchen speaker",
    "supported_features": 444983,
}


def entity(entity_id: str, state: str, minutes_ago: float = 0, **attributes: Any) -> EntityState:
    return EntityState(entity_id, state, attributes, NOW - timedelta(minutes=minutes_ago))


def states(*items: EntityState) -> dict[str, EntityState]:
    return {item.entity_id: item for item in items}


def test_pick_prefers_latest_playing():
    older = entity("media_player.a", "playing", minutes_ago=5)
    newer = entity("media_player.b", "playing", minutes_ago=1)
    paused = entity("media_player.c", "paused", minutes_ago=0)
    assert pick_player(states(older, newer, paused), None, NOW) == newer


def test_pick_paused_within_window():
    old = entity("media_player.a", "paused", minutes_ago=8)
    recent = entity("media_player.b", "paused", minutes_ago=2)
    idle = entity("media_player.c", "idle", minutes_ago=0)
    assert pick_player(states(old, recent, idle), None, NOW) == recent


def test_pick_paused_expired_is_none():
    expired = entity("media_player.a", "paused", minutes_ago=11)
    assert pick_player(states(expired), None, NOW) is None


def test_pick_pinned_ignores_others():
    pinned = entity("media_player.a", "paused", minutes_ago=1)
    other = entity("media_player.b", "playing")
    assert pick_player(states(pinned, other), "media_player.a", NOW) == pinned
    assert pick_player(states(other), "media_player.a", NOW) is None
    idle = entity("media_player.a", "idle")
    assert pick_player(states(idle, other), "media_player.a", NOW) is None


def test_message_none():
    assert media_message(None) == {"type": "media", "state": "none"}


def test_message_fields_and_can_bits():
    player = entity("media_player.spotify", "playing", **SPOTIFY_ATTRIBUTES)
    message = media_message(player)
    assert message["type"] == "media"
    assert message["state"] == "playing"
    assert message["entity"] == "media_player.spotify"
    assert message["title"] == "Hyperion"
    assert message["artist"] == "Hans Zimmer"
    assert message["album"] == "Interstellar"
    assert message["art"] == "/media/art/" + art_key(SPOTIFY_ATTRIBUTES["entity_picture"])
    assert message["duration"] == 200
    assert message["position"] == 30
    assert message["position_at"] == "2026-12-01T11:59:00+00:00"
    assert message["volume"] == 0.4
    assert message["source"] == "Kitchen speaker"
    assert "paused_since" not in message
    assert message["can"] == {"pause": True, "next": True, "previous": True, "volume": True}


def test_message_paused_since():
    player = entity("media_player.spotify", "paused", minutes_ago=3, **SPOTIFY_ATTRIBUTES)
    assert media_message(player)["paused_since"] == (NOW - timedelta(minutes=3)).isoformat()


def test_message_missing_attributes_are_null():
    message = media_message(entity("media_player.x", "playing"))
    for key in ("title", "artist", "album", "art", "duration"):
        assert message[key] is None
    assert message["can"] == {"pause": False, "next": False, "previous": False, "volume": False}


def test_art_key_is_short_hex():
    key = art_key("/some/picture")
    assert len(key) == 16
    int(key, 16)
    assert key != art_key("/other/picture")


@pytest.fixture(autouse=True)
def fast_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ha_client, "BACKOFF_START", 0.05)
    monkeypatch.setattr(ha_client, "BACKOFF_MAX", 0.2)
    monkeypatch.setattr(media, "THROTTLE", 0.02)


def make_service(
    ha: FakeHaServer, pinned: str | None = None, art_base_url: str | None = None
) -> tuple[MediaService, list[dict[str, Any]]]:
    def factory(
        on_change: Callable[[str, EntityState | None], None], on_connection: Callable[[bool], None]
    ) -> HaClient:
        return HaClient(ha.base_url, ha.token, on_change, on_connection)

    service = MediaService(factory, pinned, art_base_url or ha.base_url, ha.token)
    return service, []


@contextlib.asynccontextmanager
async def running(service: MediaService, sent: list[dict[str, Any]]) -> AsyncIterator[None]:
    async def broadcast(message: dict[str, Any]) -> None:
        sent.append(message)

    task = asyncio.create_task(service.run(broadcast))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_shown_and_players(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    ha_ws.set_state("media_player.tv", "off", {}, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.shown is not None)
        assert service.shown is not None
        assert service.shown.entity_id == "media_player.spotify"
        assert sorted(service.players()) == ["media_player.spotify", "media_player.tv"]
        assert service.message()["title"] == "Hyperion"
        await wait_for(lambda: len(sent) == 1)
        assert sent[0]["state"] == "playing"


async def test_play_pause_maps_by_state(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.shown is not None)
        await service.action("play_pause")
        assert ha_ws.commands[-1]["service"] == "media_pause"
        assert ha_ws.commands[-1]["domain"] == "media_player"
        assert ha_ws.commands[-1]["target"] == {"entity_id": "media_player.spotify"}
        ha_ws.push_change("media_player.spotify", state="paused", last_changed=time.time())
        await wait_for(lambda: service.shown is not None and service.shown.state == "paused")
        await service.action("play_pause")
        assert ha_ws.commands[-1]["service"] == "media_play"


async def test_next_previous_volume(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.shown is not None)
        await service.action("next")
        await service.action("previous")
        await service.action("volume", 0.7)
        services = [(c["service"], c.get("service_data")) for c in ha_ws.commands]
        assert services == [
            ("media_next_track", None),
            ("media_previous_track", None),
            ("volume_set", {"volume_level": 0.7}),
        ]


async def test_action_without_player_is_noop(ha_ws: FakeHaServer):
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.client.connected)
        await service.action("play_pause")
        await service.action("volume", 0.5)
        assert ha_ws.commands == []


async def test_action_error_is_logged_not_raised(
    ha_ws: FakeHaServer, caplog: pytest.LogCaptureFixture
):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    ha_ws.error_message = "boom"
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.shown is not None)
        await service.action("next")
    assert any(r.levelname == "WARNING" and "boom" in r.getMessage() for r in caplog.records)


async def test_broadcast_on_change_not_on_position(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: len(sent) == 1)
        ha_ws.push_change(
            "media_player.spotify",
            attributes={"media_position": 99, "media_position_updated_at": "2026-12-01T12:05:00"},
        )
        await asyncio.sleep(0.3)
        assert len(sent) == 1
        ha_ws.push_change("media_player.spotify", attributes={"media_title": "Cornfield Chase"})
        await wait_for(lambda: len(sent) == 2)
        assert sent[1]["title"] == "Cornfield Chase"
        assert sent[1]["position"] == 99


async def test_burst_sends_final_state(ha_ws: FakeHaServer, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(media, "THROTTLE", 0.2)
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: len(sent) == 1)
        for title in ("One", "Two", "Three"):
            ha_ws.push_change("media_player.spotify", attributes={"media_title": title})
        await wait_for(lambda: sent[-1]["title"] == "Three")
        assert len(sent) <= 3


async def test_paused_window_expiry_broadcasts_none(
    ha_ws: FakeHaServer, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(media, "PAUSED_WINDOW", timedelta(seconds=0.4))
    ha_ws.set_state("media_player.spotify", "paused", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: len(sent) == 1)
        assert sent[0]["state"] == "paused"
        await wait_for(lambda: len(sent) == 2)
        assert sent[1] == {"type": "media", "state": "none"}
        assert service.shown is None


async def test_disconnect_broadcasts_none(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: len(sent) == 1)
        ha_ws.drop()
        await wait_for(lambda: any(m["state"] == "none" for m in sent))
        await wait_for(lambda: sent[-1]["state"] == "playing")


def art_app(seen: list[dict[str, str | None]], content_type: str = "image/jpeg") -> FastAPI:
    app = FastAPI()

    @app.get("/api/media_player_proxy/{name}")
    async def picture(name: str, request: Request) -> Response:
        seen.append({"auth": request.headers.get("authorization"), "query": request.url.query})
        return Response(b"image-bytes", headers={"content-type": content_type})

    return app


async def test_art_relative_uses_token_and_caches(ha_ws: FakeHaServer):
    seen: list[dict[str, str | None]] = []
    port = free_port()
    picture = SPOTIFY_ATTRIBUTES["entity_picture"]
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws, art_base_url=f"http://127.0.0.1:{port}")
    with serve_app(art_app(seen), port):
        async with running(service, sent):
            await wait_for(lambda: service.shown is not None)
            key = art_key(picture)
            assert await service.art(key) == (b"image-bytes", "image/jpeg")
            assert await service.art(key) == (b"image-bytes", "image/jpeg")
            assert await service.art("0000000000000000") is None
    assert len(seen) == 1
    assert seen[0]["auth"] == f"Bearer {ha_ws.token}"
    assert seen[0]["query"] == "token=abc&cache=1"


async def test_art_absolute_url_has_no_token(ha_ws: FakeHaServer):
    seen: list[dict[str, str | None]] = []
    port = free_port()
    picture = f"http://127.0.0.1:{port}/api/media_player_proxy/cover?x=1"
    attributes = {**SPOTIFY_ATTRIBUTES, "entity_picture": picture}
    ha_ws.set_state("media_player.spotify", "playing", attributes, time.time())
    service, sent = make_service(ha_ws)
    with serve_app(art_app(seen), port):
        async with running(service, sent):
            await wait_for(lambda: service.shown is not None)
            assert await service.art(art_key(picture)) == (b"image-bytes", "image/jpeg")
    assert seen[0]["auth"] is None


@pytest.mark.parametrize(
    ("served", "expected"),
    [
        ("text/html", None),
        ("image/svg+xml", None),
        ("IMAGE/SVG+XML; charset=utf-8", None),
        ("", None),
        ("image/jpeg; charset=x", (b"image-bytes", "image/jpeg")),
    ],
)
async def test_art_accepts_only_raster_images(
    ha_ws: FakeHaServer, served: str, expected: tuple[bytes, str] | None
):
    port = free_port()
    picture = SPOTIFY_ATTRIBUTES["entity_picture"]
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws, art_base_url=f"http://127.0.0.1:{port}")
    with serve_app(art_app([], served), port):
        async with running(service, sent):
            await wait_for(lambda: service.shown is not None)
            assert await service.art(art_key(picture)) == expected


async def test_art_after_run_exited_returns_none(ha_ws: FakeHaServer):
    ha_ws.set_state("media_player.spotify", "playing", SPOTIFY_ATTRIBUTES, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.shown is not None)
    key = art_key(SPOTIFY_ATTRIBUTES["entity_picture"])
    assert await service.art(key) is None
    assert service._http is None


async def test_art_failure_log_has_no_url(ha_ws: FakeHaServer, caplog: pytest.LogCaptureFixture):
    port = free_port()
    picture = f"http://127.0.0.1:{port}/cover?token=secret-token"
    attributes = {**SPOTIFY_ATTRIBUTES, "entity_picture": picture}
    ha_ws.set_state("media_player.spotify", "playing", attributes, time.time())
    service, sent = make_service(ha_ws)
    async with running(service, sent):
        await wait_for(lambda: service.shown is not None)
        assert await service.art(art_key(picture)) is None
    assert "secret-token" not in caplog.text
    assert any("Fetching the cover art failed" in r.getMessage() for r in caplog.records)
