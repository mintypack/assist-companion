import time
from pathlib import Path

import pytest
import yaml
from conftest import VALID, app_client_with_paths, free_port, serve_app
from fakes import FakeLLM
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from fixtures.ha_ws_server import FakeHaServer

from companion.media import art_key
from companion.paths import Paths


def stage_client(tmp_path: Path, config_text: str | None = None) -> tuple[TestClient, Paths]:
    if config_text is None:
        return app_client_with_paths(tmp_path, FakeLLM([]))
    return app_client_with_paths(tmp_path, FakeLLM([]), config_text)


def test_stage_not_built_message(tmp_path: Path) -> None:
    client, _ = stage_client(tmp_path)
    with client:
        response = client.get("/stage")
    assert response.status_code == 404
    assert response.text == "Stage page not built. Run npm run build in avatar/."


def test_stage_serves_built_files(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    (paths.stage / "assets").mkdir(parents=True)
    (paths.stage / "index.html").write_text("<html></html>")
    (paths.stage / "assets" / "app.js").write_text("console.log(1)")
    with client:
        for url in ("/stage", "/stage/"):
            response = client.get(url)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/html")
        script = client.get("/stage/assets/app.js")
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]
        assert client.get("/stage/missing.js").status_code == 404
        assert client.get("/stage/..%2Fsecret.txt").status_code == 404


