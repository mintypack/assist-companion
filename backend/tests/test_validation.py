import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from conftest import EXAMPLES, OAuthMcp, store_login, wait_for
from mcp.shared.auth import OAuthToken
from test_mcp_manager import process_exists

from companion.config import McpServerConfig
from companion.debug import redact
from companion.oauth import FileTokenStorage
from companion.secret_store import SecretStore
from companion.validation import probe_server, validate

FIXTURES = Path(__file__).parent / "fixtures"
LLM = {"base_url": "http://llm.invalid/v1", "model": "m", "api_key": ""}


def stdio(**kw: Any) -> dict[str, Any]:
    base = {
        "type": "stdio",
        "command": sys.executable,
        "args": [str(FIXTURES / "stdio_server.py")],
    }
    return base | kw


def secrets(tmp_path: Path, **env: str) -> SecretStore:
    return SecretStore(tmp_path / "s", environ=env)


async def run(tmp_path: Path, data: object, store: SecretStore, probe: bool = True) -> Any:
    return await validate(data, store, EXAMPLES / "characters", tmp_path / "oauth", probe)


@pytest.mark.anyio
async def test_validate_reports_field_errors_without_probing(tmp_path: Path) -> None:
    data = {"llm": LLM, "mcpServers": {"fx": stdio(), "bad": {"type": "stdio"}}}
    result = await run(tmp_path, data, secrets(tmp_path))
    assert result["servers"] == []
    assert any(e["path"].startswith("mcpServers.bad") for e in result["errors"])


@pytest.mark.anyio
async def test_validate_reports_unknown_character_and_missing_secret(tmp_path: Path) -> None:
    data = {"llm": LLM | {"api_key": "${KEY}"}, "character": "nobody"}
    result = await run(tmp_path, data, secrets(tmp_path))
    paths = {e["path"]: e["message"] for e in result["errors"]}
    assert "character" in paths
    assert paths["llm.api_key"] == "secret KEY is not set"


@pytest.mark.anyio
async def test_validate_reports_missing_secrets_at_exact_paths(tmp_path: Path) -> None:
    data = {
        "llm": LLM,
        "mcpServers": {
            "a": stdio(env={"TOKEN": "${T1}"}),
            "ha": {
                "type": "http",
                "url": "http://x.invalid/mcp",
                "headers": {"Authorization": "${T2}"},
            },
            "g": {
                "type": "http",
                "url": "http://x.invalid/mcp",
                "oauth": {"clientId": "id", "clientSecret": "${T3}"},
            },
        },
    }
    result = await run(tmp_path, data, secrets(tmp_path))
    paths = {e["path"] for e in result["errors"]}
    assert paths == {
        "mcpServers.a.env.TOKEN",
        "mcpServers.ha.headers.Authorization",
        "mcpServers.g.oauth.clientSecret",
    }
    assert result["servers"] == []


