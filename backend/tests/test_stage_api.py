from pathlib import Path

import pytest
from conftest import app_client_with_paths
from fakes import FakeLLM
from fastapi.testclient import TestClient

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
