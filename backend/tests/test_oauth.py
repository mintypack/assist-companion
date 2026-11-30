import asyncio
import json
import logging
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import httpx2
import pytest
from conftest import OAuthMcp, free_port, store_login, wait_for
from fixtures import http_server
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from companion import oauth
from companion.config import McpServerConfig, OAuthClientConfig
from companion.mcp_manager import McpManager
from companion.oauth import (
    LOGIN_TIMEOUT_S,
    REDIRECT_URI,
    FileTokenStorage,
    LoginRequired,
    OAuthLoginError,
    OAuthLogins,
    TokenFileError,
    background_auth,
    client_metadata,
    seed_client_info,
)
from companion.secret_store import SecretStore

URL = "http://x/mcp"


def client(client_id: str = "c1") -> OAuthClientInformationFull:
    return OAuthClientInformationFull(client_id=client_id, redirect_uris=[AnyUrl(REDIRECT_URI)])


@pytest.mark.anyio
async def test_storage_round_trip_and_mode(tmp_path: Path) -> None:
    storage = FileTokenStorage(tmp_path / "oauth" / "x.json", URL)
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
    storage = FileTokenStorage(tmp_path / "x.json", URL)
    await storage.set_client_info(client())
    data = json.loads(storage.path.read_text())
    data["redirect_uri"] = "http://localhost:9999/elsewhere"
    storage.path.write_text(json.dumps(data))
    assert await storage.get_client_info() is None


@pytest.mark.anyio
@pytest.mark.parametrize("variant", ["http://X/mcp", "http://x/mcp/", "HTTP://x:80/mcp"])
async def test_login_survives_url_spelling_changes(tmp_path: Path, variant: str) -> None:
    await FileTokenStorage(tmp_path / "x.json", URL).set_tokens(OAuthToken(access_token="acc"))
    tokens = await FileTokenStorage(tmp_path / "x.json", variant).get_tokens()
    assert tokens is not None and tokens.access_token == "acc"


@pytest.mark.anyio
@pytest.mark.parametrize("other", ["http://x/other", "https://x/mcp", "http://x:8080/mcp"])
async def test_login_is_absent_for_another_url(tmp_path: Path, other: str) -> None:
    await FileTokenStorage(tmp_path / "x.json", URL).set_tokens(OAuthToken(access_token="acc"))
    assert await FileTokenStorage(tmp_path / "x.json", other).get_tokens() is None


@pytest.mark.anyio
async def test_probe_without_stored_login_writes_nothing(tmp_path: Path) -> None:
    storage = oauth._ProbeStorage(tmp_path / "staged.json", URL)
    await storage.set_client_info(client())
    info = await storage.get_client_info()
    assert info is not None and info.client_id == "c1"
    assert not storage.path.exists()


@pytest.mark.anyio
async def test_probe_refreshing_stored_login_writes_it(tmp_path: Path) -> None:
    await FileTokenStorage(tmp_path / "x.json", URL).set_tokens(OAuthToken(access_token="old"))
    await oauth._ProbeStorage(tmp_path / "x.json", URL).set_tokens(OAuthToken(access_token="new"))
    tokens = await FileTokenStorage(tmp_path / "x.json", URL).get_tokens()
    assert tokens is not None and tokens.access_token == "new"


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
    storage = FileTokenStorage(tmp_path / "x.json", URL)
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
    assert [(r.getMessage(), r.exc_info) for r in caplog.records] == [
        ("OAuth flow error (ValueError)", None)
    ]
    assert "other" not in caplog.text


def logins_with(tmp_path: Path) -> tuple[OAuthLogins, list[str]]:
    woken: list[str] = []
    secrets = SecretStore(tmp_path / "s", environ={})
    return OAuthLogins(tmp_path / "oauth", secrets, woken.append), woken


async def follow(authorization_url: str) -> str:
    """Open the authorization URL as the browser would and return where it redirects to."""
    async with httpx2.AsyncClient() as http:
        response = await http.get(authorization_url)
    assert response.status_code in (302, 307), response.text
    return response.headers["location"]


