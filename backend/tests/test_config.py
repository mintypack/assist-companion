import stat
from pathlib import Path

import pytest
import yaml

from companion.config import (
    Config,
    ConfigError,
    FieldError,
    HomeAssistantConfig,
    LLMConfig,
    McpServerConfig,
    config_schema,
    load_config,
    parse_config,
    write_config_data,
    write_config_text,
)
from companion.paths import Paths

EXAMPLE = Path(__file__).parents[1] / "config.example.yaml"


def minimal(mcp: dict | None = None, extra: dict | None = None) -> str:
    data: dict = {"llm": {"base_url": "http://llm", "model": "m"}}
    if mcp is not None:
        data["mcpServers"] = mcp
    if extra:
        data.update(extra)
    return yaml.safe_dump(data)


def test_example_config_is_valid():
    cfg = load_config(EXAMPLE)
    assert cfg.session.idle_timeout_minutes == 25


def test_example_mcp_servers_are_valid_once_uncommented():
    lines = EXAMPLE.read_text().splitlines()
    start = lines.index("# mcpServers:")
    block = []
    for line in lines[start:]:
        if not line.startswith("#"):
            break
        block.append(line.removeprefix("# ").removeprefix("#"))
    config = yaml.safe_load(minimal()) | yaml.safe_load("\n".join(block))
    cfg = parse_config(yaml.safe_dump(config))
    assert set(cfg.mcp_servers) == {"perplexica", "agent-browser", "calendar"}
    browser = cfg.mcp_servers["agent-browser"]
    assert browser.always == ["agent_browser_open", "agent_browser_read"]
    assert "agent_browser_eval" in browser.disabled


def test_mcp_servers_use_claude_code_shape():
    cfg = parse_config(
        minimal(
            mcp={
                "fetch": {"type": "stdio", "command": "uvx", "args": ["mcp-server-fetch"]},
                "ctx": {"type": "http", "url": "https://mcp.context7.com/mcp"},
            }
        )
    )
    assert cfg.mcp_servers["fetch"].type == "stdio"
    assert cfg.mcp_servers["fetch"].disabled == []
    assert cfg.mcp_servers["ctx"].url == "https://mcp.context7.com/mcp"


def error_paths(text: str) -> list[str]:
    with pytest.raises(ConfigError) as info:
        parse_config(text)
    return [e.path for e in info.value.errors]


def test_old_keys_are_rejected():
    assert error_paths(
        yaml.safe_dump(
            {
                "llm": {"base_url": "http://llm", "model": "m"},
                "mcp_servers": {"s": {"type": "http", "url": "http://x"}},
            }
        )
    ) == ["mcp_servers"]
    paths = error_paths(
        minimal(mcp={"s": {"transport": "http", "url": "http://x", "type": "http"}})
    )
    assert paths == ["mcpServers.s.transport"]
    paths = error_paths(minimal(mcp={"s": {"type": "http", "url": "http://x", "allow": ["a"]}}))
    assert paths == ["mcpServers.s.allow"]


def test_fields_not_for_type_are_rejected():
    paths = error_paths(
        minimal(mcp={"fetch": {"type": "stdio", "command": "uvx", "url": "http://x"}})
    )
    assert paths == ["mcpServers.fetch.url"]
    paths = error_paths(minimal(mcp={"ctx": {"type": "http", "url": "http://x", "command": "uvx"}}))
    assert paths == ["mcpServers.ctx.command"]


def test_stdio_requires_command():
    assert error_paths(minimal(mcp={"s": {"type": "stdio"}})) == ["mcpServers.s.command"]


def test_http_requires_url():
    assert error_paths(minimal(mcp={"s": {"type": "http"}})) == ["mcpServers.s.url"]


def test_name_in_always_and_disabled_is_error():
    paths = error_paths(
        minimal(mcp={"x": {"type": "http", "url": "http://x", "always": ["a"], "disabled": ["a"]}})
    )
    assert paths == ["mcpServers.x.disabled"]


def test_oauth_only_for_http():
    assert error_paths(
        minimal(mcp={"s": {"type": "stdio", "command": "c", "oauth": {"clientId": "abc"}}})
    ) == ["mcpServers.s.oauth"]
    cfg = parse_config(
        minimal(mcp={"s": {"type": "http", "url": "http://x", "oauth": {"clientId": "abc"}}})
    )
    oauth = cfg.mcp_servers["s"].oauth
    assert oauth is not None and oauth.client_id == "abc" and oauth.client_secret is None


