import asyncio
import base64
import binascii
import dataclasses
import functools
import json
import os
import secrets
import time
import wave
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from companion.alarm_media import (
    ALARM,
    REMINDER,
    MediaError,
    MediaFile,
    MediaFolder,
    list_media,
    media_url,
    remove_media,
    save_media,
)
from companion.alarm_media import MAX_BYTES as MEDIA_MAX_BYTES
from companion.alarm_media import TOO_BIG as MEDIA_TOO_BIG
from companion.alarm_media import clean_name as clean_media_name
from companion.builtin_tools import utc_now
from companion.calendars import CalendarClient, CalendarError
from companion.character import installed_characters
from companion.chime import MAX_BYTES as CHIME_MAX_BYTES
from companion.chime import TOO_BIG as CHIME_TOO_BIG
from companion.chime import ChimeError, current_chime, remove_chime, save_chime
from companion.config import (
    HA_TOKEN_SECRET,
    HOME_ASSISTANT_ID,
    Config,
    ConfigError,
    FieldError,
    HomeAssistantConfig,
    McpServerConfig,
    SttConfig,
    TtsConfig,
    config_schema,
    load_yaml,
    validate_config_data,
    validate_section_data,
    validate_server_data,
    write_config_data,
    write_config_text,
)
from companion.debug import MIN_REDACT_LEN, Redact
from companion.ha_client import HaError
from companion.llm import list_models
from companion.mcp_manager import ServerStatus, auth_kind, describe_error
from companion.oauth import FileTokenStorage, OAuthLoginError, TokenFileError, has_auth_header
from companion.phone import HaPhone, PhoneError
from companion.reminders import ReminderError, describe, reminder_json
from companion.runtime import Runtime, RuntimeHolder
from companion.secret_store import MissingSecretError, SecretStore
from companion.speech import OpenAISynthesizer, OpenAITranscriber, SpeechError
from companion.validation import probe_server, validate

MEDIA_LOCKS = {ALARM.folder: asyncio.Lock(), REMINDER.folder: asyncio.Lock()}
STT_SAMPLE = "stt-sample.wav"
TTS_SAMPLE_TEXT = "Hello, this is a voice test."
AUTH_CHALLENGE = {"WWW-Authenticate": 'Basic realm="assist-companion settings"'}
NOT_RUNNING = "The backend is not running. Fix the config first."
NOT_OAUTH = "This server does not use OAuth sign-in."
DISCONNECT_FAILED = "Could not remove the stored login."


class RawConfigBody(BaseModel):
    text: str


class ConfigBody(BaseModel):
    config: Any


class ValidateBody(BaseModel):
    config: Any
    probe: bool = False


class ServerTestBody(BaseModel):
    id: str
    server: Any


class HomeAssistantTestBody(BaseModel):
    url: str


class NotifyTestBody(BaseModel):
    service: str


class ModelsBody(BaseModel):
    base_url: str
    api_key: str


class SttTestBody(BaseModel):
    stt: Any


class TtsTestBody(BaseModel):
    tts: Any


class FinishBody(BaseModel):
    url: str


class SecretBody(BaseModel):
    value: str


def admin_password() -> str | None:
    return os.environ.get("ADMIN_PASSWORD") or None


def ws_token() -> str | None:
    return os.environ.get("WS_TOKEN") or None


def password_matches(authorization: str | None, password: str) -> bool:
    """Check an HTTP Basic Authorization header against the password; the username is ignored."""
    if authorization is None:
        return False
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    _, colon, supplied = decoded.partition(b":")
    if not colon:
        return False
    return secrets.compare_digest(supplied, password.encode("utf-8"))


def require_admin(request: Request) -> None:
    password = admin_password()
    if password is None:
        return
    if not password_matches(request.headers.get("authorization"), password):
        raise HTTPException(401, "Authentication required", headers=AUTH_CHALLENGE)


def media_json(kind: MediaFolder, item: MediaFile) -> dict[str, Any]:
    return {**dataclasses.asdict(item), "url": media_url(kind, item.name)}


def error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


def field_errors(errors: list[FieldError]) -> list[dict[str, str]]:
    return [dataclasses.asdict(e) for e in errors]


@dataclasses.dataclass
class ConfigFile:
    """The config file on disk: raw text, parsed YAML data, and its schema errors."""

    raw: str
    data: dict[str, Any] | None
    config: Config | None
    errors: list[FieldError]


