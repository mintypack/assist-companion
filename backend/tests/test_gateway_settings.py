import yaml
from conftest import app_client, app_client_with_paths
from fakes import FakeLLM
from fastapi.testclient import TestClient

from companion.runtime import Runtime

SAME_ORIGIN = {"Origin": "http://127.0.0.1"}
EVIL_ORIGIN = {"Origin": "http://evil.example"}


def current(client: TestClient) -> Runtime:
    return client.app.state.holder.current  # type: ignore[attr-defined]


def test_get_settings_never_returns_secret_values(tmp_path):
    with app_client(tmp_path, FakeLLM([]), secrets={"HA_TOKEN": "super-secret"}) as client:
        body = client.get("/api/settings").text
        assert "super-secret" not in body and '"HA_TOKEN"' in body


def test_get_settings_shape(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        body = client.get("/api/settings").json()
        assert body["auth_enabled"] is False
        assert body["error"] is None
        assert "idle_timeout_minutes: 25" in body["config_text"]
        assert body["servers"] == []
        assert {t["server"] for t in body["tools"]} == {"built-in"}


def test_secrets_list_referenced_and_file_names(tmp_path, monkeypatch):
    monkeypatch.setenv("FROM_ENV", "x")
    text = 'llm:\n  base_url: http://llm.invalid/v1\n  model: m\n  api_key: "${FROM_ENV}"\n'
    secrets = {"IN_FILE": "y"}
    with app_client(tmp_path, FakeLLM([]), config_text=text, secrets=secrets) as client:
        assert client.get("/api/settings").json()["secrets"] == [
            {"name": "FROM_ENV", "source": "env"},
            {"name": "IN_FILE", "source": "file"},
        ]


def test_save_invalid_config_returns_error_and_keeps_file(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before = paths.config.read_text()
        r = client.put("/api/settings/config", json={"text": "llm: {}\n"})
        assert r.status_code == 400 and "llm" in r.json()["error"]
        assert paths.config.read_text() == before


def test_save_valid_config_reloads(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        new = paths.config.read_text().replace(
            "idle_timeout_minutes: 25", "idle_timeout_minutes: 5"
        )
        r = client.put("/api/settings/config", json={"text": new})
        assert r.status_code == 200
        assert r.json()["config_text"] == new
        config = current(client).config
        assert config is not None and config.session.idle_timeout_minutes == 5


def test_save_keeps_comments(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        new = "# my comment\n" + paths.config.read_text()
        assert client.put("/api/settings/config", json={"text": new}).status_code == 200
        assert paths.config.read_text() == new


def test_invalid_config_serves_settings_with_error(tmp_path):
    with app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client:
        assert client.get("/settings").status_code == 200
        body = client.get("/api/settings").json()
        assert "llm" in body["error"]
        assert body["config_text"] == "llm: {}\n"
        assert body["servers"] == []
        assert body["tools"] == []


def test_save_fixes_error_runtime(tmp_path):
    with app_client(tmp_path, FakeLLM([]), config_text="llm: {}\n") as client:
        good = "llm:\n  base_url: http://llm.invalid/v1\n  model: m\n"
        body = client.put("/api/settings/config", json={"text": good}).json()
        assert body["error"] is None
        assert current(client).config is not None


def test_missing_config_file_gives_empty_text(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    paths.config.unlink()
    with client:
        body = client.get("/api/settings").json()
        assert body["config_text"] == "" and "not found" in body["error"]


def test_password_required_when_set(tmp_path, monkeypatch):
    with app_client(tmp_path, FakeLLM([])) as client:
        monkeypatch.setenv("ADMIN_PASSWORD", "pw")
        r = client.get("/api/settings")
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == 'Basic realm="assist-companion settings"'
        assert client.get("/api/settings", auth=("x", "wrong")).status_code == 401
        assert client.get("/settings").status_code == 401
        assert client.put("/api/settings/secrets/A", json={"value": "v"}).status_code == 401
        assert client.get("/api/settings", auth=("x", "pw")).status_code == 200
        assert client.get("/api/settings", auth=("x", "pw")).json()["auth_enabled"] is True
        assert client.get("/settings", auth=("x", "pw")).status_code == 200


def test_malformed_auth_header_is_401(tmp_path, monkeypatch):
    with app_client(tmp_path, FakeLLM([])) as client:
        monkeypatch.setenv("ADMIN_PASSWORD", "pw")
        for header in ("Basic !!!", "Bearer pw", "Basic"):
            r = client.get("/api/settings", headers={"Authorization": header})
            assert r.status_code == 401


def test_set_secret_is_write_only(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        r = client.put("/api/settings/secrets/NEW_KEY", json={"value": "v-secret"})
        assert r.status_code == 204 and r.content == b""
        body = client.get("/api/settings")
        assert "v-secret" not in body.text
        entry = next(s for s in body.json()["secrets"] if s["name"] == "NEW_KEY")
        assert entry == {"name": "NEW_KEY", "source": "file"}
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


def test_malformed_secret_body_does_not_echo_value(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        r = client.put("/api/settings/secrets/NEW_KEY", json={"value": ["leaked-value"]})
        assert r.status_code == 422 and "leaked-value" not in r.text


def test_cross_origin_writes_are_rejected(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        before = paths.config.read_text()
        new = before.replace("idle_timeout_minutes: 25", "idle_timeout_minutes: 5")
        r = client.put("/api/settings/config", json={"text": new}, headers=EVIL_ORIGIN)
        assert r.status_code == 403
        assert paths.config.read_text() == before
        r = client.put("/api/settings/secrets/A", json={"value": "v"}, headers=EVIL_ORIGIN)
        assert r.status_code == 403
        assert client.delete("/api/settings/secrets/A", headers=EVIL_ORIGIN).status_code == 403
        assert not (paths.data / "secrets.yaml").exists()


def test_same_origin_writes_work(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    with client:
        new = paths.config.read_text().replace(
            "idle_timeout_minutes: 25", "idle_timeout_minutes: 5"
        )
        r = client.put("/api/settings/config", json={"text": new}, headers=SAME_ORIGIN)
        assert r.status_code == 200
        r = client.put("/api/settings/secrets/A", json={"value": "v"}, headers=SAME_ORIGIN)
        assert r.status_code == 204


def test_settings_page_shows_warning_text(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        assert "Set ADMIN_PASSWORD to protect this page." in page


def test_empty_tools_table_label_covers_deferred_tools(tmp_path):
    with app_client(tmp_path, FakeLLM([])) as client:
        page = client.get("/settings").text
        assert '"No MCP tools"' in page and "No tools loaded" not in page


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
        mcp_tools = [t for t in body["tools"] if t["server"] != "built-in"]
        assert [(t["name"], t["state"], t["uses"]) for t in mcp_tools] == [("fix__echo", "all", 0)]
        assert body["secrets"] == [{"name": "FIX_TOKEN", "source": "file"}]


def test_unreadable_secrets_file_keeps_settings_usable(tmp_path):
    client, paths = app_client_with_paths(tmp_path, FakeLLM([]))
    (paths.data / "secrets.yaml").mkdir()
    with client:
        r = client.get("/api/settings")
        assert r.status_code == 200
        body = r.json()
        assert body["secrets"] == [] and body["error"] is not None
        r = client.put("/api/settings/secrets/NEW_KEY", json={"value": "v-secret"})
        assert r.status_code == 400 and "v-secret" not in r.text
        assert client.delete("/api/settings/secrets/NEW_KEY").status_code == 400
