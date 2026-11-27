import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from companion.sessions import SessionStore, Summary

NOW = datetime(2026, 11, 27, 10, tzinfo=UTC)


def test_append_and_read_roundtrip(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    sid = s.new_id(NOW)
    assert re.fullmatch(r"2026-11-27-[0-9a-f]{8}", sid)
    s.append(sid, {"role": "user", "content": "hi"}, NOW)
    assert s.read(sid) == [{"role": "user", "content": "hi"}]


def test_directory_created_on_first_write(tmp_path: Path) -> None:
    s = SessionStore(tmp_path / "nested" / "sessions")
    sid = s.new_id(NOW)
    s.append(sid, {"role": "user", "content": "hi"}, NOW)
    assert s.read(sid) == [{"role": "user", "content": "hi"}]


def test_read_missing_returns_empty(tmp_path: Path) -> None:
    assert SessionStore(tmp_path).read("2026-11-27-deadbeef") == []


def test_truncated_last_line_skipped(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    sid = s.new_id(NOW)
    s.append(sid, {"role": "user", "content": "hi"}, NOW)
    with (tmp_path / f"{sid}.jsonl").open("a") as f:
        f.write('{"role": "assis')
    assert len(s.read(sid)) == 1


def test_append_rejects_naive_datetime(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    with pytest.raises(ValueError):
        s.append(s.new_id(NOW), {"role": "user", "content": "x"}, datetime(2026, 11, 27, 10))


def test_span_returns_first_and_last_ts(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    sid = s.new_id(NOW)
    later = NOW + timedelta(minutes=5)
    s.append(sid, {"role": "user", "content": "a"}, NOW)
    s.append(sid, {"role": "assistant", "content": "b"}, later)
    with (tmp_path / f"{sid}.jsonl").open("a") as f:
        f.write('{"role": "assis')
    start, end = s.span(sid)
    assert (start, end) == (NOW, later)
    assert start.tzinfo is not None


def test_span_raises_when_missing_or_empty(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    with pytest.raises(ValueError):
        s.span("2026-11-27-deadbeef")
    (tmp_path / "2026-11-27-deadbeef.jsonl").write_text('{"role": "us')
    with pytest.raises(ValueError):
        s.span("2026-11-27-deadbeef")


def test_summaries_since_and_unsummarized(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    a, b = s.new_id(NOW), s.new_id(NOW)
    for sid in (a, b):
        s.append(sid, {"role": "user", "content": "x"}, NOW)
    s.add_summary(Summary(a, NOW - timedelta(days=3), NOW - timedelta(days=3), "old"))
    assert s.unsummarized() == [b]
    assert s.summaries_since(NOW - timedelta(hours=36)) == []


def test_summaries_since_oldest_first_and_skips_malformed(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    newer = Summary("2026-11-27-aaaaaaaa", NOW - timedelta(hours=1), NOW, "newer")
    older = Summary(
        "2026-11-26-bbbbbbbb", NOW - timedelta(hours=20), NOW - timedelta(hours=19), "older"
    )
    s.add_summary(newer)
    with (tmp_path / "summaries.jsonl").open("a") as f:
        f.write("not json\n")
        f.write(json.dumps({"session_id": "x"}) + "\n")
    s.add_summary(older)
    assert s.summaries_since(NOW - timedelta(hours=36)) == [older, newer]


def test_unsummarized_oldest_first_ignores_other_files(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    late, early = "2026-11-27-aaaaaaaa", "2026-11-27-bbbbbbbb"
    s.append(late, {"role": "user", "content": "x"}, NOW)
    s.append(early, {"role": "user", "content": "x"}, NOW - timedelta(hours=2))
    (tmp_path / "notes.jsonl").write_text("{}\n")
    (tmp_path / "2026-11-27-zz.jsonl").write_text("{}\n")
    assert s.unsummarized() == [early, late]


def test_unsummarized_empty_when_dir_missing(tmp_path: Path) -> None:
    assert SessionStore(tmp_path / "none").unsummarized() == []


def test_line_cut_mid_character_skipped(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    sid = s.new_id(NOW)
    s.append(sid, {"role": "user", "content": "hi"}, NOW)
    with (tmp_path / f"{sid}.jsonl").open("ab") as f:
        f.write('{"content": "é'.encode()[:-1])
    assert s.read(sid) == [{"role": "user", "content": "hi"}]
    assert s.span(sid) == (NOW, NOW)
    assert s.unsummarized() == [sid]


def test_mtime_is_aware_utc(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    at = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    store.append("2026-11-27-0000abcd", {"role": "user", "content": "hi"}, at)
    os.utime(tmp_path / "2026-11-27-0000abcd.jsonl", (at.timestamp(), at.timestamp()))
    mtime = store.mtime("2026-11-27-0000abcd")
    assert mtime == at and mtime.tzinfo is UTC
