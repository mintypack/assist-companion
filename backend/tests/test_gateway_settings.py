import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
import yaml
from conftest import (
    EXAMPLES,
    VALID,
    OAuthMcp,
    app_client,
    app_client_with_paths,
    serve_models,
    serve_speech,
    write_paths,
)
from fakes import FakeLLM
from fastapi.testclient import TestClient
from fixtures.http_server import TOKEN
from fixtures.speech_server import SpeechState

from companion.gateway import create_app
from companion.llm import Completion, TextDelta
from companion.message_time import is_stamped, strip_stamp
from companion.runtime import Runtime, RuntimeHolder

SAME_ORIGIN = {"Origin": "http://127.0.0.1"}
EVIL_ORIGIN = {"Origin": "http://evil.example"}
WS_URL = "ws://127.0.0.1/ws"
FIXTURE_AUTH = {"Authorization": "Bearer fixture-token"}

SETTINGS_KEYS = {
    "auth_enabled",
    "chat_token_enabled",
    "calendar_scan",
    "version",
    "started_at",
    "config_loaded_at",
    "clients",
    "chime",
    "config",
    "config_raw",
    "errors",
    "runtime_error",
    "schema",
    "secrets",
    "servers",
    "tools",
    "characters",
    "timezones",
}


def current(client: TestClient) -> Runtime:
    return client.app.state.holder.current  # type: ignore[attr-defined]


def config_data(**changes: object) -> dict[str, object]:
    data = yaml.safe_load(VALID)
    data.update(changes)
    return data


def wait_until(client: TestClient, check, timeout: float = 5) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        body = client.get("/api/settings").json()
        if check(body):
            return body
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not met in time: {body['servers']}")
        time.sleep(0.05)


def test_get_settings_never_returns_secret_values(tmp_path):
    with app_client(tmp_path, FakeLLM([]), secrets={"HA_TOKEN": "super-secret"}) as client:
        body = client.get("/api/settings").text
        assert "super-secret" not in body and '"HA_TOKEN"' in body


def test_settings_report_chat_token(tmp_path, monkeypatch):
    monkeypatch.delenv("WS_TOKEN", raising=False)
    with app_client(tmp_path, FakeLLM([])) as client:
        assert client.get("/api/settings").json()["chat_token_enabled"] is False
        monkeypatch.setenv("WS_TOKEN", "s3cret")
        assert client.get("/api/settings").json()["chat_token_enabled"] is True