def test_sse_type_is_not_supported():
    with pytest.raises(ConfigError) as info:
        parse_config(minimal(mcp={"s": {"type": "sse", "url": "http://x"}}))
    assert info.value.errors == [
        FieldError(path="mcpServers.s.type", message="sse is not supported, use http")
    ]


def test_oauth_accepts_only_camel_case_keys():
    paths = error_paths(
        minimal(mcp={"s": {"type": "http", "url": "http://x", "oauth": {"client_id": "abc"}}})
    )
    assert sorted(paths) == ["mcpServers.s.oauth.clientId", "mcpServers.s.oauth.client_id"]


def test_errors_have_paths():
    with pytest.raises(ConfigError) as info:
        parse_config("llm: {}\n")
    assert FieldError(path="llm.base_url", message="Field required") in info.value.errors
    assert "llm.base_url: Field required" in str(info.value)
    with pytest.raises(ConfigError) as info:
        parse_config("llm: [unclosed\n")
    assert len(info.value.errors) == 1 and info.value.errors[0].path == ""


def test_missing_llm_gives_path_llm():
    with pytest.raises(ConfigError) as info:
        parse_config("character: x\n")
    assert info.value.errors == [FieldError(path="llm", message="Field required")]


def test_context_budget_default():
    assert (
        Config(llm=LLMConfig(base_url="http://llm", model="m")).session.context_budget_tokens
        == 100000
    )


def test_schema_has_descriptions_and_aliases():
    schema = config_schema()
    assert "mcpServers" in schema["properties"]
    budget = schema["$defs"]["SessionConfig"]["properties"]["context_budget_tokens"]
    assert budget["description"]


def test_write_config_data_round_trips(tmp_path):
    path = tmp_path / "config.yaml"
    data = {
        "llm": {"base_url": "http://llm", "model": "m"},
        "mcpServers": {"s": {"type": "http", "url": "http://x", "oauth": {"clientId": "abc"}}},
    }
    written = write_config_data(path, data)
    assert load_config(path) == written
    before = path.read_text()
    with pytest.raises(ConfigError):
        write_config_data(path, {"llm": {}})
    assert path.read_text() == before


def test_bad_server_id_rejected():
    with pytest.raises(ConfigError, match="Bad_Id"):
        parse_config(minimal(mcp={"Bad_Id": {"type": "http", "url": "http://x"}}))


def test_double_underscore_server_id_rejected():
    with pytest.raises(ConfigError, match=r"a__b.*must not contain '__'"):
        parse_config(minimal(mcp={"a__b": {"type": "http", "url": "http://x"}}))


def test_always_none_versus_empty_list():
    cfg = parse_config(
        minimal(
            mcp={
                "a": {"type": "http", "url": "http://x"},
                "b": {"type": "http", "url": "http://x", "always": []},
            }
        )
    )
    assert cfg.mcp_servers["a"].always is None
    assert cfg.mcp_servers["b"].always == []


def test_defaults_for_omitted_sections():
    cfg = parse_config(minimal())
    assert cfg.session.context_budget_tokens == 100000
    assert cfg.memory.user_max_chars == 4000
    assert cfg.memory.memory_max_chars == 6000
    assert cfg.look.countdown_s == 5
    assert cfg.tool_loading.promote_max_tools == 10
    assert cfg.mcp_servers == {}
    assert cfg.character == "default"
    assert cfg.timezone == "UTC"
    assert cfg.allowed_hosts == []


def test_allowed_hosts_parsed():
    cfg = parse_config(minimal(extra={"allowed_hosts": ["nas.local", "Companion.Lan"]}))
    assert cfg.allowed_hosts == ["nas.local", "Companion.Lan"]


@pytest.mark.parametrize(
    "bad", ["http://tablet.lan", "tablet.lan/", "tablet lan", "user@tablet.lan", " nas", ""]
)
def test_allowed_hosts_must_be_bare_host_names(bad):
    with pytest.raises(ConfigError) as info:
        parse_config(minimal(extra={"allowed_hosts": ["nas.local", bad]}))
    [error] = info.value.errors
    assert error.path == "allowed_hosts.1"
    assert "host name" in error.message


def test_retention_default():
    assert parse_config(minimal()).session.retention_days == 180


def test_zero_idle_timeout_rejected():
    with pytest.raises(ConfigError, match=r"session\.idle_timeout_minutes: .*greater than 0"):
        parse_config(minimal(extra={"session": {"idle_timeout_minutes": 0}}))