def with_query(url: str, **params: str) -> str:
    parts = urlsplit(url)
    query = parse_qs(parts.query) | {key: [value] for key, value in params.items()}
    return urlunsplit(parts._replace(query=urlencode(query, doseq=True)))


@pytest.mark.anyio
async def test_login_start_finish_connects(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    logins, woken = logins_with(tmp_path)
    cfg = McpServerConfig(type="http", url=oauth_mcp.url)
    try:
        before = datetime.now(UTC)
        pending = await logins.start("o", cfg)
        assert pending.server_id == "o"
        base = oauth_mcp.url.removesuffix("/mcp")
        assert pending.authorization_url.startswith(f"{base}/authorize?")
        lifetime = timedelta(seconds=LOGIN_TIMEOUT_S)
        assert before + lifetime <= pending.expires_at <= datetime.now(UTC) + lifetime
        assert logins.pending("o") == pending
        expires = await logins.finish("o", await follow(pending.authorization_url))
        assert expires is not None and expires > datetime.now(UTC)
        assert FileTokenStorage(tmp_path / "oauth" / "o.json", oauth_mcp.url).has_tokens()
        assert woken == ["o"]
        assert logins.pending("o") is None
        assert oauth_mcp.provider.hits == ["/register", "/authorize", "/token"]
    finally:
        logins.cancel_all()
    m = McpManager({"o": cfg}, SecretStore(tmp_path / "s", environ={}), tmp_path / "oauth")
    await m.start()
    try:
        assert m.status()[0].state == "connected"
    finally:
        await m.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "pasted",
    [
        "http://localhost:8765/oauth/callback?state=abc",
        "http://localhost:8765/oauth/callback",
        "not a url at all",
        "",
    ],
)
async def test_finish_rejects_url_without_code(
    tmp_path: Path, oauth_mcp: OAuthMcp, pasted: str
) -> None:
    logins, woken = logins_with(tmp_path)
    try:
        pending = await logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
        with pytest.raises(OAuthLoginError) as err:
            await logins.finish("o", pasted)
        assert str(err.value) == "That URL has no code parameter. Copy the whole address bar."
        assert logins.pending("o") == pending
        assert await logins.finish("o", await follow(pending.authorization_url)) is not None
        assert woken == ["o"]
    finally:
        logins.cancel_all()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "message"),
    [
        ("access_denied", "The login was denied. Start again."),
        ("temporarily_unavailable", "The provider is temporarily unavailable. Start again."),
        ("<b>evil-value</b>", "The provider refused the login. Start again."),
    ],
)
async def test_finish_reports_provider_error(
    tmp_path: Path, oauth_mcp: OAuthMcp, error: str, message: str
) -> None:
    logins, _ = logins_with(tmp_path)
    try:
        pending = await logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
        pasted = f"{REDIRECT_URI}?{urlencode({'error': error, 'state': 'x'})}"
        with pytest.raises(OAuthLoginError) as err:
            await logins.finish("o", pasted)
        assert str(err.value) == message
        assert logins.pending("o") == pending
    finally:
        logins.cancel_all()


def login_tasks() -> list[asyncio.Task[Any]]:
    return [
        t for t in asyncio.all_tasks() if t.get_name().startswith("oauth-login-") and not t.done()
    ]


