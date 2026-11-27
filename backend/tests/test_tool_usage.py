import json
import logging
from datetime import UTC, datetime, timedelta

from companion.tool_usage import ToolUsage

T0 = datetime(2026, 11, 1, tzinfo=UTC)


def record(u, *tool_sets):
    for i, tools in enumerate(tool_sets):
        u.record_session(f"s{i}", T0 + timedelta(hours=i), set(tools))


def test_promotes_frequent_tools(tmp_path):
    u = ToolUsage(tmp_path / "u.json")
    record(u, {"a"}, {"a", "b"}, {"a"}, {"b"}, {"b"}, set())
    assert u.promoted(["a", "b", "c"], min_sessions=3, window=10, max_tools=10) == ["b", "a"]


def test_decays_out_of_window(tmp_path):
    u = ToolUsage(tmp_path / "u.json")
    record(u, {"a"}, {"a"}, {"a"}, *([set()] * 10))
    assert u.promoted(["a"], 3, 10, 10) == []


def test_cap_and_candidates_only(tmp_path):
    u = ToolUsage(tmp_path / "u.json")
    record(u, *([{"a", "b", "c"}] * 3))
    assert u.promoted(["a", "b"], 3, 10, max_tools=1) == ["a"]


def test_trims_file_and_survives_reload(tmp_path):
    u = ToolUsage(tmp_path / "u.json", keep=5)
    record(u, *([{"a"}] * 8))
    assert len(json.loads((tmp_path / "u.json").read_text())["sessions"]) == 5
    assert ToolUsage(tmp_path / "u.json").counts(10) == {"a": 5}


def test_missing_file_is_empty_and_parent_is_created(tmp_path):
    path = tmp_path / "data" / "u.json"
    u = ToolUsage(path)
    assert u.counts(10) == {}
    record(u, {"a"})
    assert path.exists()


def test_corrupt_file_is_empty_and_overwritten(tmp_path, caplog):
    path = tmp_path / "u.json"
    for bad in ("{not json", '{"sessions": "x"}', '{"sessions": [{"tools": 1}]}', "[]"):
        path.write_text(bad)
        with caplog.at_level(logging.WARNING, logger="companion.tool_usage"):
            u = ToolUsage(path)
        assert u.counts(10) == {}
        record(u, {"a"})
        assert ToolUsage(path).counts(10) == {"a": 1}
    assert "companion.tool_usage" in caplog.text


def test_promoted_edge_cases(tmp_path):
    u = ToolUsage(tmp_path / "u.json")
    record(u, *([{"a"}] * 3))
    assert u.promoted(["a"], 3, 10, 0) == []
    assert u.promoted(["a", "a"], 3, 10, 5) == ["a"]


def test_promoted_zero_min_sessions_keeps_unused_candidates(tmp_path):
    u = ToolUsage(tmp_path / "u.json")
    assert u.promoted(["a"], 0, 10, 5) == ["a"]