@pytest.mark.parametrize(
    ("section", "field", "value", "ok"),
    [
        ("session", "summary_window_hours", 0, False),
        ("session", "retention_days", 0, False),
        ("session", "context_budget_tokens", 0, False),
        ("memory", "user_max_chars", 0, False),
        ("memory", "memory_max_chars", 0, False),
        ("look", "countdown_s", 0, False),
        ("look", "countdown_s", 1, True),
        ("tool_loading", "promote_min_sessions", 0, True),
        ("tool_loading", "promote_window", 0, True),
        ("tool_loading", "promote_max_tools", 0, True),
        ("tool_loading", "promote_min_sessions", -1, False),
        ("tool_loading", "promote_window", -1, False),
        ("tool_loading", "promote_max_tools", -1, False),
    ],
)
def test_integer_lower_bounds(section, field, value, ok):
    text = minimal(extra={section: {field: value}})
    if ok:
        assert getattr(getattr(parse_config(text), section), field) == value
    else:
        with pytest.raises(ConfigError, match=rf"{section}\.{field}: "):
            parse_config(text)


def test_look_countdown_upper_bound():
    assert parse_config(minimal(extra={"look": {"countdown_s": 10}})).look.countdown_s == 10
    with pytest.raises(ConfigError, match=r"look\.countdown_s: "):
        parse_config(minimal(extra={"look": {"countdown_s": 11}}))


def test_unknown_field_rejected():
    with pytest.raises(ConfigError, match="colour"):
        parse_config(minimal(extra={"colour": "red"}))


def test_bad_timezone_rejected():
    with pytest.raises(ConfigError, match="timezone"):
        parse_config(minimal(extra={"timezone": "Mars/Base"}))


@pytest.mark.parametrize("field", ["base_url", "model"])
@pytest.mark.parametrize("value", ["", "  "])
def test_empty_model_and_base_url_rejected(field, value):
    llm = {"base_url": "http://llm", "model": "m", field: value}
    with pytest.raises(ConfigError) as info:
        parse_config(yaml.safe_dump({"llm": llm}))
    assert info.value.errors == [FieldError(f"llm.{field}", "must not be empty")]


def test_missing_llm_field_names_path():
    with pytest.raises(ConfigError, match="llm"):
        parse_config("llm: {}\n")


def test_empty_and_non_mapping_documents_rejected():
    with pytest.raises(ConfigError):
        parse_config("")
    with pytest.raises(ConfigError):
        parse_config("- a\n- b\n")


def test_yaml_syntax_error_is_config_error():
    with pytest.raises(ConfigError):
        parse_config("llm: [unclosed\n")


def test_mutable_defaults_not_shared():
    a = McpServerConfig(type="http", url="http://x")
    b = McpServerConfig(type="http", url="http://x")
    a.args.append("x")
    assert b.args == []


def test_write_keeps_comments_and_rejects_invalid(tmp_path):
    path = tmp_path / "config.yaml"
    good = "# my note\n" + minimal()
    write_config_text(path, good)
    assert path.read_text() == good
    with pytest.raises(ConfigError):
        write_config_text(path, "llm: {}\n")
    assert path.read_text() == good


