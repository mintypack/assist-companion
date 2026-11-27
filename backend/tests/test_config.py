import stat
from pathlib import Path

import pytest
import yaml

from companion.config import (
    ConfigError,
    McpServerConfig,
    load_config,
    parse_config,
    write_config_text,
)
from companion.paths import Paths

EXAMPLE = Path(__file__).parents[1] / "config.example.yaml"


def minimal(mcp: dict | None = None, extra: dict | None = None) -> str:
    data: dict = {"llm": {"base_url": "http://llm", "model": "m"}}
    if mcp is not None:
        data["mcp_servers"] = mcp
    if extra:
        data.update(extra)
    return yaml.safe_dump(data)


def test_example_config_is_valid():
    cfg = load_config(EXAMPLE)
    assert cfg.session.idle_timeout_minutes == 25


def test_always_must_be_subset_of_allow():
    with pytest.raises(ConfigError, match="always"):
        parse_config(
            minimal(
                mcp={
                    "ha": {"transport": "http", "url": "http://x", "allow": ["a"], "always": ["b"]}
                }
            )
        )


def test_stdio_requires_command():
    with pytest.raises(ConfigError, match="command"):
        parse_config(minimal(mcp={"s": {"transport": "stdio", "allow": []}}))


def test_http_requires_url():
    with pytest.raises(ConfigError, match="url"):
        parse_config(minimal(mcp={"s": {"transport": "http", "allow": []}}))


def test_bad_server_id_rejected():
    with pytest.raises(ConfigError, match="Bad_Id"):
        parse_config(minimal(mcp={"Bad_Id": {"transport": "http", "url": "http://x", "allow": []}}))


def test_double_underscore_server_id_rejected():
    with pytest.raises(ConfigError, match=r"a__b.*must not contain '__'"):
        parse_config(minimal(mcp={"a__b": {"transport": "http", "url": "http://x", "allow": []}}))


def test_allow_is_required():
    with pytest.raises(ConfigError, match="allow"):
        parse_config(minimal(mcp={"s": {"transport": "http", "url": "http://x"}}))


def test_always_none_versus_empty_list():
    cfg = parse_config(
        minimal(
            mcp={
                "a": {"transport": "http", "url": "http://x", "allow": ["t"]},
                "b": {"transport": "http", "url": "http://x", "allow": ["t"], "always": []},
            }
        )
    )
    assert cfg.mcp_servers["a"].always is None
    assert cfg.mcp_servers["b"].always == []


def test_defaults_for_omitted_sections():
    cfg = parse_config(minimal())
    assert cfg.session.context_budget_tokens == 24000
    assert cfg.memory.memory_max_chars == 2500
    assert cfg.tool_loading.promote_max_tools == 10
    assert cfg.mcp_servers == {}
    assert cfg.character == "default"
    assert cfg.timezone == "UTC"
    assert cfg.allowed_hosts == []


def test_allowed_hosts_parsed():
    cfg = parse_config(minimal(extra={"allowed_hosts": ["nas.local", "Companion.Lan"]}))
    assert cfg.allowed_hosts == ["nas.local", "Companion.Lan"]


def test_zero_idle_timeout_rejected():
    with pytest.raises(ConfigError, match=r"session\.idle_timeout_minutes: .*greater than 0"):
        parse_config(minimal(extra={"session": {"idle_timeout_minutes": 0}}))


@pytest.mark.parametrize(
    ("section", "field", "value", "ok"),
    [
        ("session", "summary_window_hours", 0, False),
        ("session", "context_budget_tokens", 0, False),
        ("memory", "user_max_chars", 0, False),
        ("memory", "memory_max_chars", 0, False),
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


def test_unknown_field_rejected():
    with pytest.raises(ConfigError, match="colour"):
        parse_config(minimal(extra={"colour": "red"}))


def test_bad_timezone_rejected():
    with pytest.raises(ConfigError, match="timezone"):
        parse_config(minimal(extra={"timezone": "Mars/Base"}))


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
    a = McpServerConfig(transport="http", url="http://x", allow=[])
    b = McpServerConfig(transport="http", url="http://x", allow=[])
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