def read_config_file(path: Path) -> ConfigFile:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ConfigFile("", None, None, [FieldError("", f"Config file not found: {path}")])
    except (OSError, UnicodeDecodeError):
        return ConfigFile("", None, None, [FieldError("", f"Cannot read config file {path}")])
    try:
        data = load_yaml(raw)
    except ConfigError as exc:
        return ConfigFile(raw, None, None, exc.errors)
    config, errors = validate_config_data(data)
    return ConfigFile(raw, data if isinstance(data, dict) else None, config, errors)


def secret_fields(data: dict[str, Any] | None) -> list[tuple[str, str]]:
    """List (dotted path, value) for every config field that may reference a secret."""
    if data is None:
        return []
    fields: list[tuple[str, str]] = []
    for section in ("llm", "stt", "tts"):
        values = data.get(section)
        if isinstance(values, dict) and isinstance(values.get("api_key"), str):
            fields.append((f"{section}.api_key", values["api_key"]))
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return fields
    for server_id, server in servers.items():
        if not isinstance(server, dict):
            continue
        base = f"mcpServers.{server_id}"
        for key in ("env", "headers"):
            values = server.get(key)
            if isinstance(values, dict):
                fields += [
                    (f"{base}.{key}.{name}", value)
                    for name, value in values.items()
                    if isinstance(value, str)
                ]
        oauth = server.get("oauth")
        if isinstance(oauth, dict) and isinstance(oauth.get("clientSecret"), str):
            fields.append((f"{base}.oauth.clientSecret", oauth["clientSecret"]))
    return fields


def secret_entries(store: SecretStore, config_file: ConfigFile) -> list[dict[str, Any]]:
    used_by: dict[str, list[str]] = {}
    for path, value in secret_fields(config_file.data):
        for name in store.referenced(value):
            used_by.setdefault(name, []).append(path)
    if config_file.data is not None and config_file.data.get(HOME_ASSISTANT_ID) is not None:
        used_by.setdefault(HA_TOKEN_SECRET, []).append(HOME_ASSISTANT_ID)
    try:
        names = set(used_by) | set(store.file_names())
        return [
            {"name": name, "source": store.source(name), "used_by": used_by.get(name, [])}
            for name in sorted(names)
        ]
    except (ValueError, OSError):
        # A broken or unreadable secrets file is already reported as the runtime error
        return []


def token_expires_at(oauth_dir: Path, server_id: str, server: McpServerConfig) -> datetime | None:
    if server.url is None:
        return None
    try:
        return FileTokenStorage(oauth_dir / f"{server_id}.json", server.url).expires_at()
    except TokenFileError:
        return None


def server_entries(
    runtime: Runtime, config: Config | None, oauth_dir: Path, redact: Redact
) -> list[dict[str, Any]]:
    if runtime.mcp is not None:
        statuses = runtime.mcp.status()
        # The running servers come from the config the runtime loaded, not the file on disk
        config = runtime.config
    elif config is not None:
        # The runtime failed to start, so every configured server is listed as stopped
        statuses = [
            ServerStatus(
                name=server_id,
                type=server.type,
                state="stopped",
                error=None,
                auth=auth_kind(server_id, server, oauth_dir),
            )
            for server_id, server in config.servers().items()
        ]
    else:
        statuses = []
    entries = []
    for status in statuses:
        pending = runtime.logins.pending(status.name) if runtime.logins is not None else None
        entry = dataclasses.asdict(status)
        if status.error is not None:
            entry["error"] = redact(status.error)
        entry["login"] = (
            {"authorization_url": pending.authorization_url, "expires_at": pending.expires_at}
            if pending is not None
            else None
        )
        server = config.servers().get(status.name) if config is not None else None
        entry["token_expires_at"] = (
            token_expires_at(oauth_dir, status.name, server) if server is not None else None
        )
        entries.append(entry)
    return entries


def character_entries(characters_dir: Path) -> list[dict[str, Any]]:
    return [
        {
            "id": character.id,
            "name": character.name,
            "voice": character.voice,
            "wake_phrases": list(character.wake_phrases),
            "persona": character.persona,
        }
        for character in installed_characters(characters_dir)
    ]


@functools.cache
def timezones() -> list[str]:
    return sorted(available_timezones())