def test_write_keeps_existing_file_mode(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(minimal())
    path.chmod(0o644)
    write_config_text(path, minimal())
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    path.chmod(0o640)
    write_config_text(path, minimal())
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_write_new_file_is_0644(tmp_path):
    path = tmp_path / "config.yaml"
    write_config_text(path, minimal())
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_write_creates_parent_directory(tmp_path):
    path = tmp_path / "sub" / "config.yaml"
    cfg = write_config_text(path, minimal())
    assert cfg.llm.model == "m"
    assert path.exists()


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")


def test_non_utf8_file_is_config_error(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_bytes(b"\xff")
    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(path)


def test_paths_from_env(monkeypatch):
    monkeypatch.delenv("COMPANION_CONFIG", raising=False)
    monkeypatch.setenv("COMPANION_DATA", "/d")
    monkeypatch.delenv("COMPANION_CHARACTERS", raising=False)
    paths = Paths.from_env()
    assert paths == Paths(Path("config.yaml"), Path("/d"), Path("characters"))


def test_http_rejects_args_and_env():
    paths = error_paths(
        minimal(mcp={"s": {"type": "http", "url": "http://x", "args": ["a"], "env": {"K": "v"}}})
    )
    assert paths == ["mcpServers.s.args", "mcpServers.s.env"]


def test_blank_header_value_is_rejected():
    server = {"type": "http", "url": "http://h/mcp", "headers": {"Authorization": " "}}
    with pytest.raises(ConfigError) as info:
        parse_config(minimal(mcp={"s": server}))
    [error] = info.value.errors
    assert error.path == "mcpServers.s.headers.Authorization"
    assert "value is required" in error.message


def test_stdio_rejects_headers():
    paths = error_paths(
        minimal(mcp={"s": {"type": "stdio", "command": "c", "headers": {"A": "b"}}})
    )
    assert paths == ["mcpServers.s.headers"]


def test_empty_mismatched_fields_are_accepted():
    data = minimal(
        mcp={
            "a": {"type": "http", "url": "http://x", "args": [], "env": {}},
            "b": {"type": "stdio", "command": "c", "headers": {}},
        }
    )
    assert set(parse_config(data).mcp_servers) == {"a", "b"}


def test_deeply_nested_yaml_is_config_error():
    with pytest.raises(ConfigError) as err:
        parse_config("a: " + "[" * 5000 + "]" * 5000)
    assert err.value.errors == [FieldError("", "Invalid YAML: nested too deeply")]


def test_reasoning_effort_values():
    for value in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
        llm = {"base_url": "http://llm", "model": "m", "reasoning_effort": value}
        assert parse_config(yaml.safe_dump({"llm": llm})).llm.reasoning_effort == value
    bad = {"base_url": "http://llm", "model": "m", "reasoning_effort": "extreme"}
    assert error_paths(yaml.safe_dump({"llm": bad})) == ["llm.reasoning_effort"]
    assert parse_config(minimal()).llm.reasoning_effort is None


TTS_FULL = {"base_url": "http://tts/v1", "model": "kokoro", "voice": "af_heart"}


def test_stt_tts_sections_optional() -> None:
    config = parse_config(minimal())
    assert config.stt is None and config.tts is None

    config = parse_config(
        minimal(extra={"tts": TTS_FULL, "stt": {"base_url": "http://stt/v1", "model": "w"}})
    )
    assert config.tts is not None and config.tts.speed is None
    assert config.stt is not None and config.stt.language == "en"

    with pytest.raises(ConfigError) as exc:
        parse_config(minimal(extra={"tts": {**TTS_FULL, "voice": " "}}))
    assert [e.path for e in exc.value.errors] == ["tts.voice"]

    with pytest.raises(ConfigError) as exc:
        parse_config(minimal(extra={"tts": {**TTS_FULL, "speed": 0}}))
    assert [e.path for e in exc.value.errors] == ["tts.speed"]

    with pytest.raises(ConfigError) as exc:
        parse_config(minimal(extra={"stt": {"base_url": "http://s", "model": "w", "foo": 1}}))
    assert [e.path for e in exc.value.errors] == ["stt.foo"]


def test_secret_fields_include_speech_keys() -> None:
    from companion.settings_api import secret_fields

    fields = secret_fields({"stt": {"api_key": "${A}"}, "tts": {"api_key": "${B}"}})
    assert ("stt.api_key", "${A}") in fields
    assert ("tts.api_key", "${B}") in fields


def test_top_level_wake_phrases_rejected():
    with pytest.raises(ConfigError, match="wake_phrases"):
        parse_config(minimal(extra={"wake_phrases": ["hey nova"]}))


def test_override_wake_phrases_normalized():
    cfg = parse_config(minimal(extra={"characters": {"c": {"wake_phrases": ["Hey Nova"]}}}))
    assert cfg.characters["c"].wake_phrases == ["hey nova"]


def test_too_many_override_wake_phrases_rejected():
    phrases = ["a", "b", "c", "d", "e", "f"]
    with pytest.raises(ConfigError, match=r"characters\.c\.wake_phrases"):
        parse_config(minimal(extra={"characters": {"c": {"wake_phrases": phrases}}}))


def test_persona_over_4000_rejected():
    with pytest.raises(ConfigError, match=r"characters\.c\.persona"):
        parse_config(minimal(extra={"characters": {"c": {"persona": "x" * 4001}}}))


def test_persona_at_4000_accepted():
    cfg = parse_config(minimal(extra={"characters": {"c": {"persona": "x" * 4000}}}))
    assert cfg.characters["c"].persona == "x" * 4000


HA_SECTION = {"url": "http://ha.local:8123/api/mcp/", "always": ["HassTurnOn"]}


def test_home_assistant_section_builds_the_mcp_server():
    cfg = parse_config(minimal(extra={"home_assistant": HA_SECTION}))
    assert cfg.home_assistant is not None
    assert cfg.home_assistant.url == "http://ha.local:8123"
    server = cfg.servers()["home_assistant"]
    assert server.type == "http"
    assert server.url == "http://ha.local:8123/api/mcp"
    assert server.headers == {"Authorization": "Bearer ${HA_TOKEN}"}
    assert server.always == ["HassTurnOn"]
    assert "home_assistant" not in cfg.mcp_servers


@pytest.mark.parametrize(
    "url",
    [
        "http://ha:8123",
        "http://ha:8123/",
        "http://ha:8123/api/mcp",
        "http://ha:8123/api/mcp/",
        " http://ha:8123 ",
        "http://ha:8123//",
        "http://ha:8123/api/mcp//",
    ],
)
def test_home_assistant_url_is_trimmed(url):
    assert HomeAssistantConfig(url=url).url == "http://ha:8123"


def test_home_assistant_url_needs_a_scheme():
    with pytest.raises(ConfigError, match="http:// or https://"):
        parse_config(minimal(extra={"home_assistant": {"url": "ha:8123"}}))


@pytest.mark.parametrize("url", ["http://", "https:///"])
def test_home_assistant_url_needs_a_host(url):
    with pytest.raises(ConfigError, match="needs a host"):
        parse_config(minimal(extra={"home_assistant": {"url": url}}))


def test_home_assistant_always_and_disabled_overlap_is_an_error():
    section = {"url": "http://ha:8123", "always": ["HassTurnOn"], "disabled": ["HassTurnOn"]}
    with pytest.raises(ConfigError, match="tools cannot be in both always and disabled"):
        parse_config(minimal(extra={"home_assistant": section}))


def test_mcp_entry_named_home_assistant_conflicts_with_the_section():
    mcp = {"home_assistant": {"type": "http", "url": "http://ha/api/mcp"}}
    with pytest.raises(
        ConfigError, match="home_assistant is managed by the home_assistant section"
    ):
        parse_config(minimal(mcp=mcp, extra={"home_assistant": HA_SECTION}))


def test_servers_without_section_is_the_mcp_servers():
    cfg = parse_config(minimal(mcp={"fetch": {"type": "stdio", "command": "uvx"}}))
    assert cfg.servers() == cfg.mcp_servers


def test_home_assistant_media_player_defaults_to_none():
    assert HomeAssistantConfig(url="http://ha:8123").media_player is None


def test_home_assistant_media_player_is_accepted():
    section = {"url": "http://ha:8123", "media_player": "media_player.spotify"}
    cfg = parse_config(minimal(extra={"home_assistant": section}))
    assert cfg.home_assistant is not None
    assert cfg.home_assistant.media_player == "media_player.spotify"


def test_home_assistant_media_player_must_be_a_media_player():
    section = {"url": "http://ha:8123", "media_player": "light.x"}
    with pytest.raises(
        ConfigError, match=r"must be a media_player entity id, like media_player\.spotify"
    ):
        parse_config(minimal(extra={"home_assistant": section}))


def test_home_assistant_media_player_is_trimmed():
    section = {"url": "http://ha:8123", "media_player": "  media_player.spotify \n"}
    cfg = parse_config(minimal(extra={"home_assistant": section}))
    assert cfg.home_assistant is not None
    assert cfg.home_assistant.media_player == "media_player.spotify"


def test_phone_notify_must_be_notify_service():
    section = {"url": "http://ha:8123", "phone_notify": "light.desk"}
    with pytest.raises(
        ConfigError, match=r"must be a notify service, like notify\.mobile_app_phone"
    ):
        parse_config(minimal(extra={"home_assistant": section}))
    section = {"url": "http://ha:8123", "phone_notify": " notify.mobile_app_test_phone "}
    cfg = parse_config(minimal(extra={"home_assistant": section}))
    assert cfg.home_assistant is not None
    assert cfg.home_assistant.phone_notify == "notify.mobile_app_test_phone"


def test_phone_notify_high_default_and_values():
    assert HomeAssistantConfig(url="http://ha:8123").phone_notify is None
    assert HomeAssistantConfig(url="http://ha:8123").phone_notify_high == ["important", "timer"]
    section = {"url": "http://ha:8123", "phone_notify_high": ["pager"]}
    with pytest.raises(ConfigError):
        parse_config(minimal(extra={"home_assistant": section}))
    section = {"url": "http://ha:8123", "phone_notify_high": ["timer", "timer"]}
    cfg = parse_config(minimal(extra={"home_assistant": section}))
    assert cfg.home_assistant is not None
    assert cfg.home_assistant.phone_notify_high == ["timer"]