@pytest.mark.anyio
async def test_validate_probes_servers(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    data = {
        "llm": LLM,
        "mcpServers": {
            "fx": stdio(disabled=["add"]),
            "broken": stdio(command="/nonexistent/command", args=[]),
            "o": {"type": "http", "url": oauth_mcp.url},
        },
    }
    result = await run(tmp_path, data, secrets(tmp_path))
    assert result["errors"] == []
    by_id = {s["id"]: s for s in result["servers"]}
    assert by_id["fx"]["state"] == "ok"
    assert by_id["fx"]["connect_ms"] is not None
    tools = {t["name"]: t for t in by_id["fx"]["tools"]}
    assert tools["echo"]["exposed_name"] == "fx__echo"
    assert tools["add"]["disabled"] is True
    assert by_id["broken"]["state"] == "error"
    assert by_id["broken"]["error"]
    assert by_id["o"]["state"] == "needs_login"


@pytest.mark.anyio
async def test_validate_without_probe_skips_servers(tmp_path: Path) -> None:
    result = await run(
        tmp_path, {"llm": LLM, "mcpServers": {"fx": stdio()}}, secrets(tmp_path), False
    )
    assert result == {"errors": [], "servers": []}


@pytest.mark.anyio
async def test_probe_does_not_start_login(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    config = McpServerConfig(type="http", url=oauth_mcp.url)
    result = await probe_server("o", config, secrets(tmp_path), tmp_path / "oauth")
    assert result.state == "needs_login"
    assert "/authorize" not in oauth_mcp.provider.hits
    assert not FileTokenStorage(tmp_path / "oauth" / "o.json", oauth_mcp.url).has_tokens()


@pytest.mark.anyio
@pytest.mark.parametrize("expired", [False, True])
async def test_probe_of_staged_url_sends_no_stored_login(
    tmp_path: Path, oauth_mcp: OAuthMcp, other_oauth_mcp: OAuthMcp, expired: bool
) -> None:
    path = tmp_path / "oauth" / "o.json"
    store_login(path, oauth_mcp, expired=expired)
    before = path.read_text()
    config = McpServerConfig(type="http", url=other_oauth_mcp.url)
    result = await probe_server("o", config, secrets(tmp_path), tmp_path / "oauth")
    assert result.state == "needs_login"
    assert other_oauth_mcp.provider.presented == []
    assert "/token" not in other_oauth_mcp.provider.requests
    assert oauth_mcp.provider.hits == []
    # The running server's login is left as it was
    assert path.read_text() == before


@pytest.mark.anyio
async def test_probe_timeout_stops_the_child_process(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    config = McpServerConfig(type="stdio", command=sys.executable, args=["-c", code])
    result = await probe_server("slow", config, secrets(tmp_path), tmp_path / "oauth", timeout=1.5)
    assert result.state == "error"
    assert result.error == "connect timed out after 1.5s"
    pid = int(pid_file.read_text())
    await wait_for(lambda: not process_exists(pid), timeout=5)


def test_redact_replaces_secrets_and_tokens_but_not_short_values() -> None:
    text = "failed with hunter2-long and tok-access-1 and abcd"
    out = redact(text, {"S": "hunter2-long", "SHORT": "abcd"}, ["tok-access-1"])
    assert out == "failed with [secret S] and [oauth token] and abcd"


@pytest.mark.anyio
async def test_probe_error_hides_secret_and_token_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def leaking(*_args: Any) -> AsyncIterator[Any]:
        raise RuntimeError("bad hunter2-long with tok-access-1")
        yield

    monkeypatch.setattr("companion.validation.connect_once", leaking)
    oauth_dir = tmp_path / "oauth"
    storage = FileTokenStorage(oauth_dir / "x.json", None)
    await storage.set_tokens(OAuthToken(access_token="tok-access-1", refresh_token="tok-refresh-2"))
    config = McpServerConfig(type="stdio", command="x", args=[], env={"K": "${S}"})
    result = await probe_server("x", config, secrets(tmp_path, S="hunter2-long"), oauth_dir)
    assert result.error == "RuntimeError: bad [secret S] with [oauth token]"


@pytest.mark.anyio
async def test_validate_reports_missing_tts_secret(tmp_path: Path) -> None:
    data = {
        "llm": LLM,
        "tts": {"base_url": "http://t/v1", "model": "k", "voice": "v", "api_key": "${B}"},
    }
    result = await run(tmp_path, data, secrets(tmp_path))
    assert {e["path"]: e["message"] for e in result["errors"]}[
        "tts.api_key"
    ] == "secret B is not set"


@pytest.mark.anyio
async def test_validate_rejects_active_character_without_phrases(tmp_path: Path) -> None:
    pack = tmp_path / "chars" / "quiet"
    pack.mkdir(parents=True)
    (pack / "character.yaml").write_text("name: Quiet\n")
    (pack / "persona.md").write_text("You are quiet.")
    data = {"llm": LLM, "character": "quiet"}
    result = await validate(data, secrets(tmp_path), tmp_path / "chars", tmp_path / "oauth", False)
    assert [e["path"] for e in result["errors"]] == ["character"]
    assert "no wake phrases" in result["errors"][0]["message"]

    data["characters"] = {"quiet": {"wake_phrases": ["hey quiet"]}}
    result = await validate(data, secrets(tmp_path), tmp_path / "chars", tmp_path / "oauth", False)
    assert result["errors"] == []
