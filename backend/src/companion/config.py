import re
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from companion.atomic import write_atomic
from companion.wake import WakePhrase, check_phrases

_SERVER_ID_RE = re.compile(r"^[a-z0-9_-]{1,20}$")
_NOT_IN_HOST_RE = re.compile(r"://|[/@\s]")

HOME_ASSISTANT_ID = "home_assistant"
HA_TOKEN_SECRET = "HA_TOKEN"
_HA_MCP_PATH = "/api/mcp"


@dataclass(frozen=True)
class FieldError:
    """One validation problem at a dotted config path (empty for the whole document)."""

    path: str
    message: str


class ConfigError(Exception):
    """Human readable configuration problem, shown on the settings page."""

    def __init__(self, errors: list[FieldError] | str) -> None:
        if isinstance(errors, str):
            errors = [FieldError("", errors)]
        self.errors = errors
        super().__init__(
            "\n".join(f"{e.path}: {e.message}" if e.path else e.message for e in errors)
        )


def _check_host_name(value: str) -> str:
    if not value:
        raise ValueError("a host name is required, for example nas.local")
    if _NOT_IN_HOST_RE.search(value):
        raise ValueError(
            f"{value!r} is not a bare host name; "
            "leave out any scheme, path, user name, or spaces, for example nas.local"
        )
    return value


HostName = Annotated[str, AfterValidator(_check_host_name)]


def _check_header_value(value: str) -> str:
    if not value.strip():
        raise ValueError("a value is required; choose a secret or remove the header")
    return value