def settings_state(holder: RuntimeHolder, clients: int) -> dict[str, Any]:
    runtime = holder.current
    config_file = read_config_file(holder.paths.config)
    oauth_dir = holder.paths.data / "oauth"
    redact = holder.debug.redact
    state = {
        "auth_enabled": admin_password() is not None,
        "chat_token_enabled": ws_token() is not None,
        "version": version("companion"),
        "started_at": holder.started_at,
        "config_loaded_at": runtime.config_loaded_at,
        "clients": clients,
        "chime": chime.to_json() if (chime := current_chime(holder.paths.data)) else None,
        "config": config_file.data,
        "config_raw": config_file.raw if config_file.data is None else None,
        "errors": field_errors(config_file.errors),
        "runtime_error": redact(runtime.error) if runtime.error is not None else None,
        "schema": config_schema(),
        "secrets": secret_entries(runtime.secrets, config_file),
        "servers": server_entries(runtime, config_file.config, oauth_dir, redact),
        "tools": runtime.sessions.tool_states() if runtime.sessions else [],
        "characters": character_entries(holder.paths.characters),
        "timezones": timezones(),
        "calendar_scan": runtime.calendar.status() if runtime.calendar is not None else None,
    }
    return jsonable_encoder(state)


async def validation_error(request: Request, exc: Exception) -> JSONResponse:
    """Report a malformed body without echoing its input, which may hold a secret."""
    assert isinstance(exc, RequestValidationError)
    detail = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def client_count(request: Request) -> int:
    return len(request.app.state.clients)


