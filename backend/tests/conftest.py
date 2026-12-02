import asyncio
import contextlib
import json
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient
from fixtures import http_server, models_server, oauth_server, speech_server
from fixtures.ha_ws_server import FakeHaServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from starlette.testclient import WebSocketTestSession
from starlette.types import ASGIApp, Message

from companion.gateway import create_app
from companion.llm import LLMClient
from companion.oauth import REDIRECT_URI
from companion.paths import Paths
from companion.runtime import RuntimeHolder
from companion.speech import Synthesizer


@pytest.fixture(autouse=True)
def clear_access_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("WS_TOKEN", raising=False)


@pytest.fixture(autouse=True)
def skip_reminder_frames(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the reminders, media and quiet frames a socket gets, unless the test is marked."""
    hidden: set[str] = set()
    if request.node.get_closest_marker("reminder_frames") is None:
        hidden.add("reminders")
    if request.node.get_closest_marker("media_frames") is None:
        hidden.add("media")
    if request.node.get_closest_marker("quiet_frames") is None:
        hidden.add("quiet")
    if not hidden:
        return
    receive = WebSocketTestSession.receive

    def receive_other_frames(self: WebSocketTestSession) -> Message:
        while True:
            frame = receive(self)
            text = frame.get("text")
            if text is None or json.loads(text).get("type") not in hidden:
                return frame

    monkeypatch.setattr(WebSocketTestSession, "receive", receive_other_frames)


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
        stage=tmp_path / "stage",
    )
    paths.config.write_text(config_text)
    paths.data.mkdir(exist_ok=True)
    if secrets is not None:
        (paths.data / "secrets.yaml").write_text(yaml.safe_dump(secrets))
    # Copy only the committed default pack so local, git-excluded packs do not change results
    shutil.copytree(
        EXAMPLES / "characters" / "default", paths.characters / "default", dirs_exist_ok=True
    )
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
    synthesizer: Synthesizer | None = None,
) -> tuple[TestClient, Paths]:
    paths = write_paths(tmp_path, config_text, secrets)
    holder = RuntimeHolder(
        paths,
        llm_factory=lambda config, store: llm,
        synth_factory=lambda config, store, character: synthesizer,
    )
    return TestClient(create_app(holder), base_url="http://127.0.0.1"), paths


def app_client(
    tmp_path: Path,
    llm: LLMClient,
    config_text: str = VALID,
    secrets: dict[str, str] | None = None,
    synthesizer: Synthesizer | None = None,
) -> TestClient:
    client, _ = app_client_with_paths(tmp_path, llm, config_text, secrets, synthesizer)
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
def serve_app(app: ASGIApp, port: int) -> Iterator[None]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("fixture HTTP server did not start")
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@contextlib.contextmanager
def serve_http_mcp(
    port: int, seen: list[str] | None = None, legacy: bool = False, prefix: str = ""
) -> Iterator[str]:
    with serve_app(http_server.create_app(seen, legacy, prefix), port):
        yield f"http://127.0.0.1:{port}{prefix}/mcp"


@contextlib.contextmanager
def serve_models(
    seen_auth: list[str | None], status: int = 200, body: str | None = None
) -> Iterator[str]:
    port = free_port()
    with serve_app(models_server.create_app(seen_auth, status, body), port):
        yield f"http://127.0.0.1:{port}/v1"


@contextlib.contextmanager
def serve_speech(state: speech_server.SpeechState) -> Iterator[str]:
    port = free_port()
    with serve_app(speech_server.create_app(state), port):
        yield f"http://127.0.0.1:{port}/v1"


@pytest.fixture
def http_mcp_url() -> Iterator[str]:
    with serve_http_mcp(free_port()) as url:
        yield url


@dataclass
class HomeAssistantMcp:
    base_url: str
    seen: list[str]


@pytest.fixture
def ha_mcp() -> Iterator[HomeAssistantMcp]:
    port = free_port()
    seen: list[str] = []
    with serve_http_mcp(port, seen, prefix="/api"):
        yield HomeAssistantMcp(f"http://127.0.0.1:{port}", seen)


@pytest.fixture
def ha_ws() -> Iterator[FakeHaServer]:
    server = FakeHaServer(free_port())
    server.start()
    try:
        yield server
    finally:
        server.stop()


@dataclass
class OAuthMcp:
    url: str
    provider: oauth_server.InMemoryProvider


@contextlib.contextmanager
def serve_oauth_mcp() -> Iterator[OAuthMcp]:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    provider = oauth_server.InMemoryProvider()
    with serve_app(oauth_server.create_app(base, provider), port):
        yield OAuthMcp(f"{base}/mcp", provider)


@pytest.fixture
def oauth_mcp() -> Iterator[OAuthMcp]:
    with serve_oauth_mcp() as server:
        yield server


@pytest.fixture
def other_oauth_mcp() -> Iterator[OAuthMcp]:
    """A second OAuth server, for a config repointed to another URL."""
    with serve_oauth_mcp() as server:
        yield server


def store_login(path: Path, server: OAuthMcp, expired: bool = False) -> OAuthToken:
    """Write a token file as a finished login to server would, with a confidential client."""
    client = OAuthClientInformationFull(
        client_id="stored",
        client_secret="stored-client-secret",
        redirect_uris=[AnyUrl(REDIRECT_URI)],
        token_endpoint_auth_method="client_secret_post",
    )
    server.provider.clients["stored"] = client
    tokens = server.provider.issue("stored", expires_in=60 if expired else 3600)
    obtained = datetime.now(UTC) - (timedelta(hours=1) if expired else timedelta())
    data = {
        "server_url": server.url,
        "tokens": tokens.model_dump(mode="json", exclude_none=True),
        "obtained_at": obtained.isoformat(),
        "client_info": client.model_dump(mode="json", exclude_none=True),
        "redirect_uri": REDIRECT_URI,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return tokens