HeaderValue = Annotated[str, AfterValidator(_check_header_value)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LLMConfig(_Strict):
    base_url: str = Field(
        description="Base URL of any OpenAI-compatible chat completions endpoint."
    )
    model: str = Field(description="Model used for conversation.")
    api_key: str = Field(
        default="", description="API key for the endpoint. Use ${NAME} to reference a secret."
    )
    summary_model: str | None = Field(
        default=None, description="Optional cheaper model used for session summaries."
    )
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = (
        Field(
            default=None,
            description="Reasoning effort sent as reasoning_effort. "
            "Leave unset to use the provider default.",
        )
    )

    @field_validator("base_url", "model")
    @classmethod
    def _check_not_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value


def _check_not_blank(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be empty")
    return value


class SttConfig(_Strict):
    base_url: str = Field(
        description="Base URL of any OpenAI-compatible audio transcriptions endpoint."
    )
    model: str = Field(description="Model used for speech to text.")
    api_key: str = Field(
        default="", description="API key for the endpoint. Use ${NAME} to reference a secret."
    )
    language: str = Field(default="en", description="Language code sent with each transcription.")

    @field_validator("base_url", "model")
    @classmethod
    def _check_not_empty(cls, value: str) -> str:
        return _check_not_blank(value)


class TtsConfig(_Strict):
    base_url: str = Field(description="Base URL of any OpenAI-compatible audio speech endpoint.")
    model: str = Field(description="Model used for text to speech.")
    voice: str = Field(description="Default voice, used when the character pack sets none.")
    api_key: str = Field(
        default="", description="API key for the endpoint. Use ${NAME} to reference a secret."
    )
    speed: float | None = Field(
        default=None, gt=0, description="Speaking speed multiplier. Leave unset for the default."
    )

    @field_validator("base_url", "model", "voice")
    @classmethod
    def _check_not_empty(cls, value: str) -> str:
        return _check_not_blank(value)


class SessionConfig(_Strict):
    idle_timeout_minutes: int = Field(
        default=25, gt=0, description="Minutes of silence before a session ends and is summarized."
    )
    summary_window_hours: int = Field(
        default=36, gt=0, description="How far back session summaries are included in the prompt."
    )
    retention_days: int = Field(
        default=180, gt=0, description="Days a session's transcript and summary are kept."
    )
    context_budget_tokens: int = Field(
        default=100000, gt=0, description="Approximate token budget for the conversation context."
    )


class MemoryConfig(_Strict):
    user_max_chars: int = Field(default=4000, gt=0, description="Character cap for USER.md.")
    memory_max_chars: int = Field(default=6000, gt=0, description="Character cap for MEMORY.md.")


class LookConfig(_Strict):
    countdown_s: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Seconds the tablet counts down before the look tool takes its photo.",
    )


class ToolLoadingConfig(_Strict):
    promote_min_sessions: int = Field(
        default=3,
        ge=0,
        description=(
            "A deferred tool is promoted when used in this many of the last "
            "promote_window sessions."
        ),
    )
    promote_window: int = Field(
        default=10, ge=0, description="Number of recent sessions considered for promotion."
    )
    promote_max_tools: int = Field(default=10, ge=0, description="Upper bound on promoted tools.")


class OAuthClientConfig(_Strict):
    model_config = ConfigDict(extra="forbid", validate_by_alias=True, serialize_by_alias=True)

    client_id: str = Field(
        alias="clientId",
        description="OAuth client id, for providers without dynamic client registration.",
    )
    client_secret: str | None = Field(
        default=None,
        alias="clientSecret",
        description="Optional OAuth client secret. Use ${NAME} to reference a secret.",
    )


def _check_disjoint(disabled: list[str], always: list[str] | None) -> list[str]:
    both = [name for name in disabled if name in (always or [])]
    if both:
        raise ValueError(f"tools cannot be in both always and disabled: {', '.join(both)}")
    return disabled


class McpServerConfig(_Strict):
    type: Literal["stdio", "http"] = Field(
        description="stdio launches a local process; http connects to a remote server."
    )
    command: str | None = Field(
        default=None, validate_default=True, description="Executable to launch (stdio only)."
    )
    args: list[str] = Field(
        default_factory=list, description="Arguments for the command (stdio only)."
    )
    env: dict[str, str] = Field(
        default_factory=dict,
        description="Environment for the process (stdio only). Values may use ${NAME} secrets.",
    )
    url: str | None = Field(
        default=None, validate_default=True, description="Server URL (http only)."
    )
    headers: dict[str, HeaderValue] = Field(
        default_factory=dict,
        description="HTTP headers (http only). Values may use ${NAME} secrets.",
    )
    always: list[str] | None = Field(
        default=None,
        description=(
            "Tools loaded up front; the rest are deferred. "
            "Omit to load every enabled tool, use [] to defer all of them."
        ),
    )
    disabled: list[str] = Field(default_factory=list, description="Tools hidden from the model.")
    oauth: OAuthClientConfig | None = Field(
        default=None,
        description="OAuth client settings for providers without dynamic registration (http only).",
    )

    @field_validator("type", mode="before")
    @classmethod
    def _check_type(cls, value: object) -> object:
        if value == "sse":
            raise ValueError("sse is not supported, use http")
        return value

    @field_validator("command")
    @classmethod
    def _check_command(cls, value: str | None, info: ValidationInfo) -> str | None:
        server_type = info.data.get("type")
        if server_type == "stdio" and not value:
            raise ValueError("command is required for the stdio type")
        if server_type == "http" and value is not None:
            raise ValueError("command is not valid for the http type")
        return value

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str | None, info: ValidationInfo) -> str | None:
        server_type = info.data.get("type")
        if server_type == "http" and not value:
            raise ValueError("url is required for the http type")
        if server_type == "stdio" and value is not None:
            raise ValueError("url is not valid for the stdio type")
        return value

    @field_validator("args", "env")
    @classmethod
    def _check_stdio_only[T: (list[str], dict[str, str])](cls, value: T, info: ValidationInfo) -> T:
        if value and info.data.get("type") == "http":
            raise ValueError(f"{info.field_name} is not valid for the http type")
        return value

    @field_validator("headers")
    @classmethod
    def _check_headers(cls, value: dict[str, str], info: ValidationInfo) -> dict[str, str]:
        if value and info.data.get("type") == "stdio":
            raise ValueError("headers is not valid for the stdio type")
        return value

    @field_validator("oauth")
    @classmethod
    def _check_oauth(
        cls, value: OAuthClientConfig | None, info: ValidationInfo
    ) -> OAuthClientConfig | None:
        if value is not None and info.data.get("type") == "stdio":
            raise ValueError("oauth is not valid for the stdio type")
        return value

    @field_validator("disabled")
    @classmethod
    def _check_disabled(cls, value: list[str], info: ValidationInfo) -> list[str]:
        return _check_disjoint(value, info.data.get("always"))