@pytest.mark.anyio
async def test_concurrent_start_keeps_one_login(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    logins, _ = logins_with(tmp_path)
    cfg = McpServerConfig(type="http", url=oauth_mcp.url)
    first, second = await asyncio.gather(
        logins.start("o", cfg), logins.start("o", cfg), return_exceptions=True
    )
    assert isinstance(first, OAuthLoginError)
    assert str(first) == "Login was cancelled. Start again."
    assert isinstance(second, oauth.PendingLogin)
    assert logins.pending("o") == second
    assert len(login_tasks()) == 1
    logins.cancel_all()
    await wait_for(lambda: login_tasks() == [])


@pytest.mark.anyio
async def test_cancel_all_during_start_fails_the_start(
    tmp_path: Path, oauth_mcp: OAuthMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = oauth_mcp.provider
    register = provider.register_client

    async def slow_register(client_info: OAuthClientInformationFull) -> None:
        await register(client_info)
        await asyncio.sleep(1)

    monkeypatch.setattr(provider, "register_client", slow_register)
    logins, _ = logins_with(tmp_path)
    starting = asyncio.create_task(
        logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
    )
    await wait_for(lambda: "/register" in provider.hits)
    logins.cancel_all()
    with pytest.raises(OAuthLoginError) as err:
        await starting
    assert str(err.value) == "Login was cancelled. Start again."
    assert logins.pending("o") is None
    await wait_for(lambda: login_tasks() == [])


@pytest.mark.anyio
# The fixture serializes a token it was given in the wrong shape on purpose
@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings:UserWarning")
async def test_malformed_token_response_is_not_echoed(
    tmp_path: Path,
    oauth_mcp: OAuthMcp,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def bad_exchange(client: Any, authorization_code: Any) -> OAuthToken:
        return OAuthToken.model_construct(
            access_token="leaky-access-token", token_type="Bearer", expires_in="soon"
        )

    monkeypatch.setattr(oauth_mcp.provider, "exchange_authorization_code", bad_exchange)
    logins, woken = logins_with(tmp_path)
    try:
        pending = await logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(OAuthLoginError) as err:
                await logins.finish("o", await follow(pending.authorization_url))
        assert str(err.value) == (
            "Login failed: the provider's token response was rejected. Start again."
        )
        assert "leaky-access-token" not in caplog.text
        assert woken == []
        assert not FileTokenStorage(tmp_path / "oauth" / "o.json", oauth_mcp.url).has_tokens()
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_finish_with_wrong_state_fails(
    tmp_path: Path, oauth_mcp: OAuthMcp, caplog: pytest.LogCaptureFixture
) -> None:
    logins, woken = logins_with(tmp_path)
    try:
        pending = await logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
        location = await follow(pending.authorization_url)
        real_state = parse_qs(urlsplit(location).query)["state"][0]
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(OAuthLoginError) as err:
                await logins.finish("o", with_query(location, state="tampered-state"))
        assert str(err.value) == (
            "This URL is from a different login. Paste the URL from the latest sign-in."
        )
        assert logins.pending("o") == pending
        assert woken == []
        assert not FileTokenStorage(tmp_path / "oauth" / "o.json", oauth_mcp.url).has_tokens()
        logged = caplog.text
        assert real_state not in logged and "tampered-state" not in logged
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_finish_with_url_from_older_login_fails(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    logins, woken = logins_with(tmp_path)
    cfg = McpServerConfig(type="http", url=oauth_mcp.url)
    try:
        first = await logins.start("o", cfg)
        old_location = await follow(first.authorization_url)
        second = await logins.start("o", cfg)
        assert second.authorization_url != first.authorization_url
        assert logins.pending("o") == second
        with pytest.raises(OAuthLoginError) as err:
            await logins.finish("o", old_location)
        assert str(err.value) == (
            "This URL is from a different login. Paste the URL from the latest sign-in."
        )
        assert logins.pending("o") == second
        assert await logins.finish("o", await follow(second.authorization_url)) is not None
        assert woken == ["o"]
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_login_expires(
    tmp_path: Path, oauth_mcp: OAuthMcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "LOGIN_TIMEOUT_S", 0.2)
    logins, woken = logins_with(tmp_path)
    try:
        pending = await logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
        location = await follow(pending.authorization_url)
        await asyncio.sleep(0.4)
        with pytest.raises(OAuthLoginError) as err:
            await logins.finish("o", location)
        assert str(err.value) == "Login expired. Start again."
        assert logins.pending("o") is None
        assert woken == []
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_cancel_all_then_finish(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    logins, _ = logins_with(tmp_path)
    pending = await logins.start("o", McpServerConfig(type="http", url=oauth_mcp.url))
    location = await follow(pending.authorization_url)
    logins.cancel_all()
    assert logins.pending("o") is None
    with pytest.raises(OAuthLoginError) as err:
        await logins.finish("o", location)
    assert str(err.value) == "No login in progress. Start again."


@pytest.mark.anyio
async def test_cancel_one_login(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    logins, _ = logins_with(tmp_path)
    cfg = McpServerConfig(type="http", url=oauth_mcp.url)
    try:
        await logins.start("a", cfg)
        kept = await logins.start("b", cfg)
        logins.cancel("a")
        logins.cancel("missing")
        assert logins.pending("a") is None
        assert logins.pending("b") == kept
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_preregistered_client_skips_registration(tmp_path: Path, oauth_mcp: OAuthMcp) -> None:
    oauth_mcp.provider.clients["fixed"] = OAuthClientInformationFull(
        client_id="fixed", redirect_uris=[AnyUrl(REDIRECT_URI)], token_endpoint_auth_method="none"
    )
    logins, woken = logins_with(tmp_path)
    cfg = McpServerConfig(type="http", url=oauth_mcp.url, oauth=OAuthClientConfig(clientId="fixed"))
    try:
        pending = await logins.start("o", cfg)
        assert parse_qs(urlsplit(pending.authorization_url).query)["client_id"] == ["fixed"]
        assert await logins.finish("o", await follow(pending.authorization_url)) is not None
        assert "/register" not in oauth_mcp.provider.hits
        assert woken == ["o"]
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_login_to_repointed_url_registers_a_new_client(
    tmp_path: Path, oauth_mcp: OAuthMcp, other_oauth_mcp: OAuthMcp
) -> None:
    store_login(tmp_path / "oauth" / "o.json", oauth_mcp)
    logins, woken = logins_with(tmp_path)
    cfg = McpServerConfig(type="http", url=other_oauth_mcp.url)
    try:
        pending = await logins.start("o", cfg)
        assert parse_qs(urlsplit(pending.authorization_url).query)["client_id"] != ["stored"]
        assert await logins.finish("o", await follow(pending.authorization_url)) is not None
        other = other_oauth_mcp.provider
        assert other.hits == ["/register", "/authorize", "/token"]
        assert woken == ["o"]
        assert oauth_mcp.provider.hits == []
        data = json.loads((tmp_path / "oauth" / "o.json").read_text())
        assert data["server_url"] == other_oauth_mcp.url
        assert data["client_info"]["client_id"] != "stored"
    finally:
        logins.cancel_all()


@pytest.mark.anyio
async def test_stored_login_for_other_url_is_absent_but_still_redacted(
    tmp_path: Path, oauth_mcp: OAuthMcp
) -> None:
    path = tmp_path / "x.json"
    tokens = store_login(path, oauth_mcp)
    storage = FileTokenStorage(path, "http://elsewhere.invalid/mcp")
    assert await storage.get_tokens() is None
    assert await storage.get_client_info() is None
    assert not storage.has_tokens() and storage.expires_at() is None
    assert sorted(storage.token_values()) == sorted(
        [tokens.access_token, tokens.refresh_token or ""]
    )
    same = FileTokenStorage(path, oauth_mcp.url)
    assert await same.get_tokens() == tokens and same.has_tokens()


@pytest.mark.anyio
async def test_start_fails_when_server_does_not_ask_for_login(
    tmp_path: Path, http_mcp_url: str
) -> None:
    logins, _ = logins_with(tmp_path)
    headers = {"Authorization": f"Bearer {http_server.TOKEN}"}
    cfg = McpServerConfig(type="http", url=http_mcp_url, headers=headers)
    with pytest.raises(OAuthLoginError) as err:
        await logins.start("p", cfg)
    assert str(err.value) == "This server did not ask for a login."
    assert logins.pending("p") is None


@pytest.mark.anyio
async def test_start_fails_when_discovery_fails(tmp_path: Path) -> None:
    logins, _ = logins_with(tmp_path)
    url = f"http://127.0.0.1:{free_port()}/mcp"
    with pytest.raises(OAuthLoginError) as err:
        await logins.start("p", McpServerConfig(type="http", url=url))
    assert "ConnectError" in str(err.value)
    assert logins.pending("p") is None


@pytest.mark.anyio
async def test_disconnect_deletes_tokens_and_wakes(tmp_path: Path) -> None:
    logins, woken = logins_with(tmp_path)
    storage = FileTokenStorage(tmp_path / "oauth" / "o.json", URL)
    await storage.set_tokens(OAuthToken(access_token="acc"))
    logins.disconnect("o")
    assert not storage.path.exists()
    assert woken == ["o"]


@pytest.mark.anyio
async def test_seed_client_info_writes_only_when_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FileTokenStorage(tmp_path / "x.json", URL)
    secrets = SecretStore(tmp_path / "s", environ={})
    saves: list[dict[str, Any]] = []
    original = FileTokenStorage._save

    def counting_save(self: FileTokenStorage, data: dict[str, Any]) -> None:
        saves.append(data)
        original(self, data)

    monkeypatch.setattr(FileTokenStorage, "_save", counting_save)
    seed_client_info(storage, OAuthClientConfig(clientId="cid"), secrets)
    seed_client_info(storage, OAuthClientConfig(clientId="cid"), secrets)
    assert len(saves) == 1
    seed_client_info(storage, OAuthClientConfig(clientId="other"), secrets)
    assert len(saves) == 2
    info = await storage.get_client_info()
    assert info is not None and info.client_id == "other"


@pytest.mark.anyio
async def test_seeded_client_is_dropped_when_client_id_removed(tmp_path: Path) -> None:
    storage = FileTokenStorage(tmp_path / "x.json", URL)
    secrets = SecretStore(tmp_path / "s", environ={})
    seed_client_info(storage, OAuthClientConfig(clientId="cid"), secrets)
    await storage.set_tokens(OAuthToken(access_token="acc"))
    seed_client_info(storage, None, secrets)
    assert await storage.get_client_info() is None
    assert storage.has_tokens()


@pytest.mark.anyio
async def test_registered_client_is_kept_without_client_id(tmp_path: Path) -> None:
    storage = FileTokenStorage(tmp_path / "x.json", URL)
    await storage.set_client_info(client("registered"))
    before = storage.path.read_text()
    seed_client_info(storage, None, SecretStore(tmp_path / "s", environ={}))
    info = await storage.get_client_info()
    assert info is not None and info.client_id == "registered"
    assert storage.path.read_text() == before


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("content", "reader"),
    [
        ("{not json", "tokens"),
        ("{not json", "client"),
        ("[1, 2]", "tokens"),
        (json.dumps({"tokens": {"access_token": "leaky-token-value", "token_type": 5}}), "tokens"),
        (json.dumps({"client_info": {"client_id": 5}, "redirect_uri": REDIRECT_URI}), "client"),
    ],
)
async def test_malformed_token_file_is_an_error(tmp_path: Path, content: str, reader: str) -> None:
    storage = FileTokenStorage(tmp_path / "x.json", None)
    storage.path.write_text(content)
    with pytest.raises(TokenFileError) as err:
        if reader == "tokens":
            await storage.get_tokens()
        else:
            await storage.get_client_info()
    assert "leaky-token-value" not in str(err.value)


@pytest.mark.parametrize("obtained_at", ["not a date", 5, None, "9999-12-31T23:59:59+00:00"])
def test_expires_at_with_bad_timestamp_is_token_file_error(tmp_path: Path, obtained_at: Any):
    path = tmp_path / "x.json"
    token = {"access_token": "acc", "token_type": "Bearer", "expires_in": 10**6}
    path.write_text(json.dumps({"tokens": token, "obtained_at": obtained_at}))
    with pytest.raises(TokenFileError):
        FileTokenStorage(path, None).expires_at()