def test_get_settings_shape(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        body = client.get("/api/settings").json()
        assert set(body) == SETTINGS_KEYS
        assert body["auth_enabled"] is False
        assert isinstance(body["version"], str) and body["version"]
        for key in ("started_at", "config_loaded_at"):
            stamp = datetime.fromisoformat(body[key])
            assert stamp.tzinfo is not None and stamp <= datetime.now(UTC)
        assert body["clients"] == 0
        assert body["config"]["session"] == {"idle_timeout_minutes": 25}
        assert body["config_raw"] is None
        assert body["errors"] == [] and body["runtime_error"] is None
        assert "mcpServers" in body["schema"]["properties"]
        assert body["servers"] == []
        assert {t["server"] for t in body["tools"]} == {"built-in"}
        (pack,) = body["characters"]
        assert (pack["id"], pack["name"], pack["voice"]) == ("default", "Nova", None)
        assert pack["wake_phrases"] == ["hey nova"]
        assert (
            pack["persona"].strip()
            and pack["persona"]
            == (EXAMPLES / "characters" / "default" / "persona.md")
            .read_text(encoding="utf-8")
            .strip()
        )
        assert "Europe/Berlin" in body["timezones"]
        assert body["timezones"] == sorted(body["timezones"])


def test_characters_skip_broken_packs(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    (paths.characters / "broken").mkdir()
    (paths.characters / "broken" / "character.yaml").write_text("name: [\n")
    (paths.characters / "notes.txt").write_text("not a pack")
    with client:
        assert [c["id"] for c in client.get("/api/settings").json()["characters"]] == ["default"]


def test_invalid_but_parseable_config_still_returns_data(tmp_path):
    text = "character: default\n"
    with app_client(tmp_path, FakeLLM([]), config_text=text) as client:
        assert client.get("/settings").status_code == 200
        body = client.get("/api/settings").json()
        assert body["config"] == {"character": "default"}
        assert body["errors"][0]["path"] == "llm"
        assert "llm" in body["runtime_error"]
        assert body["config_loaded_at"] is None
        assert body["servers"] == [] and body["tools"] == []


def test_unparseable_yaml_returns_raw(tmp_path):
    text = "llm: [\n"
    with app_client(tmp_path, FakeLLM([]), config_text=text) as client:
        body = client.get("/api/settings").json()
        assert body["config"] is None
        assert body["config_raw"] == text
        [error] = body["errors"]
        assert error["path"] == "" and "YAML" in error["message"]


def test_missing_config_file_gives_empty_raw(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    paths.config.unlink()
    with client:
        body = client.get("/api/settings").json()
        assert body["config"] is None and body["config_raw"] == ""
        assert "not found" in body["errors"][0]["message"]
        assert "not found" in body["runtime_error"]


def test_put_config_writes_yaml_and_reloads(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before = current(client)
        data = config_data(session={"idle_timeout_minutes": 5})
        r = client.put("/api/settings/config", json={"config": data})
        assert r.status_code == 200
        assert yaml.safe_load(paths.config.read_text()) == data
        assert current(client) is not before
        config = current(client).config
        assert config is not None and config.session.idle_timeout_minutes == 5
        body = r.json()
        assert set(body) == SETTINGS_KEYS
        assert body["config"] == data and body["errors"] == []


def test_put_config_keeps_characters_when_saving_other_settings(tmp_path):
    characters = {
        "default": {"voice": "alloy", "persona": "Be brief."},
        "gone": {"wake_phrases": ["hey gone"]},
    }
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        data = config_data(characters=characters)
        assert client.put("/api/settings/config", json={"config": data}).status_code == 200
        body = client.get("/api/settings").json()
        assert body["config"]["characters"] == characters
        changed = {**body["config"], "session": {"idle_timeout_minutes": 7}}
        r = client.put("/api/settings/config", json={"config": changed})
        assert r.status_code == 200
        assert r.json()["config"]["characters"] == characters
        assert yaml.safe_load(paths.config.read_text())["characters"] == characters


def test_put_config_round_trips_media_player(tmp_path, monkeypatch):
    monkeypatch.setenv("HA_TOKEN", "token")
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    ha = {"url": "http://ha.local:8123", "media_player": "media_player.spotify"}
    with client:
        r = client.put("/api/settings/config", json={"config": config_data(home_assistant=ha)})
        assert r.status_code == 200
        assert yaml.safe_load(paths.config.read_text())["home_assistant"] == ha
        assert r.json()["config"]["home_assistant"] == ha


def test_put_invalid_media_player_returns_field_error(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    ha = {"url": "http://ha.local:8123", "media_player": "light.kitchen"}
    with client:
        before_text = paths.config.read_text()
        r = client.put("/api/settings/config", json={"config": config_data(home_assistant=ha)})
        assert r.status_code == 400
        [error] = r.json()["errors"]
        assert error["path"] == "home_assistant.media_player"
        assert "must be a media_player entity id" in error["message"]
        assert paths.config.read_text() == before_text


def test_put_invalid_config_returns_field_errors_and_keeps_file(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before_text = paths.config.read_text()
        before = current(client)
        data = config_data(session={"idle_timeout_minutes": 0})
        r = client.put("/api/settings/config", json={"config": data})
        assert r.status_code == 400
        [error] = r.json()["errors"]
        assert error["path"] == "session.idle_timeout_minutes"
        assert paths.config.read_text() == before_text
        assert current(client) is before
        r = client.put("/api/settings/config", json={"config": ["not", "a", "mapping"]})
        assert r.status_code == 400 and r.json()["errors"][0]["path"] == ""


def test_put_config_refuses_unset_secret_and_unknown_character(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before_text = paths.config.read_text()
        before = current(client)
        data = config_data(character="nobody")
        data["llm"] = {"base_url": "http://llm.invalid/v1", "model": "m", "api_key": "${UNSET_KEY}"}
        r = client.put("/api/settings/config", json={"config": data})
        assert r.status_code == 400
        assert sorted(e["path"] for e in r.json()["errors"]) == ["character", "llm.api_key"]
        assert paths.config.read_text() == before_text
        assert current(client) is before


def test_put_config_allows_unreachable_mcp_server(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        servers = {"gone": {"type": "stdio", "command": "/nonexistent/command"}}
        data = config_data(mcpServers=servers)
        r = client.put("/api/settings/config", json={"config": data})
        assert r.status_code == 200
        assert yaml.safe_load(paths.config.read_text()) == data


def test_put_config_fixes_error_runtime(tmp_path):
    with app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client:
        body = client.put("/api/settings/config", json={"config": config_data()}).json()
        assert body["runtime_error"] is None
        assert current(client).config is not None


def test_validate_does_not_write(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before_text = paths.config.read_text()
        before = current(client)
        data = config_data(character="nobody", session={"idle_timeout_minutes": 0})
        r = client.post("/api/settings/validate", json={"config": data, "probe": False})
        assert r.status_code == 200
        body = r.json()
        assert body["servers"] == []
        assert [e["path"] for e in body["errors"]] == ["session.idle_timeout_minutes"]
        r = client.post("/api/settings/validate", json={"config": config_data(character="nobody")})
        assert [e["path"] for e in r.json()["errors"]] == ["character"]
        assert paths.config.read_text() == before_text
        assert current(client) is before


def test_validate_requires_config(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.post("/api/settings/validate", json={"probe": True})
        assert r.status_code == 422
        r = client.post("/api/settings/validate", json={"text": VALID, "probe": True})
        assert r.status_code == 422


def test_validate_probes_servers(tmp_path, http_mcp_url):
    with app_client(tmp_path, FakeLLM([])) as client:
        server = {"type": "http", "url": http_mcp_url, "headers": FIXTURE_AUTH}
        data = config_data(mcpServers={"fix": server})
        body = client.post("/api/settings/validate", json={"config": data, "probe": True}).json()
        assert body["errors"] == []
        [result] = body["servers"]
        assert result["id"] == "fix" and result["state"] == "ok"
        assert [t["name"] for t in result["tools"]] == ["echo"]


def test_stopped_servers_listed_on_runtime_error(tmp_path):
    text = (
        'llm:\n  base_url: http://llm.invalid/v1\n  model: m\n  api_key: "${LLM_KEY}"\n'
        "mcpServers:\n  ha:\n    type: http\n    url: http://ha.invalid/mcp\n"
    )
    holder = RuntimeHolder(write_paths(tmp_path, config_text=text))
    with TestClient(create_app(holder), base_url="http://127.0.0.1") as client:
        body = client.get("/api/settings").json()
        assert "LLM_KEY" in body["runtime_error"]
        assert body["errors"] == []
        [server] = body["servers"]
        assert server["name"] == "ha" and server["state"] == "stopped"
        assert server["type"] == "http" and server["tools"] == []
        assert server["login"] is None and server["token_expires_at"] is None
        assert body["tools"] == []


def test_secrets_used_by_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("FROM_ENV", "x")
    text = (
        'llm:\n  base_url: http://llm.invalid/v1\n  model: m\n  api_key: "${FROM_ENV}"\n'
        "mcpServers:\n  ha:\n    type: http\n    url: http://ha.invalid/mcp\n"
        '    headers:\n      Authorization: "Bearer ${HA_TOKEN}"\n'
    )
    secrets = {"IN_FILE": "y"}
    with app_client(tmp_path, FakeLLM([]), config_text=text, secrets=secrets) as client:
        assert client.get("/api/settings").json()["secrets"] == [
            {"name": "FROM_ENV", "source": "env", "used_by": ["llm.api_key"]},
            {
                "name": "HA_TOKEN",
                "source": "none",
                "used_by": ["mcpServers.ha.headers.Authorization"],
            },
            {"name": "IN_FILE", "source": "file", "used_by": []},
        ]


def test_servers_and_tools_are_listed(tmp_path, http_mcp_url):
    text = (
        "llm:\n  base_url: http://llm.invalid/v1\n  model: m\n"
        "mcpServers:\n  fix:\n    type: http\n"
        f"    url: {http_mcp_url}\n"
        '    headers:\n      Authorization: "Bearer ${FIX_TOKEN}"\n'
    )
    secrets = {"FIX_TOKEN": "fixture-token"}
    with app_client(tmp_path, FakeLLM([]), config_text=text, secrets=secrets) as client:
        r = client.get("/api/settings")
        body = r.json()
        assert "fixture-token" not in r.text
        [server] = body["servers"]
        assert server["name"] == "fix"
        assert server["state"] == "connected" and server["error"] is None
        assert server["auth"] == "header" and server["type"] == "http"
        assert [t["name"] for t in server["tools"]] == ["echo"]
        assert server["skipped"] == [] and server["warnings"] == []
        assert server["login"] is None and server["token_expires_at"] is None
        assert datetime.fromisoformat(server["connected_since"]).tzinfo is not None
        mcp_tools = [t for t in body["tools"] if t["server"] != "built-in"]
        assert [(t["name"], t["state"], t["uses"]) for t in mcp_tools] == [("fix__echo", "all", 0)]
        assert body["secrets"] == [
            {
                "name": "FIX_TOKEN",
                "source": "file",
                "used_by": ["mcpServers.fix.headers.Authorization"],
            }
        ]


def test_mcp_test_probes_one_server(tmp_path, http_mcp_url):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before = paths.config.read_text()
        server = {"type": "http", "url": http_mcp_url, "headers": FIXTURE_AUTH}
        r = client.post("/api/settings/mcp/test", json={"id": "fix", "server": server})
        assert r.status_code == 200
        body = r.json()
        assert body["id"] == "fix" and body["state"] == "ok" and body["error"] is None
        assert isinstance(body["connect_ms"], int)
        assert [t["exposed_name"] for t in body["tools"]] == ["fix__echo"]
        assert paths.config.read_text() == before


def test_mcp_test_rejects_invalid_server(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.post("/api/settings/mcp/test", json={"id": "fix", "server": {"type": "http"}})
        assert r.status_code == 400
        assert [e["path"] for e in r.json()["errors"]] == ["mcpServers.fix.url"]
        server = {"type": "http", "url": "http://x.invalid/mcp"}
        r = client.post("/api/settings/mcp/test", json={"id": "a__b", "server": server})
        assert r.status_code == 400
        assert [e["path"] for e in r.json()["errors"]] == ["mcpServers"]


def test_home_assistant_test_probes_the_address(tmp_path, ha_mcp):
    with app_client(tmp_path, FakeLLM([]), secrets={"HA_TOKEN": TOKEN}) as client:
        r = client.post(
            "/api/settings/home-assistant/test", json={"url": f"{ha_mcp.base_url}/api/mcp/"}
        )
        assert r.status_code == 200
        body = r.json()
        assert body["state"] == "ok" and body["error"] is None
        assert "echo" in [t["name"] for t in body["tools"]]
        assert TOKEN not in r.text


def test_home_assistant_test_rejects_a_bad_address(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.post("/api/settings/home-assistant/test", json={"url": "ha.local"})
        assert r.status_code == 400
        assert [e["path"] for e in r.json()["errors"]] == ["home_assistant.url"]


def test_home_assistant_test_without_token_reports_the_error(tmp_path, ha_mcp):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.post("/api/settings/home-assistant/test", json={"url": ha_mcp.base_url})
        assert r.status_code == 200
        assert r.json()["state"] == "error"


def test_reconnect(tmp_path, http_mcp_url):
    text = f"{VALID}mcpServers:\n  fix:\n    type: http\n    url: {http_mcp_url}\n"
    with app_client(tmp_path, FakeLLM([]), config_text=text) as client:
        r = client.post("/api/settings/mcp/fix/reconnect")
        assert r.status_code == 204 and r.content == b""
        assert client.post("/api/settings/mcp/nope/reconnect").status_code == 404


def oauth_text(url: str) -> str:
    return f"{VALID}mcpServers:\n  o:\n    type: http\n    url: {url}\n"


def follow(authorization_url: str) -> str:
    response = httpx2.get(authorization_url)
    assert response.status_code in (302, 307), response.text
    return response.headers["location"]


def test_oauth_routes_round_trip(tmp_path, oauth_mcp: OAuthMcp):
    with app_client(tmp_path, FakeLLM([]), config_text=oauth_text(oauth_mcp.url)) as client:
        [server] = client.get("/api/settings").json()["servers"]
        assert server["state"] == "needs_login" and server["login"] is None
        r = client.post("/api/settings/mcp/o/oauth/start")
        assert r.status_code == 200
        start = r.json()
        assert set(start) == {"authorization_url", "expires_at"}
        assert datetime.fromisoformat(start["expires_at"]) > datetime.now(UTC)
        [server] = client.get("/api/settings").json()["servers"]
        assert server["login"] == start
        location = follow(start["authorization_url"])
        r = client.post("/api/settings/mcp/o/oauth/finish", json={"url": location})
        assert r.status_code == 200
        expires = r.json()["token_expires_at"]
        assert datetime.fromisoformat(expires) > datetime.now(UTC)
        body = wait_until(client, lambda b: b["servers"][0]["state"] == "connected")
        [server] = body["servers"]
        assert server["login"] is None and server["token_expires_at"] == expires
        assert server["auth"] == "oauth"
        r = client.delete("/api/settings/mcp/o/oauth")
        assert r.status_code == 204
        assert not (tmp_path / "data" / "oauth" / "o.json").exists()
        body = wait_until(client, lambda b: b["servers"][0]["state"] == "needs_login")
        assert body["servers"][0]["token_expires_at"] is None


def test_finish_bad_url_is_400_not_500(tmp_path, oauth_mcp: OAuthMcp):
    with app_client(tmp_path, FakeLLM([]), config_text=oauth_text(oauth_mcp.url)) as client:
        pasted = "not a url at all"
        r = client.post("/api/settings/mcp/o/oauth/finish", json={"url": pasted})
        assert r.status_code == 400 and r.json() == {"error": "No login in progress. Start again."}
        start = client.post("/api/settings/mcp/o/oauth/start").json()
        r = client.post("/api/settings/mcp/o/oauth/finish", json={"url": pasted})
        assert r.status_code == 400 and "code" in r.json()["error"]
        pasted = "http://localhost:8765/oauth/callback?state=leaky-value"
        r = client.post("/api/settings/mcp/o/oauth/finish", json={"url": pasted})
        assert r.status_code == 400 and "leaky-value" not in r.text
        [server] = client.get("/api/settings").json()["servers"]
        assert server["login"] == start


def test_oauth_cancel_pending(tmp_path, oauth_mcp: OAuthMcp):
    with app_client(tmp_path, FakeLLM([]), config_text=oauth_text(oauth_mcp.url)) as client:
        client.post("/api/settings/mcp/o/oauth/start")
        r = client.delete("/api/settings/mcp/o/oauth/pending")
        assert r.status_code == 204
        [server] = client.get("/api/settings").json()["servers"]
        assert server["login"] is None


def test_disconnect_cancels_pending_login(tmp_path, oauth_mcp: OAuthMcp):
    with app_client(tmp_path, FakeLLM([]), config_text=oauth_text(oauth_mcp.url)) as client:
        client.post("/api/settings/mcp/o/oauth/start")
        assert client.delete("/api/settings/mcp/o/oauth").status_code == 204
        [server] = client.get("/api/settings").json()["servers"]
        assert server["login"] is None
        assert client.delete("/api/settings/mcp/nope/oauth").status_code == 404


def test_oauth_start_refuses_non_oauth_servers(tmp_path):
    text = (
        f"{VALID}mcpServers:\n"
        "  local:\n    type: stdio\n    command: /bin/false\n"
        "  hdr:\n    type: http\n    url: http://hdr.invalid/mcp\n"
        "    headers:\n      authorization: Bearer x\n"
    )
    with app_client(tmp_path, FakeLLM([]), config_text=text) as client:
        for server_id in ("local", "hdr", "nope"):
            r = client.post(f"/api/settings/mcp/{server_id}/oauth/start")
            assert r.status_code == 400
            assert r.json() == {"error": "This server does not use OAuth sign-in."}


def test_oauth_routes_when_runtime_not_running(tmp_path):
    with app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client:
        not_running = {"error": "The backend is not running. Fix the config first."}
        r = client.post("/api/settings/mcp/o/oauth/start")
        assert r.status_code == 409 and r.json() == not_running
        r = client.post("/api/settings/mcp/o/oauth/finish", json={"url": "http://x/?code=1"})
        assert r.status_code == 409 and r.json() == not_running
        assert client.delete("/api/settings/mcp/o/oauth/pending").status_code == 204


def test_clients_counts_open_sockets(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        with client.websocket_connect(WS_URL) as ws:
            ws.receive_json()
            assert client.get("/api/settings").json()["clients"] == 1
        wait_until(client, lambda b: b["clients"] == 0)


def test_password_required_when_set(tmp_path, monkeypatch):
    with app_client(tmp_path, FakeLLM([])) as client:
        monkeypatch.setenv("ADMIN_PASSWORD", "pw")
        r = client.get("/api/settings")
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == 'Basic realm="assist-companion settings"'
        assert client.get("/api/settings", auth=("x", "wrong")).status_code == 401
        assert client.get("/settings").status_code == 401
        assert client.put("/api/settings/secrets/A", json={"value": "v"}).status_code == 401
        assert client.put("/api/settings/config", json={"config": {}}).status_code == 401
        assert client.put("/api/settings/config/raw", json={"text": VALID}).status_code == 401
        assert client.post("/api/settings/validate", json={"config": {}}).status_code == 401
        assert client.post("/api/settings/mcp/o/reconnect").status_code == 401
        assert client.post("/api/settings/mcp/o/oauth/start").status_code == 401
        assert client.delete("/api/settings/mcp/o/oauth").status_code == 401
        assert client.get("/api/settings", auth=("x", "pw")).status_code == 200
        assert client.get("/api/settings", auth=("x", "pw")).json()["auth_enabled"] is True
        assert client.get("/settings", auth=("x", "pw")).status_code == 200


def test_malformed_auth_header_is_401(tmp_path, monkeypatch):
    with app_client(tmp_path, FakeLLM([])) as client:
        monkeypatch.setenv("ADMIN_PASSWORD", "pw")
        for header in ("Basic !!!", "Bearer pw", "Basic"):
            r = client.get("/api/settings", headers={"Authorization": header})
            assert r.status_code == 401


def test_raw_save_invalid_config_returns_error_and_keeps_file(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before = paths.config.read_text()
        r = client.put("/api/settings/config/raw", json={"text": "llm: {}\n"})
        assert r.status_code == 400 and "llm" in r.json()["error"]
        assert paths.config.read_text() == before


def test_raw_save_keeps_comments_and_reloads(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        new = "# my comment\n" + paths.config.read_text().replace(
            "idle_timeout_minutes: 25", "idle_timeout_minutes: 5"
        )
        r = client.put("/api/settings/config/raw", json={"text": new})
        assert r.status_code == 200
        assert r.json()["config_raw"] is None
        assert paths.config.read_text() == new
        config = current(client).config
        assert config is not None and config.session.idle_timeout_minutes == 5


def test_set_secret_is_write_only(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        r = client.put("/api/settings/secrets/NEW_KEY", json={"value": "v-secret"})
        assert r.status_code == 204 and r.content == b""
        body = client.get("/api/settings")
        assert "v-secret" not in body.text
        entry = next(s for s in body.json()["secrets"] if s["name"] == "NEW_KEY")
        assert entry == {"name": "NEW_KEY", "source": "file", "used_by": []}
        assert yaml.safe_load((paths.data / "secrets.yaml").read_text()) == {"NEW_KEY": "v-secret"}
        assert client.put("/api/settings/secrets/bad-name", json={"value": "v"}).status_code == 400


def test_set_secret_reloads_runtime(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        before = current(client)
        client.put("/api/settings/secrets/NEW_KEY", json={"value": "v"})
        assert current(client) is not before


def test_delete_secret(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]), secrets={"OLD": "x"})
    with client:
        assert client.delete("/api/settings/secrets/OLD").status_code == 204
        assert client.get("/api/settings").json()["secrets"] == []
        assert yaml.safe_load((paths.data / "secrets.yaml").read_text()) == {}
        assert client.delete("/api/settings/secrets/bad-name").status_code == 400


def test_malformed_bodies_do_not_echo_values(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.put("/api/settings/secrets/NEW_KEY", json={"value": ["leaked-value"]})
        assert r.status_code == 422 and "leaked-value" not in r.text
        r = client.post("/api/settings/mcp/o/oauth/finish", json={"url": ["leaked-value"]})
        assert r.status_code == 422 and "leaked-value" not in r.text


def test_cross_origin_writes_are_rejected(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before = paths.config.read_text()
        data = config_data(session={"idle_timeout_minutes": 5})
        r = client.put("/api/settings/config", json={"config": data}, headers=EVIL_ORIGIN)
        assert r.status_code == 403
        r = client.put("/api/settings/config/raw", json={"text": VALID}, headers=EVIL_ORIGIN)
        assert r.status_code == 403
        assert paths.config.read_text() == before
        r = client.put("/api/settings/secrets/A", json={"value": "v"}, headers=EVIL_ORIGIN)
        assert r.status_code == 403
        assert client.delete("/api/settings/secrets/A", headers=EVIL_ORIGIN).status_code == 403
        assert not (paths.data / "secrets.yaml").exists()
        for path in ("mcp/o/reconnect", "mcp/o/oauth/start", "validate"):
            r = client.post(f"/api/settings/{path}", json={}, headers=EVIL_ORIGIN)
            assert r.status_code == 403
        assert client.delete("/api/settings/mcp/o/oauth", headers=EVIL_ORIGIN).status_code == 403


def test_same_origin_writes_work(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        data = config_data(session={"idle_timeout_minutes": 5})
        r = client.put("/api/settings/config", json={"config": data}, headers=SAME_ORIGIN)
        assert r.status_code == 200
        r = client.put("/api/settings/secrets/A", json={"value": "v"}, headers=SAME_ORIGIN)
        assert r.status_code == 204


def test_settings_page_shell(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        assert 'id="nav"' in page
        for text in (
            "Unsaved changes",
            "Validate",
            "Save and apply",
            "Set ADMIN_PASSWORD in the container environment",
            "Changes made while saving are not saved yet.",
        ):
            assert text in page


def test_settings_page_mcp_tools_and_debug_views(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        for text in (
            "After you sign in, your browser lands on a page that fails to load.",
            "Finish login",
            "OAuth client (optional)",
            "Always load",
            "Enabled",
            "Live log",
            "No MCP tools",
        ):
            assert text in page
        assert "Coming in the next step." not in page


def test_settings_page_model_picker(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        for text in (
            "Same as conversation model",
            "Reload models",
            "not in the fetched list",
            "/api/settings/llm/models",
        ):
            assert text in page


def test_settings_page_has_reasoning_effort_select(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        assert "Provider default" in page


def test_settings_page_has_no_svg_fonts_or_inner_html(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        assert "<svg" not in page
        assert "fonts.googleapis" not in page
        assert "innerHTML" not in page


def test_settings_page_uses_text_not_icon_characters(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        icons = [ch for ch in page if ch == "\u00d7" or ord(ch) >= 0x2190]
        assert icons == []
        assert page.count('text: "Remove"') == 2


def test_settings_page_uses_settings_routes(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        for route in (
            "/api/settings/validate",
            "/api/settings/config",
            "/api/settings/config/raw",
            "/api/settings/secrets/",
            "/api/settings/mcp/test",
            "/reconnect",
            "/oauth/start",
            "/oauth/finish",
            "/oauth/pending",
            "/api/debug/turns",
            "/api/debug/logs",
            "/api/debug/logs/stream",
        ):
            assert route in page


def test_unreadable_secrets_file_keeps_settings_usable(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    (paths.data / "secrets.yaml").mkdir()
    with client:
        r = client.get("/api/settings")
        assert r.status_code == 200
        body = r.json()
        assert body["secrets"] == [] and body["runtime_error"] is not None
        r = client.put("/api/settings/secrets/NEW_KEY", json={"value": "v-secret"})
        assert r.status_code == 400 and "v-secret" not in r.text
        assert client.delete("/api/settings/secrets/NEW_KEY").status_code == 400


def run_turn(client: TestClient, text: str) -> None:
    with client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json() == {"type": "state", "state": "idle"}
        ws.send_json({"type": "text", "text": text})
        while ws.receive_json() != {"type": "state", "state": "idle"}:
            pass


def test_debug_routes_require_admin_and_return_data(tmp_path, monkeypatch):
    llm = FakeLLM([[TextDelta("Hi"), Completion("Hi", [])]])
    secrets = {"HA_TOKEN": "abcdefgh123"}
    with app_client(tmp_path, llm, secrets=secrets) as client:
        run_turn(client, "hello abcdefgh123")
        logging.getLogger("companion.test").warning("echo HA_TOKEN=abcdefgh123")
        monkeypatch.setenv("ADMIN_PASSWORD", "pw")
        for path in ("turns", "logs", "logs/stream"):
            assert client.get(f"/api/debug/{path}").status_code == 401
        auth = ("x", "pw")
        r = client.get("/api/debug/turns", auth=auth)
        assert r.headers["content-type"] == "application/json"
        [turn] = r.json()
        assert turn["user"] == "hello [secret HA_TOKEN]" and turn["reply"] == "Hi"
        assert turn["session_id"] == current(client).sessions.current().id  # type: ignore[union-attr]
        assert turn["budget"] == 100000 and turn["error"] is None
        [round_] = turn["rounds"]
        assert set(round_["tokens"]) == {"system", "memory", "summaries", "tools", "conversation"}
        assert "tool_search" in round_["tools"]
        assert round_["messages"] == 1
        [message] = turn["history"]
        assert message["role"] == "user" and is_stamped(message["content"])
        assert strip_stamp(message["content"]) == "hello [secret HA_TOKEN]"
        logs = client.get("/api/debug/logs", auth=auth).json()
        [record] = [r for r in logs if r["logger"] == "companion.test"]
        assert record["message"] == "echo HA_TOKEN=[secret HA_TOKEN]"
        assert record["level"] == "WARNING"
        later = client.get("/api/debug/logs", params={"after": record["seq"]}, auth=auth).json()
        assert all(r["seq"] > record["seq"] for r in later)
        assert client.get("/api/debug/logs?after=x", auth=auth).status_code == 422
        params = {"after": record["seq"] - 1}
        with client.stream("GET", "/api/debug/logs/stream", params=params, auth=auth) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            lines = (line for line in r.iter_lines() if line)
            # The boot event lets the page tell a restarted backend, which numbers lines anew
            assert next(lines) == "event: boot"
            started_at = client.get("/api/settings", auth=auth).json()["started_at"]
            assert json.loads(next(lines).removeprefix("data: ")) == {"started_at": started_at}
            line = next(lines)
            assert line.startswith("data: ")
            assert json.loads(line.removeprefix("data: ")) == record


def test_debug_survives_reload(tmp_path):
    llm = FakeLLM([[TextDelta("Hi"), Completion("Hi", [])]])
    with app_client(tmp_path, llm) as client:
        run_turn(client, "hello")
        data = config_data(session={"idle_timeout_minutes": 5})
        assert client.put("/api/settings/config", json={"config": data}).status_code == 200
        assert [t["user"] for t in client.get("/api/debug/turns").json()] == ["hello"]


def test_reconnect_when_runtime_not_running(tmp_path):
    with app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client:
        r = client.post("/api/settings/mcp/o/reconnect")
        assert r.status_code == 409
        assert r.json() == {"error": "The backend is not running. Fix the config first."}


def test_disconnect_reports_unlink_failure(tmp_path, monkeypatch, oauth_mcp: OAuthMcp):
    def failing_unlink(self, missing_ok=False):
        raise PermissionError("denied /secret/path")

    with app_client(tmp_path, FakeLLM([]), config_text=oauth_text(oauth_mcp.url)) as client:
        monkeypatch.setattr(Path, "unlink", failing_unlink)
        r = client.delete("/api/settings/mcp/o/oauth")
        assert r.status_code == 400
        assert r.json() == {"error": "Could not remove the stored login."}


def test_bad_token_timestamp_gives_null_expiry(tmp_path, oauth_mcp: OAuthMcp):
    client, paths = app_client_with_paths(
        tmp_path, FakeLLM([]), config_text=oauth_text(oauth_mcp.url)
    )
    (paths.data / "oauth").mkdir()
    token = {"access_token": "acc-token-1", "token_type": "Bearer", "expires_in": 60}
    (paths.data / "oauth" / "o.json").write_text(
        json.dumps({"server_url": oauth_mcp.url, "tokens": token, "obtained_at": "not a date"})
    )
    with client:
        r = client.get("/api/settings")
        assert r.status_code == 200
        [server] = r.json()["servers"]
        assert server["token_expires_at"] is None


DEEP_YAML = "a: " + "[" * 5000 + "]" * 5000


def test_deeply_nested_yaml_is_an_error_not_a_crash(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        r = client.put("/api/settings/config/raw", json={"text": DEEP_YAML})
        assert r.status_code == 400
        assert r.json() == {"error": "Invalid YAML: nested too deeply"}
        paths.config.write_text(DEEP_YAML)
        body = client.get("/api/settings").json()
        assert body["errors"] == [{"path": "", "message": "Invalid YAML: nested too deeply"}]


LEAKY_SECRET = "hunter2-long-value"
LEAKY_TOKEN = "tok-access-123456"


def store_token(data_dir: Path, server_id: str, token: str) -> None:
    oauth_dir = data_dir / "oauth"
    oauth_dir.mkdir(exist_ok=True)
    stored = {"tokens": {"access_token": token, "token_type": "Bearer"}}
    (oauth_dir / f"{server_id}.json").write_text(json.dumps(stored))


def test_server_error_is_redacted(tmp_path):
    command = f"/nonexistent/{LEAKY_SECRET}/{LEAKY_TOKEN}"
    text = f"{VALID}mcpServers:\n  bad:\n    type: stdio\n    command: {command}\n"
    client, paths = app_client_with_paths(
        tmp_path, FakeLLM([]), config_text=text, secrets={"S": LEAKY_SECRET}
    )
    store_token(paths.data, "other", LEAKY_TOKEN)
    with client:
        body = wait_until(client, lambda b: b["servers"][0]["state"] == "error")
        error = body["servers"][0]["error"]
        assert "[secret S]" in error and "[oauth token]" in error
        assert LEAKY_SECRET not in error and LEAKY_TOKEN not in error


def test_runtime_error_is_redacted(tmp_path):
    paths = write_paths(tmp_path, secrets={"S": LEAKY_SECRET})
    store_token(paths.data, "other", LEAKY_TOKEN)

    def leaky_llm(config, store):
        raise RuntimeError(f"bad key {LEAKY_SECRET} for {LEAKY_TOKEN}")

    holder = RuntimeHolder(paths, llm_factory=leaky_llm)
    with TestClient(create_app(holder), base_url="http://127.0.0.1") as client:
        body = client.get("/api/settings").json()
        assert body["runtime_error"] == "RuntimeError: bad key [secret S] for [oauth token]"


def models_body(base_url: str, api_key: str = "") -> dict[str, str]:
    return {"base_url": base_url, "api_key": api_key}


def test_list_models_route(tmp_path):
    seen: list[str | None] = []
    with serve_models(seen) as url:
        with app_client(tmp_path, FakeLLM([]), secrets={"KEY": "the-key-value"}) as client:
            r = client.post("/api/settings/llm/models", json=models_body(url, "${KEY}"))
            assert r.status_code == 200
            assert r.json() == {"models": ["A", "b"]}
            assert seen == ["Bearer the-key-value"]
            r = client.post("/api/settings/llm/models", json=models_body(url))
            assert r.json() == {"models": ["A", "b"]}


def test_list_models_errors(tmp_path):
    seen: list[str | None] = []
    secrets = {"KEY": "the-key-value"}
    with app_client(tmp_path, FakeLLM([]), secrets=secrets) as client:
        path = "/api/settings/llm/models"
        started = time.monotonic()
        r = client.post(path, json=models_body("http://127.0.0.1:1/v1", "${KEY}"))
        assert time.monotonic() - started < 12
        assert r.status_code == 400
        assert r.json()["error"].startswith("Could not list models: ")
        assert "the-key-value" not in r.text
        with serve_models(seen, status=401) as url:
            r = client.post(path, json=models_body(url, "${KEY}"))
            assert r.status_code == 400
            assert r.json()["error"].startswith("Could not list models: ")
            assert "the-key-value" not in r.text
        with serve_models(seen, status=401) as url:
            r = client.post(path, json=models_body(url, "typed-key-98765"))
            assert r.status_code == 400
            assert "[api key]" in r.text and "typed-key-98765" not in r.text
        with serve_models(seen, body="<html>not json</html>") as url:
            r = client.post(path, json=models_body(url, "${KEY}"))
            assert r.status_code == 400 and "error" in r.json()
        r = client.post(path, json=models_body("  "))
        assert r.status_code == 400 and r.json() == {"error": "Set the base URL first."}
        r = client.post(path, json=models_body("http://127.0.0.1:1/v1", "${NOPE}"))
        assert r.status_code == 400 and r.json() == {"error": "Secret NOPE is not set."}


def test_comment_reference_is_not_a_secret(tmp_path):
    text = VALID + "# use ${NAME} here\n"
    with app_client(tmp_path, FakeLLM([]), config_text=text) as client:
        assert client.get("/api/settings").json()["secrets"] == []


STT_SECTION = {"model": "stt-model", "api_key": "${KEY}"}
TTS_SECTION = {"model": "tts-model", "voice": "alto", "api_key": "${KEY}"}


def test_stt_test_endpoint(tmp_path):
    state = SpeechState(transcript="testing one two three")
    with serve_speech(state) as url:
        with app_client(tmp_path, FakeLLM([]), secrets={"KEY": "the-key-value"}) as client:
            body = {"stt": {"base_url": url, **STT_SECTION}}
            r = client.post("/api/settings/stt/test", json=body)
            assert r.status_code == 200
            assert r.json()["text"] == "testing one two three"
            assert isinstance(r.json()["ms"], int)
            assert state.fields[0]["model"] == "stt-model"
            assert state.uploads[0][:4] == b"RIFF"


def test_tts_test_endpoint(tmp_path):
    state = SpeechState()
    with serve_speech(state) as url:
        with app_client(tmp_path, FakeLLM([]), secrets={"KEY": "the-key-value"}) as client:
            body = {"tts": {"base_url": url, **TTS_SECTION}}
            r = client.post("/api/settings/tts/test", json=body)
            assert r.status_code == 200
            result = r.json()
            assert state.inputs == ["Hello, this is a voice test."]
            assert result["seconds"] == pytest.approx(13440 / 2 / 24000, abs=0.01)
            assert result["first_audio_ms"] <= result["ms"]


def test_speech_test_validation_errors(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.post("/api/settings/stt/test", json={"stt": {"base_url": "", "model": ""}})
        assert r.status_code == 422
        paths = {e["path"] for e in r.json()["errors"]}
        assert paths == {"stt.base_url", "stt.model"}
        r = client.post("/api/settings/tts/test", json={"tts": {"base_url": "http://x/v1"}})
        assert r.status_code == 422
        assert {e["path"] for e in r.json()["errors"]} == {"tts.model", "tts.voice"}


def test_speech_test_endpoints_need_admin(tmp_path, monkeypatch):
    with app_client(tmp_path, FakeLLM([])) as client:
        monkeypatch.setenv("ADMIN_PASSWORD", "pw")
        assert client.post("/api/settings/stt/test", json={"stt": {}}).status_code == 401
        assert client.post("/api/settings/tts/test", json={"tts": {}}).status_code == 401


def test_speech_test_error_has_no_secret(tmp_path):
    secrets = {"KEY": "the-key-value"}
    dead = "http://127.0.0.1:1/v1"
    with app_client(tmp_path, FakeLLM([]), secrets=secrets) as client:
        tts = {"base_url": dead, "model": "m", "voice": "v", "api_key": "typed-key-98765"}
        r = client.post("/api/settings/tts/test", json={"tts": tts})
        assert r.status_code == 400
        assert r.json()["error"].startswith("Could not synthesize: ")
        assert "typed-key-98765" not in r.text
        stt = {"base_url": dead, "model": "m", "api_key": "${KEY}"}
        r = client.post("/api/settings/stt/test", json={"stt": stt})
        assert r.status_code == 400
        assert r.json()["error"].startswith("Could not transcribe: ")
        assert "the-key-value" not in r.text
        stt["api_key"] = "${NOPE}"
        r = client.post("/api/settings/stt/test", json={"stt": stt})
        assert r.status_code == 400
        assert r.json() == {"error": "Secret NOPE is not set."}


def test_settings_page_has_speech_groups(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        for text in (
            'prefix: "stt"',
            'prefix: "tts"',
            "/api/settings/stt/test",
            "/api/settings/tts/test",
            "Not set up",
        ):
            assert text in page


def test_reminders_list_and_cancel(tmp_path: Path) -> None:
    client = app_client(tmp_path, FakeLLM([]))
    with client:
        store = current(client).reminders
        assert store is not None
        reminder = store.create("stretch", in_minutes=30)
        listed = client.get("/api/settings/reminders").json()
        assert listed["error"] is None
        assert [item["id"] for item in listed["items"]] == [reminder.id]
        assert "stretch" in listed["items"][0]["line"]
        assert client.delete(f"/api/settings/reminders/{reminder.id}").status_code == 204
        assert client.get("/api/settings/reminders").json()["items"] == []
        missing = client.delete(f"/api/settings/reminders/{reminder.id}")
        assert missing.status_code == 404
        assert missing.json() == {"error": f"No reminder {reminder.id}."}


def test_reminders_503_when_not_configured(tmp_path: Path) -> None:
    client = app_client(tmp_path, FakeLLM([]), "llm: {}\n")
    with client:
        response = client.get("/api/settings/reminders")
    assert response.status_code == 503
    assert response.json()["error"].startswith("Backend is not configured: ")


def test_reminders_invalid_file_reports_error(tmp_path: Path) -> None:
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    (paths.data / "reminders.json").write_text("not json")
    with client:
        body = client.get("/api/settings/reminders").json()
    assert body["items"] == []
    assert "reminders.json" in body["error"]


def test_settings_page_has_reminders_card(tmp_path: Path) -> None:
    client = app_client(tmp_path, FakeLLM([]))
    with client:
        page = client.get("/settings").text
    assert 'id: "reminders-card"' in page


def test_alarm_media_round_trip(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        assert client.get("/api/settings/alarm-media").json() == {"files": []}
        r = client.put(
            "/api/settings/alarm-media",
            content=b"video",
            headers={**SAME_ORIGIN, "X-Media-Name": "my%20clip.MP4"},
        )
        assert r.status_code == 200
        entry = {
            "name": "my-clip.mp4",
            "size": 5,
            "kind": "video",
            "url": "/alarm-media/my-clip.mp4",
        }
        assert r.json() == entry
        assert client.get("/api/settings/alarm-media").json() == {"files": [entry]}
        assert client.get("/alarm-media/my-clip.mp4").content == b"video"
        assert (
            client.delete("/api/settings/alarm-media/my-clip.mp4", headers=SAME_ORIGIN).status_code
            == 204
        )
        assert (
            client.delete("/api/settings/alarm-media/my-clip.mp4", headers=SAME_ORIGIN).status_code
            == 404
        )
        assert client.get("/api/settings/alarm-media").json() == {"files": []}


def test_reminder_media_upload_list_delete(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        assert client.get("/api/settings/reminder-media").json() == {"files": []}
        r = client.put(
            "/api/settings/reminder-media",
            content=b"gif",
            headers={**SAME_ORIGIN, "X-Media-Name": "cat.GIF"},
        )
        assert r.status_code == 200
        entry = {"name": "cat.gif", "size": 3, "kind": "image", "url": "/reminder-media/cat.gif"}
        assert r.json() == entry
        assert client.get("/api/settings/reminder-media").json() == {"files": [entry]}
        assert client.get("/api/settings/alarm-media").json() == {"files": []}
        assert client.get("/reminder-media/cat.gif").content == b"gif"
        refused = client.put(
            "/api/settings/reminder-media",
            content=b"x",
            headers={**SAME_ORIGIN, "X-Media-Name": "a.mp3"},
        )
        assert refused.status_code == 400
        assert "GIF" in refused.json()["error"]
        path = "/api/settings/reminder-media/cat.gif"
        assert client.delete(path, headers=SAME_ORIGIN).status_code == 204
        assert client.delete(path, headers=SAME_ORIGIN).status_code == 404
        assert client.get("/api/settings/reminder-media").json() == {"files": []}


def test_alarm_media_upload_errors(tmp_path, monkeypatch):
    monkeypatch.setattr("companion.settings_api.MEDIA_MAX_BYTES", 4)
    with app_client(tmp_path, FakeLLM([])) as client:
        headers = {**SAME_ORIGIN, "X-Media-Name": "a.mp3"}
        assert (
            client.put("/api/settings/alarm-media", content=b"12345", headers=headers).status_code
            == 413
        )
        r = client.put(
            "/api/settings/alarm-media",
            content=b"1",
            headers={**SAME_ORIGIN, "X-Media-Name": "a.txt"},
        )
        assert r.status_code == 400
        # The name is checked before the body is read, so a big body with a bad name is a 400
        r = client.put(
            "/api/settings/alarm-media",
            content=b"12345",
            headers={**SAME_ORIGIN, "X-Media-Name": "a.html"},
        )
        assert r.status_code == 400
        assert "MP3" in r.json()["error"]
        assert client.get("/api/settings/alarm-media").json() == {"files": []}


def test_alarm_media_writes_refuse_cross_origin(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.put(
            "/api/settings/alarm-media",
            content=b"1",
            headers={**EVIL_ORIGIN, "X-Media-Name": "a.mp3"},
        )
        assert r.status_code == 403
        assert (
            client.delete("/api/settings/alarm-media/a.mp3", headers=EVIL_ORIGIN).status_code == 403
        )


def test_settings_page_home_assistant_section(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        for text in (
            "Home Assistant",
            "Managed in the Home Assistant section",
            "Test connection",
            "/api/settings/home-assistant/test",
            "Automatic (the player that is playing)",
        ):
            assert text in page


def test_settings_page_has_ring_media_card(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        assert 'cardId: "alarm-media-card"' in page
        assert 'cardId: "reminder-media-card"' in page
        assert "Ring sounds and videos" in page
        assert "Reminder pictures" in page


def test_alarm_media_concurrent_uploads_get_distinct_names(tmp_path):
    import asyncio

    import httpx

    async def run(client_app):
        transport = httpx.ASGITransport(app=client_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
            headers = {**SAME_ORIGIN, "X-Media-Name": "x.mp3"}
            return await asyncio.gather(
                *(
                    http.put("/api/settings/alarm-media", content=b"a" * 10, headers=headers)
                    for _ in range(2)
                )
            )

    with app_client(tmp_path, FakeLLM([])) as client:
        responses = asyncio.run(run(client.app))
        names = sorted(r.json()["name"] for r in responses)
        assert names == ["x-2.mp3", "x.mp3"]


FIXTURE_TOKEN = {"HA_TOKEN": "fixture-token"}


def ha_config_text(base_url: str, extra: str = "") -> str:
    return f"{VALID}home_assistant:\n  url: {base_url}\n{extra}"


def test_home_assistant_section_connects_and_lists_tools(tmp_path, ha_mcp):
    text = ha_config_text(ha_mcp.base_url)
    with app_client(tmp_path, FakeLLM([]), config_text=text, secrets=FIXTURE_TOKEN) as client:
        body = client.get("/api/settings").json()
        [server] = body["servers"]
        assert server["name"] == "home_assistant" and server["state"] == "connected"
        assert [t["name"] for t in server["tools"]] == ["echo"]
        assert "home_assistant__echo" in [t["name"] for t in body["tools"]]
        assert "/api/mcp" in ha_mcp.seen


def test_home_assistant_token_is_reported_and_required(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        data = config_data(home_assistant={"url": "http://ha.invalid:8123"})
        r = client.put("/api/settings/config", json={"config": data})
        assert r.status_code == 400
        assert {"path": "home_assistant", "message": "secret HA_TOKEN is not set"} in r.json()[
            "errors"
        ]
    text = ha_config_text("http://ha.invalid:8123")
    (tmp_path / "b").mkdir()
    with app_client(tmp_path / "b", FakeLLM([]), config_text=text) as client:
        secrets = client.get("/api/settings").json()["secrets"]
        assert {"name": "HA_TOKEN", "source": "none", "used_by": ["home_assistant"]} in secrets


def test_removing_the_section_drops_the_server(tmp_path, ha_mcp):
    text = ha_config_text(ha_mcp.base_url)
    with app_client(tmp_path, FakeLLM([]), config_text=text, secrets=FIXTURE_TOKEN) as client:
        assert [s["name"] for s in client.get("/api/settings").json()["servers"]] == [
            "home_assistant"
        ]
        r = client.put("/api/settings/config", json={"config": config_data()})
        assert r.status_code == 200
        assert client.get("/api/settings").json()["servers"] == []


def test_home_assistant_always_list_sets_tool_state(tmp_path, ha_mcp):
    text = ha_config_text(ha_mcp.base_url, "  always: []\n")
    with app_client(tmp_path, FakeLLM([]), config_text=text, secrets=FIXTURE_TOKEN) as client:
        tools = client.get("/api/settings").json()["tools"]
        [echo] = [t for t in tools if t["name"] == "home_assistant__echo"]
        assert echo["state"] == "deferred"


class FakeNotifyClient:
    def __init__(self, connected: bool = True, services: list[str] | None = None) -> None:
        self.connected = connected
        self.services = services or []
        self.calls: list[tuple[str, str, str | None, dict | None]] = []

    async def notify_services(self) -> list[str]:
        return self.services

    async def call_service(
        self, domain: str, service: str, entity_id: str | None, data: dict | None = None
    ) -> None:
        self.calls.append((domain, service, entity_id, data))


def use_notify_client(client: TestClient, fake: FakeNotifyClient) -> None:
    current(client).media = SimpleNamespace(client=fake)  # type: ignore[assignment]


def test_notify_services_without_ha(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.get("/api/settings/home-assistant/notify-services")
        assert r.status_code == 200
        assert r.json() == {"connected": False, "services": []}


def test_notify_services_while_disconnected(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        use_notify_client(client, FakeNotifyClient(connected=False))
        r = client.get("/api/settings/home-assistant/notify-services")
        assert r.json() == {"connected": False, "services": []}


def test_notify_services_lists_from_client(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        services = ["notify.mobile_app_test_phone", "notify.notify"]
        use_notify_client(client, FakeNotifyClient(services=services))
        r = client.get("/api/settings/home-assistant/notify-services")
        assert r.json() == {"connected": True, "services": services}


def test_notify_test_sends_normal_then_high(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        fake = FakeNotifyClient()
        use_notify_client(client, fake)
        r = client.post(
            "/api/settings/home-assistant/notify-test",
            json={"service": "notify.mobile_app_test_phone"},
        )
        assert r.status_code == 200
        assert r.json() == {"ok": True}
        assert [(c[0], c[1]) for c in fake.calls] == [("notify", "mobile_app_test_phone")] * 2
        normal, high = (c[3] for c in fake.calls)
        assert normal == {"title": "Test", "message": "Normal priority test from Nova"}
        assert high is not None
        assert high["message"] == "High priority test from Nova"
        assert high["data"]["priority"] == "high"


def test_notify_test_rejects_non_notify_service(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        fake = FakeNotifyClient()
        use_notify_client(client, fake)
        r = client.post(
            "/api/settings/home-assistant/notify-test", json={"service": "light.turn_on"}
        )
        assert r.status_code == 400
        assert "notify." in r.json()["error"]
        assert fake.calls == []


def test_notify_test_without_ha_is_400(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.post(
            "/api/settings/home-assistant/notify-test",
            json={"service": "notify.mobile_app_test_phone"},
        )
        assert r.status_code == 400
        assert r.json()["error"]


def test_settings_page_has_phone_notification_controls(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        for text in (
            "/api/settings/home-assistant/notify-services",
            "/api/settings/home-assistant/notify-test",
            "Phone notification",
            "Sound through Do Not Disturb (high priority) for",
            "Important reminders",
            "Timers left ringing",
            "Other reminders",
            "Send test notification",
            "no longer exists in Home Assistant",
            "Phone notification needs Home Assistant.",
        ):
            assert text in page


HA_CONFIG = VALID + "home_assistant:\n  url: http://ha.local:8123\n"


def test_settings_lists_calendars(tmp_path, monkeypatch):
    import httpx

    from companion import settings_api
    from companion.calendars import CalendarClient

    def handle(request):
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(200, json=[{"entity_id": "calendar.work", "name": "Work"}])

    class Fake(CalendarClient):
        def __init__(self, url, token):
            super().__init__(url, token, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(settings_api, "CalendarClient", Fake)
    with app_client(tmp_path, FakeLLM([]), HA_CONFIG, secrets={"HA_TOKEN": "tok"}) as client:
        r = client.get("/api/settings/calendars")
        assert r.json() == {"calendars": [{"id": "calendar.work", "name": "Work"}]}


def test_settings_calendars_without_home_assistant(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        assert "error" in client.get("/api/settings/calendars").json()


def test_settings_calendars_without_token(tmp_path):
    with app_client(tmp_path, FakeLLM([]), HA_CONFIG) as client:
        assert "HA_TOKEN" in client.get("/api/settings/calendars").json()["error"]


def test_settings_state_has_calendar_scan_status(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        assert client.get("/api/settings").json()["calendar_scan"] is None
    text = HA_CONFIG + "  calendars: [calendar.work]\n"
    (tmp_path / "on").mkdir()
    with app_client(tmp_path / "on", FakeLLM([]), text, secrets={"HA_TOKEN": "tok"}) as client:
        status = client.get("/api/settings").json()["calendar_scan"]
        assert set(status) == {"last_run", "ok", "message"}