class HomeAssistantConfig(_Strict):
    url: str = Field(
        description=(
            "Home Assistant address, such as http://homeassistant.local:8123. "
            f"The token is the {HA_TOKEN_SECRET} secret."
        )
    )
    always: list[str] | None = Field(
        default=None,
        description=(
            "Tools loaded up front; the rest are deferred. "
            "Omit to load every enabled tool, use [] to defer all of them."
        ),
    )
    disabled: list[str] = Field(default_factory=list, description="Tools hidden from the model.")
    media_player: str | None = Field(
        default=None,
        description="Entity id of the media player shown in the now-playing widget.",
    )
    phone_notify: str | None = Field(
        default=None,
        description="Notify service that gets unconfirmed reminders, like notify.mobile_app_phone.",
    )
    phone_notify_high: list[Literal["important", "timer", "reminder"]] = Field(
        default_factory=lambda: ["important", "timer"],
        description="Kinds sent to the phone as high priority notifications.",
    )

    calendars: list[str] = Field(
        default_factory=list,
        description="Calendar entities the nightly scan turns into reminders; empty turns it off.",
    )
    calendar_scan_time: str = Field(
        default="01:00",
        description="Local time (HH:MM) of the nightly calendar scan.",
    )

    @field_validator("calendars")
    @classmethod
    def _check_calendars(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        for item in cleaned:
            if not item.startswith("calendar."):
                raise ValueError(f"{item!r} must be a calendar entity id, like calendar.work")
        return list(dict.fromkeys(cleaned))

    @field_validator("calendar_scan_time")
    @classmethod
    def _check_calendar_scan_time(cls, value: str) -> str:
        try:
            return datetime.strptime(value.strip(), "%H:%M").strftime("%H:%M")
        except ValueError:
            raise ValueError("must be a time as HH:MM, like 01:00") from None

    @field_validator("phone_notify")
    @classmethod
    def _check_phone_notify(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value.startswith("notify."):
            raise ValueError("must be a notify service, like notify.mobile_app_phone")
        return value

    @field_validator("phone_notify_high")
    @classmethod
    def _dedupe_phone_notify_high(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @field_validator("media_player")
    @classmethod
    def _check_media_player(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value.startswith("media_player."):
            raise ValueError("must be a media_player entity id, like media_player.spotify")
        return value

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("the address must start with http:// or https://")
        scheme, _, rest = value.partition("://")
        rest = rest.rstrip("/").removesuffix(_HA_MCP_PATH).rstrip("/")
        if not rest or rest.startswith("/"):
            raise ValueError("the address needs a host after http:// or https://")
        return f"{scheme}://{rest}"

    @field_validator("disabled")
    @classmethod
    def _check_disabled(cls, value: list[str], info: ValidationInfo) -> list[str]:
        return _check_disjoint(value, info.data.get("always"))

    def mcp_server(self) -> McpServerConfig:
        return McpServerConfig(
            type="http",
            url=self.url + _HA_MCP_PATH,
            headers={"Authorization": f"Bearer ${{{HA_TOKEN_SECRET}}}"},
            always=self.always,
            disabled=self.disabled,
        )


def server_id_problem(server_id: str) -> str | None:
    if not _SERVER_ID_RE.fullmatch(server_id):
        return f"server id {server_id!r} must match [a-z0-9_-]{{1,20}}"
    if "__" in server_id:
        return (
            f"server id {server_id!r} must not contain '__', "
            "which separates server and tool in tool names"
        )
    return None


class CharacterOverride(_Strict):
    voice: str | None = Field(
        default=None, description="Voice for this character, replacing the pack's."
    )
    wake_phrases: list[WakePhrase] = Field(
        default_factory=list,
        description="Wake phrases for this character, replacing the pack's. Empty uses the pack's.",
    )
    persona: str | None = Field(
        default=None,
        max_length=4000,
        description="Personality text replacing the pack's persona. Blank uses the pack's.",
    )

    _check_wake_phrases = field_validator("wake_phrases")(check_phrases)


class Config(_Strict):
    model_config = ConfigDict(extra="forbid", validate_by_alias=True, serialize_by_alias=True)

    llm: LLMConfig = Field(description="Language model connection.")
    character: str = Field(default="default", description="Id of the active character pack.")
    timezone: str = Field(
        default="UTC", description="IANA timezone used for dates given to the model."
    )
    characters: dict[str, CharacterOverride] = Field(
        default_factory=dict,
        description="Per-character overrides keyed by character pack id.",
    )
    stt: SttConfig | None = Field(
        default=None, description="Speech to text endpoint. Voice input is off when unset."
    )
    tts: TtsConfig | None = Field(
        default=None, description="Text to speech endpoint. Spoken replies are off when unset."
    )
    session: SessionConfig = Field(default_factory=SessionConfig, description="Session limits.")
    memory: MemoryConfig = Field(default_factory=MemoryConfig, description="Memory file caps.")
    look: LookConfig = Field(default_factory=LookConfig, description="Camera look tool.")
    tool_loading: ToolLoadingConfig = Field(
        default_factory=ToolLoadingConfig, description="Rules for promoting deferred tools."
    )
    mcp_servers: dict[str, McpServerConfig] = Field(
        default_factory=dict,
        alias="mcpServers",
        description=(
            "MCP servers keyed by id (matching [a-z0-9_-]{1,20}). "
            "Tools are exposed to the model as <server id>__<tool>."
        ),
    )
    home_assistant: HomeAssistantConfig | None = Field(
        default=None,
        description="Home Assistant connection. Its tools are exposed as home_assistant__<tool>.",
    )
    allowed_hosts: list[HostName] = Field(
        default_factory=list,
        description=(
            "Host names (besides IP addresses and localhost) the backend answers to, "
            "for example the NAS name used in the tablet's URL. "
            "Requests for any other name are rejected, which blocks DNS rebinding attacks."
        ),
    )

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, ValueError, OSError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @field_validator("mcp_servers")
    @classmethod
    def _check_server_ids(cls, value: dict[str, McpServerConfig]) -> dict[str, McpServerConfig]:
        for server_id in value:
            problem = server_id_problem(server_id)
            if problem is not None:
                raise ValueError(problem)
        return value

    @model_validator(mode="after")
    def _check_home_assistant_conflict(self) -> "Config":
        if self.home_assistant is not None and HOME_ASSISTANT_ID in self.mcp_servers:
            raise ValueError(
                f"mcpServers.{HOME_ASSISTANT_ID} is managed by the {HOME_ASSISTANT_ID} section; "
                "remove one of them"
            )
        return self

    def servers(self) -> dict[str, McpServerConfig]:
        """The configured MCP servers plus the Home Assistant one when its section is set."""
        servers = dict(self.mcp_servers)
        if self.home_assistant is not None:
            servers[HOME_ASSISTANT_ID] = self.home_assistant.mcp_server()
        return servers


def _field_errors(exc: ValidationError) -> list[FieldError]:
    return [
        FieldError(
            ".".join(str(part) for part in error["loc"]),
            error["msg"].removeprefix("Value error, "),
        )
        for error in exc.errors()
    ]


def validate_config_data(data: object) -> tuple[Config | None, list[FieldError]]:
    if not isinstance(data, dict):
        return None, [FieldError("", "the document must be a mapping of settings")]
    try:
        return Config.model_validate(data), []
    except ValidationError as exc:
        return None, _field_errors(exc)


def validate_server_data(
    server_id: str, data: object
) -> tuple[McpServerConfig | None, list[FieldError]]:
    """Check one MCP server entry; paths match those of the same entry in a whole config."""
    problem = server_id_problem(server_id)
    if problem is not None:
        return None, [FieldError("mcpServers", problem)]
    base = f"mcpServers.{server_id}"
    try:
        return McpServerConfig.model_validate(data), []
    except ValidationError as exc:
        return None, [
            FieldError(f"{base}.{e.path}" if e.path else base, e.message)
            for e in _field_errors(exc)
        ]


def validate_section_data[T: BaseModel](
    model: type[T], name: str, data: object
) -> tuple[T | None, list[FieldError]]:
    """Check one config section; paths match those of the same section in a whole config."""
    try:
        return model.model_validate(data), []
    except ValidationError as exc:
        return None, [
            FieldError(f"{name}.{e.path}" if e.path else name, e.message)
            for e in _field_errors(exc)
        ]


def config_schema() -> dict[str, Any]:
    return Config.model_json_schema(by_alias=True)


def load_yaml(text: str) -> Any:
    """Parse YAML text, reporting any parse failure as a ConfigError at path ""."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML: {exc}") from exc
    except RecursionError:
        raise ConfigError("Invalid YAML: nested too deeply") from None


def parse_config(text: str) -> Config:
    data = load_yaml(text)
    config, errors = validate_config_data(data)
    if config is None:
        raise ConfigError(errors)
    return config


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"Config file {path} is not valid UTF-8") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {path}: {exc}") from exc
    return parse_config(text)


def write_config_text(path: Path, text: str) -> Config:
    config = parse_config(text)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = 0o644
    write_atomic(path, text, mode=mode)
    return config


def dump_config(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def write_config_data(path: Path, data: dict[str, Any]) -> Config:
    config, errors = validate_config_data(data)
    if config is None:
        raise ConfigError(errors)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = 0o644
    write_atomic(path, dump_config(data), mode=mode)
    return config


def write_config_character(path: Path, character_id: str) -> Config:
    """Set the active character in the config file, keeping the other settings."""
    data = load_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ConfigError("The config file must be a mapping")
    data["character"] = character_id
    return write_config_data(path, data)
