import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fixtures.stdio_server import LONG_TOOL_NAME

from companion.config import McpServerConfig
from companion.mcp_manager import McpManager
from companion.secret_store import SecretStore

FIXTURES = Path(__file__).parent / "fixtures"


def stdio_cfg(**kw: Any) -> McpServerConfig:
    base = {
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(FIXTURES / "stdio_server.py")],
        "allow": ["echo", "add", "big", "fail", "env_value"],
    }
    return McpServerConfig(**(base | kw))


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.anyio
async def test_allowlist_filters_and_names(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg(allow=["echo"])}, SecretStore(tmp_path / "s", environ={}))
    await m.start()
    try:
        assert [t.exposed_name for t in m.tools()] == ["fx__echo"]
        assert "add" in m.status()[0].discovered
        assert await m.call("fx__echo", {"text": "hi"}) == "hi"
        assert await m.call("fx__add", {"a": 1, "b": 2}) == "Error: unknown tool fx__add"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_env_secrets_reach_stdio_server(tmp_path: Path) -> None:
    secrets = SecretStore(tmp_path / "s", environ={"FX_KEY": "k1"})
    m = McpManager({"fx": stdio_cfg(env={"FX": "${FX_KEY}"})}, secrets)
    await m.start()
    try:
        assert await m.call("fx__env_value", {"name": "FX"}) == "k1"
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_tool_error_returned_as_text(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}))
    await m.start()
    try:
        out = await m.call("fx__fail", {})
        assert out.startswith("Error: ")
        assert "boom" in out
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_call_caps_large_results(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg()}, SecretStore(tmp_path / "s", environ={}), result_cap=1000)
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
        "bad": McpServerConfig(transport="stdio", command="/nonexistent/cmd", allow=["x"]),
        "nosecret": stdio_cfg(env={"K": "${MISSING}"}),
        "fx": stdio_cfg(allow=["echo"]),
    }
    m = McpManager(servers, SecretStore(tmp_path / "s", environ={}))
    await m.start()
    try:
        states = {s.name: s for s in m.status()}
        assert states["bad"].state == "error" and states["nosecret"].state == "error"
        assert "MISSING" in (states["nosecret"].error or "")
        assert states["fx"].state == "connected"
        assert await m.call("bad__x", {}) == "Error: server bad is not connected"
        assert [t.exposed_name for t in m.tools()] == ["fx__echo"]
    finally:
        await m.aclose()
    await m.aclose()


@pytest.mark.anyio
async def test_invalid_exposed_names_are_skipped(tmp_path: Path) -> None:
    m = McpManager(
        {"fx": stdio_cfg(allow=["echo", LONG_TOOL_NAME])}, SecretStore(tmp_path / "s", environ={})
    )
    await m.start()
    try:
        status = m.status()[0]
        assert status.skipped == [LONG_TOOL_NAME]
        assert LONG_TOOL_NAME in status.discovered
        assert [t.exposed_name for t in m.tools()] == ["fx__echo"]
    finally:
        await m.aclose()


@pytest.mark.anyio
async def test_aclose_stops_subprocess(tmp_path: Path) -> None:
    m = McpManager({"fx": stdio_cfg(allow=["pid"])}, SecretStore(tmp_path / "s", environ={}))
    await m.start()
    try:
        pid = int(await m.call("fx__pid", {}))
        assert process_exists(pid)
    finally:
        await m.aclose()
    assert not process_exists(pid)


@pytest.mark.anyio
async def test_dead_server_reports_error(tmp_path: Path) -> None:
    m = McpManager(
        {"fx": stdio_cfg(allow=["echo", "exit_now"])}, SecretStore(tmp_path / "s", environ={})
    )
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
        transport="http",
        url=http_mcp_url,
        headers={"Authorization": "Bearer ${T}"},
        allow=["echo"],
    )
    ok = McpManager({"h": cfg}, SecretStore(tmp_path / "s", environ={"T": "fixture-token"}))
    await ok.start()
    try:
        assert await ok.call("h__echo", {"text": "yo"}) == "yo"
    finally:
        await ok.aclose()
    bad = McpManager({"h": cfg}, SecretStore(tmp_path / "s", environ={"T": "wrong"}))
    await bad.start()
    try:
        assert bad.status()[0].state == "error"
    finally:
        await bad.aclose()


@pytest.mark.anyio
async def test_call_timeout(tmp_path: Path) -> None:
    m = McpManager(
        {"fx": stdio_cfg(allow=["slow", "echo"])},
        SecretStore(tmp_path / "s", environ={}),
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
        transport="stdio",
        command=sys.executable,
        args=["-c", "import time; time.sleep(30)"],
        allow=["x"],
    )
    m = McpManager({"mute": cfg}, SecretStore(tmp_path / "s", environ={}), connect_timeout=0.5)
    await m.start()
    try:
        status = m.status()[0]
        assert status.state == "error"
        assert status.error == "connect timed out after 0.5s"
    finally:
        await m.aclose()