def test_stage_revalidates_files_whose_url_does_not_change(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    (paths.stage / "assets").mkdir(parents=True)
    (paths.stage / "index.html").write_text("<html></html>")
    (paths.stage / "assets" / "app-1a2b.js").write_text("console.log(1)")
    avatar = paths.characters / "default" / "avatar"
    avatar.mkdir(exist_ok=True)
    (avatar / "nova.json").write_text("{}")
    with client:
        for url in (
            "/stage",
            "/stage/",
            "/stage/index.html",
            "/characters/default/avatar/nova.json",
        ):
            assert client.get(url).headers.get("cache-control") == "no-cache", url
        assert "cache-control" not in client.get("/stage/assets/app-1a2b.js").headers


def test_stage_answers_unchanged_files_with_not_modified(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    paths.stage.mkdir(parents=True)
    (paths.stage / "index.html").write_text("<html></html>")
    avatar = paths.characters / "default" / "avatar"
    avatar.mkdir(exist_ok=True)
    (avatar / "nova.json").write_text("{}")
    with client:
        for url in ("/stage", "/characters/default/avatar/nova.json"):
            first = client.get(url)
            etag = first.headers["etag"]
            again = client.get(url, headers={"if-none-match": etag})
            assert again.status_code == 304, url
            assert again.content == b""
            assert again.headers["etag"] == etag
            assert again.headers["cache-control"] == "no-cache"
            changed = client.get(url, headers={"if-none-match": '"other"'})
            assert changed.status_code == 200


def test_avatar_files_served_and_contained(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    avatar = paths.characters / "default" / "avatar"
    avatar.mkdir(exist_ok=True)
    (avatar / "nova.json").write_text("{}")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (avatar / "link.txt").symlink_to(outside)
    with client:
        assert client.get("/characters/default/avatar/link.txt").status_code == 404
        ok = client.get("/characters/default/avatar/nova.json")
        assert ok.status_code == 200
        assert ok.headers["content-type"].startswith("application/json")
        assert client.get("/characters/default/avatar/..%2Fpersona.md").status_code == 404
        assert client.get("/characters/default/avatar/../character.yaml").status_code == 404
        assert client.get("/characters/de.fault/avatar/nova.json").status_code == 404
        assert client.get("/characters/default/avatar/missing.json").status_code == 404
        assert client.get("/characters/default/avatar/a%00b").status_code == 404
        assert client.get("/stage/a%00b").status_code == 404
        assert client.get("/characters/default/avatar/").status_code == 404


def test_stage_character_payload(tmp_path: Path) -> None:
    client, _ = stage_client(tmp_path)
    with client:
        response = client.get("/api/stage/character")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "default"
    assert body["name"] == "Nova"
    assert body["emotions"] == ["joy", "surprise", "sad", "embarrassed"]
    assert body["avatar"]["kind"] == "sprites"
    assert body["avatar"]["sheet"] == "/characters/default/avatar/nova.json"


def test_stage_character_vrm_urls(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    avatar = {
        "kind": "vrm",
        "model": "m.vrm",
        "states": {
            "listening": {"animations": ["lean.vrma", "b/nod.vrma"]},
            "thinking": {"expression": "relaxed"},
        },
        "emotions": {"joy": {"expression": "happy", "animations": ["a/wave.vrma"]}},
    }
    (paths.characters / "default" / "character.yaml").write_text(
        yaml.safe_dump({"name": "Nova", "avatar": avatar})
    )
    with client:
        body = client.get("/api/stage/character").json()
    assert body["avatar"]["model"] == "/characters/default/avatar/m.vrm"
    base = "/characters/default/avatar/"
    assert body["avatar"]["emotions"]["joy"]["animations"] == [base + "a/wave.vrma"]
    assert body["avatar"]["emotions"]["joy"]["expression"] == "happy"
    assert body["avatar"]["states"]["listening"]["animations"] == [
        base + "lean.vrma",
        base + "b/nod.vrma",
    ]
    assert body["avatar"]["states"]["thinking"]["animations"] == []


def test_stage_character_unconfigured(tmp_path: Path) -> None:
    client, _ = stage_client(tmp_path, "llm: {}\n")
    with client:
        response = client.get("/api/stage/character")
    assert response.status_code == 503
    assert response.json()["error"].startswith("Backend is not configured: ")


def test_stage_needs_no_admin_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    client, _ = stage_client(tmp_path)
    with client:
        assert client.get("/api/stage/character").status_code == 200


def test_stage_host_check_applies(tmp_path: Path) -> None:
    client, _ = stage_client(tmp_path)
    with client:
        response = client.get("/stage", headers={"host": "evil.example"})
    assert response.status_code == 421


def set_pack_wake_phrases(paths: Paths, phrases: list[str]) -> None:
    path = paths.characters / "default" / "character.yaml"
    data = yaml.safe_load(path.read_text())
    data["wake_phrases"] = phrases
    path.write_text(yaml.safe_dump(data))


def test_stage_character_wake_from_pack(tmp_path: Path) -> None:
    client, _ = stage_client(tmp_path)
    with client:
        body = client.get("/api/stage/character").json()
    assert body["wake"] == [{"text": "hey nova", "tokens": "▁HE Y ▁NO V A"}]


def test_stage_wake_uses_resolved_phrases(tmp_path: Path) -> None:
    config = VALID + "characters:\n  default:\n    wake_phrases: [Okay Nova]\n"
    client, _ = stage_client(tmp_path, config)
    with client:
        body = client.get("/api/stage/character").json()
    assert [phrase["text"] for phrase in body["wake"]] == ["okay nova"]
    assert body["wake"][0]["tokens"].startswith("▁")


def test_stage_character_wake_empty(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    set_pack_wake_phrases(paths, [])
    with client:
        body = client.get("/api/stage/character").json()
    assert body["wake"] == []


def test_alarm_media_lists_and_serves_files(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    media = paths.data / "alarm-media"
    (media / "folder.mp3").mkdir(parents=True)
    (media / "b.ogg").write_bytes(b"ogg")
    (media / "a.mp3").write_bytes(b"mp3")
    (media / "notes.txt").write_text("skip")
    with client:
        listed = client.get("/api/stage/alarm-media")
        served = client.get("/alarm-media/a.mp3")
        missing = client.get("/alarm-media/nope.mp3")
    assert listed.json() == {"files": ["/alarm-media/a.mp3", "/alarm-media/b.ogg"]}
    assert served.status_code == 200
    assert served.content == b"mp3"
    assert served.headers["cache-control"] == "no-cache"
    assert missing.status_code == 404


def test_stage_reminder_media_list_and_file(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    media = paths.data / "reminder-media"
    media.mkdir(parents=True)
    (media / "b.png").write_bytes(b"png")
    (media / "a.gif").write_bytes(b"gif")
    (media / "notes.txt").write_text("skip")
    (paths.data / "alarm-media").mkdir()
    (paths.data / "alarm-media" / "c.mp3").write_bytes(b"mp3")
    with client:
        listed = client.get("/api/stage/reminder-media")
        served = client.get("/reminder-media/a.gif")
        wrong_type = client.get("/reminder-media/notes.txt")
        other_folder = client.get("/reminder-media/c.mp3")
        traversal = client.get("/reminder-media/..%2Falarm-media%2Fc.mp3")
    assert listed.json() == {"files": ["/reminder-media/a.gif", "/reminder-media/b.png"]}
    assert served.content == b"gif"
    assert served.headers["cache-control"] == "no-cache"
    assert wrong_type.status_code == 404
    assert other_folder.status_code == 404
    assert traversal.status_code == 404


def test_alarm_media_missing_folder_is_empty(tmp_path: Path) -> None:
    client, _ = stage_client(tmp_path)
    with client:
        assert client.get("/api/stage/alarm-media").json() == {"files": []}


def test_alarm_media_serves_only_media_types(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    media = paths.data / "alarm-media"
    media.mkdir()
    (media / "page.html").write_text("<script>alert(1)</script>")
    (media / "a.MP3").write_bytes(b"mp3")
    with client:
        assert client.get("/alarm-media/page.html").status_code == 404
        assert client.get("/alarm-media/a.MP3").status_code == 200


def test_alarm_media_rejects_traversal(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    (paths.data / "alarm-media").mkdir()
    (paths.data / "secrets.yaml").write_text("k: v")
    with client:
        assert client.get("/alarm-media/..%2Fsecrets.yaml").status_code == 404


def test_alarm_media_listing_encodes_names_and_skips_outside_links(tmp_path: Path) -> None:
    client, paths = stage_client(tmp_path)
    media = paths.data / "alarm-media"
    media.mkdir()
    (media / "a b#1.mp3").write_bytes(b"x")
    outside = paths.data / "secret.mp3"
    outside.write_bytes(b"s")
    (media / "link.mp3").symlink_to(outside)
    with client:
        listed = client.get("/api/stage/alarm-media").json()
        served = client.get("/alarm-media/a%20b%231.mp3")
    assert listed == {"files": ["/alarm-media/a%20b%231.mp3"]}
    assert served.content == b"x"


def art_server_app() -> FastAPI:
    app = FastAPI()

    @app.get("/cover.png")
    async def cover() -> Response:
        return Response(b"image-bytes", headers={"content-type": "image/png"})

    return app


def wait_for_media(client: TestClient) -> None:
    holder = client.app.state.holder  # type: ignore[attr-defined]
    deadline = time.monotonic() + 3
    while holder.current.media.shown is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert holder.current.media.shown is not None


def media_client(tmp_path: Path, ha_ws: FakeHaServer, picture: str) -> TestClient:
    attributes = {"media_title": "Hyperion", "entity_picture": picture}
    ha_ws.set_state("media_player.spotify", "playing", attributes, time.time())
    text = f"{VALID}home_assistant:\n  url: {ha_ws.base_url}\n"
    client, _ = app_client_with_paths(tmp_path, FakeLLM([]), text, {"HA_TOKEN": ha_ws.token})
    return client


def test_art_route_serves_current_picture(tmp_path: Path, ha_ws: FakeHaServer) -> None:
    port = free_port()
    picture = f"http://127.0.0.1:{port}/cover.png"
    with serve_app(art_server_app(), port), media_client(tmp_path, ha_ws, picture) as client:
        wait_for_media(client)
        response = client.get(f"/media/art/{art_key(picture)}")
        assert response.status_code == 200
        assert response.content == b"image-bytes"
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "max-age=86400"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"


def test_art_route_unknown_key_404(tmp_path: Path, ha_ws: FakeHaServer) -> None:
    port = free_port()
    picture = f"http://127.0.0.1:{port}/cover.png"
    with serve_app(art_server_app(), port), media_client(tmp_path, ha_ws, picture) as client:
        wait_for_media(client)
        assert client.get("/media/art/0000000000000000").status_code == 404
