import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import OAuthMcp, free_port, serve_http_mcp, store_login, wait_for
from fixtures.stdio_server import LONG_TOOL_NAME
from mcp import MCPError
from mcp.shared.auth import OAuthClientInformationFull
from mcp.types import INVALID_REQUEST
from pydantic import AnyUrl

from companion.config import McpServerConfig
from companion.mcp_manager import McpManager
from companion.oauth import REDIRECT_URI, FileTokenStorage
from companion.secret_store import SecretStore

FIXTURES = Path(__file__).parent / "fixtures"


def stdio_cfg(**kw: Any) -> McpServerConfig:
    base = {
        "type": "stdio",
        "command": sys.executable,
        "args": [str(FIXTURES / "stdio_server.py")],
    }
    return McpServerConfig(**(base | kw))


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.anyio
async def test_every_listed_tool_is_published_with_server_prefix(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        exposed = {t.exposed_name for t in m.tools()}
        assert {"fx__echo", "fx__add"} <= exposed
        status = m.status()[0]
        assert exposed == {f"fx__{t.name}" for t in status.tools if t.name not in status.skipped}
        assert await m.call("fx__echo", {"text": "hi"}) == "hi"
        assert await m.call("fx__add", {"a": 1, "b": 2}) == "3"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_env_secrets_reach_stdio_server(tmp_path: Path) -> None:
    secrets = SecretStore(tmp_path / "s", environ={"FX_KEY": "k1"})
    m = McpManager({"fx": stdio_cfg(env={"FX": "${FX_KEY}"})}, secrets, tmp_path / "oauth")
    await m.start()
    try:
        assert await m.call("fx__env_value", {"name": "FX"}) == "k1"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_tool_error_returned_as_text(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        out = await m.call("fx__fail", {})
        assert out.startswith("Error: ")
        assert "boom" in out
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_call_caps_large_results(tmp_path: Path) -> None:
    m = McpManager(
        {"fx": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        result_cap=1000,
    )
    await m.start()
    try:
        out = await m.call("fx__big", {})
        assert out.startswith("x" * 1000)
        assert out == "x" * 1000 + "\n[truncated, 49000 more chars]"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_start_survives_broken_server(tmp_path: Path) -> None:
    servers = {
        "bad": McpServerConfig(type="stdio", command="/nonexistent/cmd"),
        "nosecret": stdio_cfg(env={"K": "${MISSING}"}),
        "fx": stdio_cfg(),
    }
    m = McpManager(servers, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        states = {s.name: s for s in m.status()}
        assert states["bad"].state == "error" and states["nosecret"].state == "error"
        assert "MISSING" in (states["nosecret"].error or "")
        assert states["fx"].state == "connected"
        assert await m.call("bad__x", {}) == "Error: server bad is not connected"
        assert "fx__echo" in {t.exposed_name for t in m.tools()}
    finally:
        await m.aclose()
    await m.aclose()


@pytest.mark.anyio
async def test_invalid_exposed_names_are_skipped(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        status = m.status()[0]
        assert status.skipped == [LONG_TOOL_NAME]
        assert LONG_TOOL_NAME not in {t.name for t in status.tools}
        assert "fx__echo" in {t.exposed_name for t in m.tools()}
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_aclose_stops_subprocess(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        pid = int(await m.call("fx__pid", {}))
        assert process_exists(pid)
    finally:
        await m.aclose()
    assert not process_exists(pid)


@pytest.mark.anyio
async def test_dead_server_reports_error(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        assert await m.call("fx__exit_now", {}) == "Error: server fx is not connected"
        status = m.status()[0]
        assert status.state == "error"
        assert status.error
        assert m.tools() == []
        assert await m.call("fx__echo", {"text": "hi"}) == "Error: server fx is not connected"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_http_with_bearer_secret(tmp_path: Path, http_mcp_url: str) -> None:
    cfg = McpServerConfig(
        type="http",
        url=http_mcp_url,
        headers={"Authorization": "Bearer ${T}"},
    )
    ok = McpManager(
        {"h": cfg}, SecretStore(tmp_path / "s", environ={"T": "fixture-token"}), tmp_path / "oauth"
    )
    await ok.start()
    try:
        assert await ok.call("h__echo", {"text": "yo"}) == "yo"
    finally:
        await ok.aclose()
    bad = McpManager(
        {"h": cfg}, SecretStore(tmp_path / "s", environ={"T": "wrong"}), tmp_path / "oauth"
    )
    await bad.start()
    try:
        assert bad.status()[0].state == "error"
    finally:
        await bad.aclose()


@pytest.mark.anyio
async def test_call_timeout(tmp_path: Path) -> None:
    m = McpManager(
        {"fx": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        call_timeout=0.5,
    )
    await m.start()
    try:
        assert await m.call("fx__slow", {"seconds": 5}) == "Error: tool timed out after 0.5s"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_connect_timeout(tmp_path: Path) -> None:
    cfg = McpServerConfig(
        type="stdio",
        command=sys.executable,
        args=["-c", "import time; time.sleep(30)"],
    )
    m = McpManager(
        {"mute": cfg},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        connect_timeout=0.5,
    )
    await m.start()
    try:
        status = m.status()[0]
        assert status.state == "error"
        assert status.error == "connect timed out after 0.5s"
    finally:
        await m.aclose()


FAIL_FIRST = (
    "import pathlib, runpy, sys\n"
    "marker = pathlib.Path(sys.argv[1])\n"
    "if not marker.exists():\n"
    "    marker.touch()\n"
    "    sys.exit(1)\n"
    "runpy.run_path(sys.argv[2], run_name='__main__')\n"
)


async def wait_connected(m: McpManager) -> None:
    await wait_for(lambda: m.status()[0].state == "connected", timeout=10)


@pytest.mark.anyio
async def test_lost_server_reconnects(tmp_path: Path) -> None:
    m = McpManager(
        {"fx": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=0.05,
    )
    await m.start()
    try:
        first = int(await m.call("fx__pid", {}))
        assert await m.call("fx__exit_now", {}) == "Error: server fx is not connected"
        status = m.status()[0]
        assert status.state == "error" and status.error
        await wait_connected(m)
        assert await m.call("fx__echo", {"text": "back"}) == "back"
        second = int(await m.call("fx__pid", {}))
        assert second != first
        assert {"fx__echo", "fx__exit_now", "fx__pid"} <= {t.exposed_name for t in m.tools()}
    finally:
        await m.aclose()
    assert not process_exists(first) and not process_exists(second)


@pytest.mark.anyio
async def test_dead_transport_reconnects(tmp_path: Path) -> None:
    error = httpx2.ConnectError("refused")
    m = McpManager(
        {"fx": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=0.05,
    )
    await m.start()
    try:
        client = m._servers["fx"].client

        async def broken(*args: Any, **kwargs: Any) -> Any:
            raise error

        client.call_tool = broken  # type: ignore[method-assign, union-attr]
        assert await m.call("fx__echo", {"text": "x"}) == "Error: server fx is not connected"
        await wait_connected(m)
        assert await m.call("fx__echo", {"text": "again"}) == "again"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_ordinary_mcp_error_keeps_connection(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        client = m._servers["fx"].client

        async def broken(*args: Any, **kwargs: Any) -> Any:
            raise MCPError(code=INVALID_REQUEST, message="bad arguments")

        client.call_tool = broken  # type: ignore[method-assign, union-attr]
        assert await m.call("fx__echo", {"text": "x"}) == "Error: bad arguments"
        assert m.status()[0].state == "connected"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_failed_first_connect_is_retried(tmp_path: Path) -> None:
    cfg = stdio_cfg(
        args=["-c", FAIL_FIRST, str(tmp_path / "marker"), str(FIXTURES / "stdio_server.py")],
    )
    m = McpManager(
        {"fx": cfg},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=0.05,
    )
    await m.start()
    try:
        assert m.status()[0].state == "error"
        await wait_connected(m)
        assert await m.call("fx__echo", {"text": "late"}) == "late"
    finally:
        await m.aclose()


def manager_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "companion.mcp_manager" and r.levelno == logging.WARNING
    ]


@pytest.mark.anyio
async def test_repeated_connect_failure_warns_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = McpServerConfig(type="stdio", command="/nonexistent/cmd")
    m = McpManager(
        {"bad": cfg},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=0.01,
        reconnect_max_delay=0.01,
    )
    attempts: list[datetime | None] = []
    with caplog.at_level(logging.INFO, logger="companion.mcp_manager"):
        await m.start()
        try:
            await wait_for(
                lambda: attempts.append(m.status()[0].last_attempt) or len(set(attempts)) >= 4
            )
        finally:
            await m.aclose()
    assert len(manager_warnings(caplog)) == 1


@pytest.mark.anyio
async def test_recovery_after_failure_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = stdio_cfg(
        args=["-c", FAIL_FIRST, str(tmp_path / "marker"), str(FIXTURES / "stdio_server.py")],
    )
    m = McpManager(
        {"fx": cfg},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=0.05,
    )
    with caplog.at_level(logging.INFO, logger="companion.mcp_manager"):
        await m.start()
        try:
            await wait_connected(m)
        finally:
            await m.aclose()
    [failed, recovered] = manager_warnings(caplog)
    assert "fx failed" in failed and "fx recovered" in recovered


@pytest.mark.anyio
async def test_aclose_during_backoff_is_prompt(tmp_path: Path) -> None:
    servers = {"bad": McpServerConfig(type="stdio", command="/nonexistent/cmd")}
    m = McpManager(
        servers, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth", reconnect_delay=30
    )
    await m.start()
    assert m.status()[0].state == "error"
    started = time.monotonic()
    await m.aclose()
    assert time.monotonic() - started < 1


@pytest.mark.anyio
async def test_aclose_during_reconnect_attempt_is_prompt(tmp_path: Path) -> None:
    cfg = McpServerConfig(
        type="stdio",
        command=sys.executable,
        args=["-c", "import time; time.sleep(30)"],
    )
    m = McpManager(
        {"mute": cfg},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        connect_timeout=0.2,
        reconnect_delay=0.05,
    )
    await m.start()
    # The retry after the first timeout is connecting now, with a 20x longer wait left
    m._connect_timeout = 20
    await asyncio.sleep(0.1)
    started = time.monotonic()
    await m.aclose()
    # The SDK gives a process that ignores closed stdin 2 s before killing it
    assert time.monotonic() - started < 5


@pytest.mark.anyio
async def test_http_server_restart_reconnects(tmp_path: Path) -> None:
    port = free_port()
    secrets = SecretStore(tmp_path / "s", environ={"T": "fixture-token"})
    with serve_http_mcp(port) as url:
        cfg = McpServerConfig(
            type="http",
            url=url,
            headers={"Authorization": "Bearer ${T}"},
        )
        m = McpManager({"h": cfg}, secrets, tmp_path / "oauth", reconnect_delay=0.05)
        await m.start()
    try:
        assert await m.call("h__echo", {"text": "x"}) == "Error: server h is not connected"
        await wait_for(lambda: m.status()[0].state == "error", timeout=10)
        with serve_http_mcp(port):
            await wait_connected(m)
            assert await m.call("h__echo", {"text": "back"}) == "back"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_http_server_restart_between_calls_reconnects(tmp_path: Path) -> None:
    port = free_port()
    secrets = SecretStore(tmp_path / "s", environ={"T": "fixture-token"})
    cfg = McpServerConfig(
        type="http",
        url=f"http://127.0.0.1:{port}/mcp",
        headers={"Authorization": "Bearer ${T}"},
    )
    m = McpManager({"h": cfg}, secrets, tmp_path / "oauth", reconnect_delay=0.05)
    with serve_http_mcp(port, legacy=True):
        await m.start()
    try:
        # The restarted server answers the old session id with a JSON 404 body
        with serve_http_mcp(port, legacy=True):
            assert await m.call("h__echo", {"text": "x"}) == "Error: server h is not connected"
            await wait_connected(m)
            assert await m.call("h__echo", {"text": "back"}) == "back"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_disabled_tools_are_hidden_but_listed(tmp_path: Path) -> None:
    m = McpManager(
        {"x": stdio_cfg(disabled=["add"])},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
    )
    await m.start()
    try:
        exposed = {t.exposed_name for t in m.tools()}
        assert "x__add" not in exposed and "x__echo" in exposed
        listed = {t.name: t for t in m.status()[0].tools}
        assert listed["add"].disabled is True
        assert listed["add"].exposed_name == "x__add"
        assert listed["echo"].disabled is False
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_disabled_tool_call_is_never_dispatched(tmp_path: Path) -> None:
    m = McpManager(
        {"x": stdio_cfg(disabled=["add"])},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
    )
    await m.start()
    try:
        unknown = await m.call("x__nope", {})
        assert unknown == "Error: unknown tool x__nope"
        assert await m.call("x__add", {"a": 1, "b": 2}) == "Error: unknown tool x__add"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_unknown_always_and_disabled_names_warn(tmp_path: Path) -> None:
    m = McpManager(
        {"x": stdio_cfg(always=["nope"]), "y": stdio_cfg(disabled=["gone"])},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
    )
    await m.start()
    try:
        by_name = {s.name: s for s in m.status()}
        assert by_name["x"].warnings == ["always lists unknown tool nope"]
        assert by_name["y"].warnings == ["disabled lists unknown tool gone"]
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_status_records_attempt_and_since(tmp_path: Path) -> None:
    m = McpManager({"x": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        status = m.status()[0]
        assert status.state == "connected"
        assert status.type == "stdio" and status.auth == "none"
        assert status.last_attempt is not None
        assert status.connected_since is not None
        assert status.connect_ms is not None and status.connect_ms >= 0
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_auth_header_is_reported(tmp_path: Path) -> None:
    cfg = McpServerConfig(
        type="http", url="http://127.0.0.1:1/mcp", headers={"authorization": "Bearer x"}
    )
    m = McpManager(
        {"x": cfg}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth", reconnect_delay=60
    )
    await m.start()
    try:
        assert m.status()[0].auth == "header"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_wake_reconnects_now(tmp_path: Path) -> None:
    m = McpManager(
        {"x": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=300,
    )
    await m.start()
    try:
        assert await m.call("x__exit_now", {}) == "Error: server x is not connected"
        assert m.status()[0].state == "error"
        m.wake("x")
        await wait_connected(m)
        assert await m.call("x__echo", {"text": "back"}) == "back"
    finally:
        await m.aclose()


def oauth_cfg(url: str, **kw: Any) -> McpServerConfig:
    return McpServerConfig(type="http", url=url, **kw)


@pytest.mark.anyio
async def test_oauth_server_without_tokens_needs_login(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    m = McpManager(
        {"o": oauth_cfg(oauth_mcp.url)},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        connect_timeout=10,
        reconnect_delay=0.1,
    )
    started = time.monotonic()
    await m.start()
    try:
        assert time.monotonic() - started < 3
        status = m.status()[0]
        assert status.state == "needs_login"
        assert status.auth == "oauth"
        assert status.error == "Sign-in required. Use Connect on the settings page."
        first_attempt = status.last_attempt
        await asyncio.sleep(0.3)
        assert m.status()[0].last_attempt == first_attempt
        assert m.tools() == []
        m.wake("o")
        await wait_for(lambda: m.status()[0].last_attempt != first_attempt)
        await wait_for(lambda: m.status()[0].state == "needs_login")
        assert oauth_mcp.provider.hits.count("/register") <= 1
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_malformed_token_file_is_a_server_error(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    path = tmp_path / "oauth" / "o.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "server_url": oauth_mcp.url,
                "tokens": {"access_token": "leaky-token-value", "expires_in": "x"},
            }
        )
    )
    m = McpManager(
        {"o": oauth_cfg(oauth_mcp.url), "fx": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=60,
    )
    await m.start()
    try:
        by_name = {s.name: s for s in m.status()}
        assert by_name["o"].state == "error"
        assert by_name["o"].auth == "oauth"
        assert by_name["o"].error == (
            "The stored OAuth login for this server is unreadable. Disconnect to remove it."
        )
        assert by_name["fx"].state == "connected"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_oauth_server_with_stored_token_connects(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    await FileTokenStorage(tmp_path / "oauth" / "o.json", oauth_mcp.url).set_tokens(
        oauth_mcp.provider.issue()
    )
    m = McpManager(
        {"o": oauth_cfg(oauth_mcp.url)},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
    )
    assert m.status()[0].auth == "oauth"
    await m.start()
    try:
        status = m.status()[0]
        assert status.state == "connected"
        assert status.auth == "oauth"
        assert "echo" in {t.name for t in status.tools}
        assert await m.call("o__echo", {"text": "hi"}) == "hi"
        assert oauth_mcp.provider.hits == []
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_oauth_expired_stored_token_is_refreshed(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    provider = oauth_mcp.provider
    registered = OAuthClientInformationFull(
        client_id="seeded", redirect_uris=[AnyUrl(REDIRECT_URI)], token_endpoint_auth_method="none"
    )
    provider.clients["seeded"] = registered
    storage = FileTokenStorage(tmp_path / "oauth" / "o.json", oauth_mcp.url)
    await storage.set_client_info(registered)
    stale = provider.issue(expires_in=60)
    await storage.set_tokens(stale)
    del provider.access_tokens[stale.access_token]
    data = json.loads(storage.path.read_text())
    data["obtained_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    storage.path.write_text(json.dumps(data))
    m = McpManager(
        {"o": oauth_cfg(oauth_mcp.url)},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
    )
    await m.start()
    try:
        assert m.status()[0].state == "connected"
        assert provider.hits == ["/token"]
        fresh = await storage.get_tokens()
        assert fresh is not None and fresh.access_token != stale.access_token
    finally:
        await m.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("expired", [False, True])
async def test_oauth_login_is_not_sent_to_a_repointed_url(
    tmp_path: Path, oauth_mcp: OAuthMcp, other_oauth_mcp: OAuthMcp, expired: bool
) -> None:
    path = tmp_path / "oauth" / "o.json"
    tokens = store_login(path, oauth_mcp, expired=expired)
    m = McpManager(
        {"o": oauth_cfg(other_oauth_mcp.url)},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=60,
    )
    assert m.status()[0].auth == "none"
    await m.start()
    try:
        assert m.status()[0].state == "needs_login"
        other = other_oauth_mcp.provider
        assert other.presented == []
        assert "/token" not in other.requests and "/register" in other.hits
        assert oauth_mcp.provider.hits == [] and oauth_mcp.provider.presented == []
        assert tokens.access_token not in path.read_text()
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_oauth_configured_client_id_skips_registration(
    tmp_path: Path, oauth_mcp: OAuthMcp
) -> None:
    cfg = oauth_cfg(oauth_mcp.url, oauth={"clientId": "preset"})
    m = McpManager(
        {"o": cfg}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth", reconnect_delay=60
    )
    await m.start()
    try:
        assert m.status()[0].state == "needs_login"
        assert "/register" not in oauth_mcp.provider.hits
        info = await FileTokenStorage(
            tmp_path / "oauth" / "o.json", oauth_mcp.url
        ).get_client_info()
        assert info is not None and info.client_id == "preset"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_header_server_401_is_error_not_login(tmp_path: Path) -> None:
    seen: list[str] = []
    with serve_http_mcp(free_port(), seen) as url:
        cfg = McpServerConfig(type="http", url=url, headers={"Authorization": "Bearer wrong"})
        m = McpManager(
            {"h": cfg},
            SecretStore(tmp_path / "s", environ={}),
            tmp_path / "oauth",
            reconnect_delay=60,
        )
        await m.start()
        try:
            status = m.status()[0]
            assert status.state == "error"
            assert status.auth == "header"
            assert status.error is not None
            assert status.error.startswith("Server rejected") and "check the token" in status.error
            assert seen and "/register" not in seen
        finally:
            await m.aclose()


@pytest.mark.anyio
async def test_wake_during_connect_does_not_skip_later_backoff(tmp_path: Path) -> None:
    m = McpManager(
        {"x": stdio_cfg()},
        SecretStore(tmp_path / "s", environ={}),
        tmp_path / "oauth",
        reconnect_delay=300,
    )
    starting = asyncio.create_task(m.start())
    try:
        await wait_for(lambda: m._servers["x"].connecting, timeout=10)
        m.wake("x")
        await starting
        assert m.status()[0].state == "connected"
        assert await m.call("x__exit_now", {}) == "Error: server x is not connected"
        await asyncio.sleep(0.5)
        assert m.status()[0].state == "error"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_connected_since_is_cleared_while_reconnecting(tmp_path: Path) -> None:
    m = McpManager({"x": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        assert m.status()[0].connected_since is not None
        blocked = asyncio.Event()

        @asynccontextmanager
        async def hang(*args: Any) -> AsyncIterator[Any]:
            await blocked.wait()
            yield None

        m._connect = hang  # type: ignore[method-assign]
        m.wake("x")
        await wait_for(lambda: m.status()[0].state == "connecting")
        assert m.status()[0].connected_since is None
    finally:
        await m.aclose()
