import json
import logging
import stat
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from companion.config import McpServerConfig, OAuthClientConfig
from companion.oauth import (
    REDIRECT_URI,
    FileTokenStorage,
    LoginRequired,
    background_auth,
    client_metadata,
    seed_client_info,
)
from companion.secret_store import SecretStore


def client(client_id: str = "c1") -> OAuthClientInformationFull:
    return OAuthClientInformationFull(client_id=client_id, redirect_uris=[AnyUrl(REDIRECT_URI)])


@pytest.mark.anyio
async def test_storage_round_trip_and_mode(tmp_path: Path) -> None:
    storage = FileTokenStorage(tmp_path / "oauth" / "x.json")
    assert await storage.get_tokens() is None
    assert storage.expires_at() is None and not storage.has_tokens()
    tokens = OAuthToken(access_token="acc", expires_in=600, refresh_token="ref")
    before = datetime.now().astimezone()
    await storage.set_tokens(tokens)
    await storage.set_client_info(client())
    assert await storage.get_tokens() == tokens
    info = await storage.get_client_info()
    assert info is not None and info.client_id == "c1"
    assert stat.S_IMODE(storage.path.stat().st_mode) == 0o600
    data = json.loads(storage.path.read_text())
    assert data["redirect_uri"] == REDIRECT_URI
    obtained = datetime.fromisoformat(data["obtained_at"])
    assert before <= obtained <= datetime.now().astimezone()
    assert storage.expires_at() == obtained + timedelta(seconds=600)
    assert storage.has_tokens()
    assert sorted(storage.token_values()) == ["acc", "ref"]
    storage.delete()
    assert not storage.path.exists() and not storage.has_tokens()
    storage.delete()


@pytest.mark.anyio
async def test_storage_ignores_client_for_other_redirect(tmp_path: Path) -> None:
    storage = FileTokenStorage(tmp_path / "x.json")
    await storage.set_client_info(client())
    data = json.loads(storage.path.read_text())
    data["redirect_uri"] = "http://localhost:9999/elsewhere"
    storage.path.write_text(json.dumps(data))
    assert await storage.get_client_info() is None


def test_client_metadata_auth_method() -> None:
    public = client_metadata(None)
    assert public.client_name == "Companion"
    assert [str(u) for u in public.redirect_uris or []] == [REDIRECT_URI]
    assert public.grant_types == ["authorization_code", "refresh_token"]
    assert public.response_types == ["code"]
    assert public.token_endpoint_auth_method == "none"
    assert client_metadata(OAuthClientConfig(clientId="a")).token_endpoint_auth_method == "none"
    confidential = client_metadata(OAuthClientConfig(clientId="a", clientSecret="${S}"))
    assert confidential.token_endpoint_auth_method == "client_secret_post"


@pytest.mark.anyio
async def test_seed_client_info_resolves_secret(tmp_path: Path) -> None:
    storage = FileTokenStorage(tmp_path / "x.json")
    secrets = SecretStore(tmp_path / "s", environ={"S": "shh"})
    seed_client_info(storage, None, secrets)
    assert not storage.path.exists()
    seed_client_info(storage, OAuthClientConfig(clientId="cid", clientSecret="${S}"), secrets)
    info = await storage.get_client_info()
    assert info is not None
    assert (info.client_id, info.client_secret) == ("cid", "shh")
    assert info.token_endpoint_auth_method == "client_secret_post"
    assert [str(u) for u in info.redirect_uris or []] == [REDIRECT_URI]


def test_background_auth_skips_servers_with_auth_header(tmp_path: Path) -> None:
    secrets = SecretStore(tmp_path / "s", environ={})
    header = McpServerConfig(type="http", url="http://x/mcp", headers={"authorization": "Bearer t"})
    assert background_auth("h", header, secrets, tmp_path) is None
    plain = McpServerConfig(type="http", url="http://x/mcp")
    assert background_auth("p", plain, secrets, tmp_path) is not None


def test_sdk_error_log_for_login_required_is_hidden(caplog: pytest.LogCaptureFixture) -> None:
    sdk = logging.getLogger("mcp.client.auth.oauth2")
    for exc in (LoginRequired(), ValueError("other")):
        try:
            raise exc
        except Exception:
            sdk.exception("OAuth flow error")
    assert [r.exc_info[1].__class__ for r in caplog.records if r.exc_info] == [ValueError]