def settings_router(holder: RuntimeHolder) -> APIRouter:
    page = files("companion").joinpath("static", "settings.html").read_text(encoding="utf-8")
    router = APIRouter(dependencies=[Depends(require_admin)])

    def running_server(server_id: str) -> McpServerConfig | None:
        config = holder.current.config
        if config is None:
            return None
        return config.servers().get(server_id)

    @router.get("/settings", response_class=HTMLResponse)
    async def settings_html() -> str:
        return page

    @router.get("/api/settings")
    async def get_settings(request: Request) -> dict[str, Any]:
        return settings_state(holder, client_count(request))

    @router.post("/api/settings/validate")
    async def validate_config(body: ValidateBody) -> dict[str, Any]:
        paths = holder.paths
        return await validate(
            body.config, holder.current.secrets, paths.characters, paths.data / "oauth", body.probe
        )

    @router.put("/api/settings/config", response_model=None)
    async def put_config(request: Request, body: ConfigBody) -> dict[str, Any] | JSONResponse:
        # MCP test connects never block a save
        paths = holder.paths
        result = await validate(
            body.config, holder.current.secrets, paths.characters, paths.data / "oauth", False
        )
        if result["errors"]:
            return JSONResponse({"errors": result["errors"]}, status_code=400)
        try:
            write_config_data(holder.paths.config, body.config)
        except ConfigError as exc:
            return JSONResponse({"errors": field_errors(exc.errors)}, status_code=400)
        await holder.reload()
        return settings_state(holder, client_count(request))

    def resolve_key(raw: str) -> tuple[str, JSONResponse | None]:
        """Resolve a typed or referenced API key, or give the error response to return."""
        try:
            return holder.current.secrets.resolve(raw), None
        except MissingSecretError as exc:
            return "", error(f"Secret {exc.name} is not set.", 400)
        except (ValueError, OSError):
            return "", error("The secrets file cannot be read.", 400)

    def redact(message: str, *keys: str) -> str:
        message = holder.debug.redact(message)
        # The typed key may not be saved anywhere yet, so it is also replaced literally
        for key in keys:
            if len(key) >= MIN_REDACT_LEN:
                message = message.replace(key, "[api key]")
        return message

    @router.post("/api/settings/llm/models", response_model=None)
    async def llm_models(body: ModelsBody) -> dict[str, Any] | JSONResponse:
        base_url = body.base_url.strip()
        if not base_url:
            return error("Set the base URL first.", 400)
        api_key, failure = resolve_key(body.api_key)
        if failure is not None:
            return failure
        try:
            models = await list_models(base_url, api_key)
        except Exception as exc:
            return error(
                f"Could not list models: {redact(describe_error(exc), api_key, body.api_key)}", 400
            )
        return {"models": models}

    @router.post("/api/settings/stt/test", response_model=None)
    async def stt_test(body: SttTestBody) -> dict[str, Any] | JSONResponse:
        config, errors = validate_section_data(SttConfig, "stt", body.stt)
        if config is None:
            return JSONResponse({"errors": field_errors(errors)}, status_code=422)
        api_key, failure = resolve_key(config.api_key)
        if failure is not None:
            return failure
        with wave.open(str(files("companion") / "static" / STT_SAMPLE), "rb") as sample:
            rate = sample.getframerate()
            pcm = sample.readframes(sample.getnframes())
        started = time.monotonic()
        try:
            text = await OpenAITranscriber(config, api_key).transcribe(pcm, rate)
        except SpeechError as exc:
            return error(f"Could not transcribe: {redact(str(exc), api_key, config.api_key)}", 400)
        return {"text": text, "ms": round((time.monotonic() - started) * 1000)}

    @router.post("/api/settings/tts/test", response_model=None)
    async def tts_test(body: TtsTestBody) -> dict[str, Any] | JSONResponse:
        config, errors = validate_section_data(TtsConfig, "tts", body.tts)
        if config is None:
            return JSONResponse({"errors": field_errors(errors)}, status_code=422)
        api_key, failure = resolve_key(config.api_key)
        if failure is not None:
            return failure
        synthesizer = OpenAISynthesizer(config, api_key, config.voice)
        started = time.monotonic()
        first_audio: float | None = None
        size = 0
        try:
            async for chunk in synthesizer.synthesize(TTS_SAMPLE_TEXT):
                if first_audio is None:
                    first_audio = time.monotonic()
                size += len(chunk)
        except SpeechError as exc:
            return error(f"Could not synthesize: {redact(str(exc), api_key, config.api_key)}", 400)
        if first_audio is None:
            return error("Could not synthesize: the server returned no audio", 400)
        finished = time.monotonic()
        return {
            "ms": round((finished - started) * 1000),
            "first_audio_ms": round((first_audio - started) * 1000),
            "seconds": round(size / 2 / synthesizer.sample_rate, 2),
        }

    @router.put("/api/settings/config/raw", response_model=None)
    async def put_config_raw(
        request: Request, body: RawConfigBody
    ) -> dict[str, Any] | JSONResponse:
        try:
            write_config_text(holder.paths.config, body.text)
        except ConfigError as exc:
            return error(str(exc), 400)
        await holder.reload()
        return settings_state(holder, client_count(request))

    @router.post("/api/settings/mcp/test", response_model=None)
    async def test_server(body: ServerTestBody) -> dict[str, Any] | JSONResponse:
        server, errors = validate_server_data(body.id, body.server)
        if server is None:
            return JSONResponse({"errors": field_errors(errors)}, status_code=400)
        result = await probe_server(
            body.id, server, holder.current.secrets, holder.paths.data / "oauth"
        )
        return dataclasses.asdict(result)

    @router.post("/api/settings/home-assistant/test", response_model=None)
    async def test_home_assistant(body: HomeAssistantTestBody) -> dict[str, Any] | JSONResponse:
        config, errors = validate_section_data(
            HomeAssistantConfig, HOME_ASSISTANT_ID, {"url": body.url}
        )
        if config is None:
            return JSONResponse({"errors": field_errors(errors)}, status_code=400)
        result = await probe_server(
            HOME_ASSISTANT_ID,
            config.mcp_server(),
            holder.current.secrets,
            holder.paths.data / "oauth",
        )
        return dataclasses.asdict(result)

    @router.get("/api/settings/home-assistant/notify-services")
    async def notify_services() -> dict[str, Any]:
        media = holder.current.media
        if media is None or not media.client.connected:
            return {"connected": False, "services": []}
        try:
            return {"connected": True, "services": await media.client.notify_services()}
        except HaError:
            return {"connected": False, "services": []}

    @router.get("/api/settings/calendars")
    async def calendars() -> dict[str, Any]:
        runtime = holder.current
        ha = runtime.config.home_assistant if runtime.config is not None else None
        if ha is None:
            return {"error": "Set up Home Assistant first."}
        try:
            token = runtime.secrets.resolve(f"${{{HA_TOKEN_SECRET}}}")
        except MissingSecretError:
            return {"error": f"Set the {HA_TOKEN_SECRET} secret first."}
        try:
            found = await CalendarClient(ha.url, token).calendars()
        except CalendarError as exc:
            return {"error": str(exc)}
        return {"calendars": [{"id": id, "name": name} for id, name in found]}

    @router.post("/api/settings/home-assistant/notify-test", response_model=None)
    async def notify_test(body: NotifyTestBody) -> dict[str, Any] | JSONResponse:
        if not body.service.startswith("notify."):
            return error("The service must start with notify.", 400)
        media = holder.current.media
        if media is None:
            return error("Home Assistant is not connected.", 400)
        phone = HaPhone(media.client, body.service)
        try:
            await phone.send("Test", "Normal priority test from Nova", False)
            await phone.send("Test", "High priority test from Nova", True)
        except PhoneError as exc:
            return error(str(exc), 400)
        return {"ok": True}

    @router.post("/api/settings/mcp/{server_id}/reconnect")
    async def reconnect(server_id: str) -> Response:
        mcp = holder.current.mcp
        if mcp is None:
            return error(NOT_RUNNING, 409)
        if server_id not in {s.name for s in mcp.status()}:
            return error("Unknown server.", 404)
        mcp.wake(server_id)
        return Response(status_code=204)

    @router.post("/api/settings/mcp/{server_id}/oauth/start", response_model=None)
    async def oauth_start(server_id: str) -> dict[str, Any] | JSONResponse:
        logins = holder.current.logins
        if logins is None:
            return error(NOT_RUNNING, 409)
        server = running_server(server_id)
        if server is None or server.type != "http" or has_auth_header(server):
            return error(NOT_OAUTH, 400)
        try:
            pending = await logins.start(server_id, server)
        except OAuthLoginError as exc:
            return error(str(exc), 400)
        return jsonable_encoder(
            {"authorization_url": pending.authorization_url, "expires_at": pending.expires_at}
        )

    @router.post("/api/settings/mcp/{server_id}/oauth/finish", response_model=None)
    async def oauth_finish(server_id: str, body: FinishBody) -> dict[str, Any] | JSONResponse:
        logins = holder.current.logins
        if logins is None:
            return error(NOT_RUNNING, 409)
        try:
            expires_at = await logins.finish(server_id, body.url)
        except OAuthLoginError as exc:
            return error(str(exc), 400)
        return jsonable_encoder({"token_expires_at": expires_at})

    @router.delete("/api/settings/mcp/{server_id}/oauth/pending")
    async def oauth_cancel(server_id: str) -> Response:
        logins = holder.current.logins
        if logins is not None:
            logins.cancel(server_id)
        return Response(status_code=204)

    @router.delete("/api/settings/mcp/{server_id}/oauth")
    async def oauth_disconnect(server_id: str) -> Response:
        logins = holder.current.logins
        if logins is None:
            return error(NOT_RUNNING, 409)
        if running_server(server_id) is None:
            return error("Unknown server.", 404)
        logins.cancel(server_id)
        try:
            logins.disconnect(server_id)
        except OSError:
            # The OS message names file paths, so a fixed message is returned
            return error(DISCONNECT_FAILED, 400)
        return Response(status_code=204)

    @router.get("/api/debug/turns", response_model=None)
    async def debug_turns() -> Response:
        # The turns can be large, so they are encoded off the event loop without validation
        body = await asyncio.to_thread(json.dumps, holder.debug.turns())
        return Response(body, media_type="application/json")

    @router.get("/api/debug/logs")
    async def debug_logs(after: int = 0) -> list[dict[str, Any]]:
        return holder.debug.logs(after)

    @router.get("/api/debug/logs/stream")
    async def debug_log_stream(after: int | None = None) -> StreamingResponse:
        async def events() -> AsyncIterator[str]:
            # A restarted backend numbers its lines from 1 again, which the page tells by this
            boot = {"started_at": holder.started_at.isoformat()}
            yield f"event: boot\ndata: {json.dumps(boot)}\n\n"
            async with aclosing(holder.debug.subscribe(after)) as records:
                async for record in records:
                    yield f"data: {json.dumps(record)}\n\n"

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @router.put("/api/settings/chime", response_model=None)
    async def put_chime(request: Request) -> Response:
        # The body is the raw audio file; its name comes URL-encoded in a header
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > CHIME_MAX_BYTES:
                return error(CHIME_TOO_BIG, 413)
        name = unquote(request.headers.get("x-chime-name", ""))
        try:
            chime = save_chime(holder.paths.data, bytes(data), name)
        except ChimeError as exc:
            return error(str(exc), 400)
        except OSError as exc:
            return error(f"Could not store the chime: {exc.strerror or exc}", 500)
        return JSONResponse(chime.to_json())

    @router.delete("/api/settings/chime", response_model=None)
    async def delete_chime() -> Response:
        try:
            remove_chime(holder.paths.data)
        except OSError as exc:
            return error(f"Could not remove the chime: {exc.strerror or exc}", 500)
        return Response(status_code=204)

    def add_media_routes(kind: MediaFolder) -> None:
        lock = MEDIA_LOCKS[kind.folder]
        path = f"/api/settings/{kind.folder}"

        @router.get(path)
        async def get_media() -> dict[str, Any]:
            return {
                "files": [media_json(kind, item) for item in list_media(kind, holder.paths.data)]
            }

        @router.put(path, response_model=None)
        async def put_media(request: Request) -> Response:
            # The name comes URL-encoded in a header and is checked before the body is read
            try:
                name = clean_media_name(kind, unquote(request.headers.get("x-media-name", "")))
            except MediaError as exc:
                return error(str(exc), 400)
            # The body is the raw file, read in chunks and refused as soon as it passes the limit
            data = bytearray()
            try:
                async for chunk in request.stream():
                    data.extend(chunk)
                    if len(data) > MEDIA_MAX_BYTES:
                        return error(MEDIA_TOO_BIG, 413)
            except ClientDisconnect:
                # The uploader went away; nothing is stored and there is nobody to answer
                return Response(status_code=400)
            try:
                # The write runs in a thread so it does not stall the event loop; the lock keeps
                # two uploads from picking the same free name
                async with lock:
                    saved = await asyncio.to_thread(save_media, kind, holder.paths.data, data, name)
            except MediaError as exc:
                return error(str(exc), 400)
            except OSError as exc:
                return error(f"Could not store the file: {exc.strerror or exc}", 500)
            return JSONResponse(media_json(kind, saved))

        @router.delete(path + "/{name}", response_model=None)
        async def delete_media(name: str) -> Response:
            try:
                async with lock:
                    await asyncio.to_thread(remove_media, kind, holder.paths.data, name)
            except MediaError as exc:
                return error(str(exc), 404)
            except OSError as exc:
                return error(f"Could not remove the file: {exc.strerror or exc}", 500)
            return Response(status_code=204)

    add_media_routes(ALARM)
    add_media_routes(REMINDER)

    @router.get("/api/settings/reminders", response_model=None)
    async def list_reminders() -> dict[str, Any] | JSONResponse:
        runtime = holder.current
        if runtime.reminders is None or runtime.config is None:
            reason = runtime.error or "unknown error"
            return error(f"Backend is not configured: {reason}", 503)
        tz = ZoneInfo(runtime.config.timezone)
        now = utc_now()
        try:
            reminders = runtime.reminders.all()
        except ReminderError as exc:
            return {"items": [], "error": str(exc)}
        items = [{**reminder_json(r), "line": describe(r, tz, now)} for r in reminders]
        return {"items": items, "error": None}

    @router.delete("/api/settings/reminders/{reminder_id}", response_model=None)
    async def cancel_reminder(reminder_id: str) -> Response:
        store = holder.current.reminders
        if store is None:
            return error(NOT_RUNNING, 409)
        try:
            found = store.get(reminder_id) is not None
            if found:
                store.cancel(reminder_id)
        except ReminderError as exc:
            return error(str(exc), 400)
        if not found:
            return error(f"No reminder {reminder_id}.", 404)
        return Response(status_code=204)

    @router.put("/api/settings/secrets/{name}")
    async def put_secret(name: str, body: SecretBody) -> Response:
        try:
            holder.current.secrets.set(name, body.value)
        except (ValueError, OSError) as exc:
            return error(str(exc), 400)
        await holder.reload()
        return Response(status_code=204)

    @router.delete("/api/settings/secrets/{name}")
    async def delete_secret(name: str) -> Response:
        try:
            holder.current.secrets.delete(name)
        except (ValueError, OSError) as exc:
            return error(str(exc), 400)
        await holder.reload()
        return Response(status_code=204)

    return router
