import asyncio
import contextlib
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient
from fixtures import http_server

from companion.gateway import create_app
from companion.llm import LLMClient
from companion.paths import Paths
from companion.runtime import RuntimeHolder


@pytest.fixture(autouse=True)
def clear_access_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("WS_TOKEN", raising=False)


EXAMPLES = Path(__file__).parents[2] / "examples"

VALID = """\
llm:
  base_url: http://llm.invalid/v1
  model: test-model
  api_key: ""
session:
  idle_timeout_minutes: 25
"""


def write_paths(
    tmp_path: Path, config_text: str = VALID, secrets: dict[str, str] | None = None
) -> Paths:
    paths = Paths(
        config=tmp_path / "config.yaml",
        data=tmp_path / "data",
        characters=tmp_path / "characters",
    )
    paths.config.write_text(config_text)
    paths.data.mkdir(exist_ok=True)
    if secrets is not None:
        (paths.data / "secrets.yaml").write_text(yaml.safe_dump(secrets))
    shutil.copytree(EXAMPLES / "characters", paths.characters, dirs_exist_ok=True)
    return paths


async def wait_for(pred: Callable[[], bool], timeout: float = 2) -> None:  # noqa: ASYNC109
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def app_client_with_paths(
    tmp_path: Path,
    llm: LLMClient,
    config_text: str = VALID,
    secrets: dict[str, str] | None = None,
) -> tuple[TestClient, Paths]:
    paths = write_paths(tmp_path, config_text, secrets)
    holder = RuntimeHolder(paths, llm_factory=lambda config, store: llm)
    return TestClient(create_app(holder), base_url="http://127.0.0.1"), paths


def app_client(
    tmp_path: Path,
    llm: LLMClient,
    config_text: str = VALID,
    secrets: dict[str, str] | None = None,
) -> TestClient:
    client, _ = app_client_with_paths(tmp_path, llm, config_text, secrets)
    return client


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir()
    return path


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def serve_http_mcp(port: int) -> Iterator[str]:
    server = uvicorn.Server(
        uvicorn.Config(http_server.create_app(), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("fixture HTTP server did not start")
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def http_mcp_url() -> Iterator[str]:
    with serve_http_mcp(free_port()) as url:
        yield url
