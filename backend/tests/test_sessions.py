import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from companion.look import PHOTO_PLACEHOLDER, PHOTOS_NOT_SENT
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


def write_session(
    store: SessionStore,
    sid: str,
    started: datetime,
    messages: list[dict[str, object]],
    summary: str | None = None,
) -> None:
    for i, message in enumerate(messages):
        store.append(sid, message, started + timedelta(seconds=i))
    if summary is not None:
        store.add_summary(Summary(sid, started, started + timedelta(minutes=5), summary))


def user(text: str) -> dict[str, object]:
    return {"role": "user", "content": text}


def test_search_matches_summary_and_messages(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user("hi")], "talked about the garage door")
    write_session(s, "2026-11-21-bbbbbbbb", NOW, [user("the kitchen lights flicker")])
    garage = s.search(["garage"], None, None, None)
    assert [h.session_id for h in garage] == ["2026-11-20-aaaaaaaa"]
    assert garage[0].excerpt is None and garage[0].role is None
    assert garage[0].summary == "talked about the garage door"
    light = s.search(["light"], None, None, None)
    assert [h.session_id for h in light] == ["2026-11-21-bbbbbbbb"]
    assert light[0].role == "user" and light[0].summary is None
    assert light[0].excerpt is not None and "kitchen lights flicker" in light[0].excerpt


def test_search_ranks_by_distinct_words_then_newest(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    write_session(s, "2026-11-01-aaaaaaaa", NOW - timedelta(days=9), [user("garage door")])
    write_session(s, "2026-11-02-bbbbbbbb", NOW - timedelta(days=8), [user("garage garage")])
    write_session(s, "2026-11-03-cccccccc", NOW - timedelta(days=7), [user("the garage")])
    hits = s.search(["garage", "door"], None, None, None)
    assert [h.session_id for h in hits] == [
        "2026-11-01-aaaaaaaa",
        "2026-11-03-cccccccc",
        "2026-11-02-bbbbbbbb",
    ]


def test_search_skips_tool_output_and_photos(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    call = {"id": "c1", "type": "function", "function": {"name": "x", "arguments": "garage"}}
    messages: list[dict[str, object]] = [
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": "garage door open"},
        user(PHOTO_PLACEHOLDER),
    ]
    write_session(s, "2026-11-20-aaaaaaaa", NOW, messages)
    assert s.search(["garage"], None, None, None) == []
    assert s.search(["photos"], None, None, None) == []


def test_search_ignores_sent_stamp(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user("Sent Thu 2026-12-03 12:47\nhello")])
    assert s.search(["thu"], None, None, None) == []
    assert len(s.search(["hello"], None, None, None)) == 1


def test_search_excludes_current_session_and_returns_all(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    ids = [f"2026-11-2{i}-0000000{i}" for i in range(7)]
    for i, sid in enumerate(ids):
        write_session(s, sid, NOW + timedelta(hours=i), [user("garage")])
    hits = s.search(["garage"], None, None, None)
    assert [h.session_id for h in hits] == list(reversed(ids))
    excluded = s.search(["garage"], None, None, ids[-1])
    assert ids[-1] not in [h.session_id for h in excluded]


def test_search_date_range_uses_start_time(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    late = datetime(2026, 12, 3, 4, 30, tzinfo=UTC)
    next_day = datetime(2026, 12, 3, 5, 30, tzinfo=UTC)
    write_session(s, "2026-12-03-aaaaaaaa", late, [user("x")], "late on Dec 2")
    write_session(s, "2026-12-03-bbbbbbbb", next_day, [user("x")], "Dec 3")
    write_session(s, "2026-12-02-cccccccc", late - timedelta(hours=10), [user("x")], "Dec 2 day")
    start = datetime(2026, 12, 2, 5, tzinfo=UTC)
    end = datetime(2026, 12, 3, 5, tzinfo=UTC)
    hits = s.search([], start, end, None)
    assert [h.summary for h in hits] == ["late on Dec 2", "Dec 2 day"]
    assert all(h.excerpt is None for h in hits)


def test_search_survives_missing_transcript_and_empty_file(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    s.add_summary(Summary("2026-11-20-aaaaaaaa", NOW, NOW, "garage door fixed"))
    (tmp_path / "2026-11-21-bbbbbbbb.jsonl").write_text("")
    hits = s.search(["garage"], None, None, None)
    assert [h.session_id for h in hits] == ["2026-11-20-aaaaaaaa"]
    assert s.search([], None, None, None) == hits


def test_search_excerpt_trimmed(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    filler = " ".join(["word"] * 100)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user(f"{filler} garage {filler}")])
    excerpt = s.search(["garage"], None, None, None)[0].excerpt
    assert excerpt is not None
    assert len(excerpt) <= 210 and "garage" in excerpt
    assert excerpt.startswith("...") and excerpt.endswith("...")
    assert excerpt.removeprefix("...").startswith("word ")
    assert excerpt.removesuffix("...").endswith(" word")


def test_search_short_message_not_trimmed(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [{"role": "assistant", "content": "Garage done."}])
    hit = s.search(["garage"], None, None, None)[0]
    assert hit.excerpt == "Garage done." and hit.role == "assistant"


def test_search_matches_word_starts_only(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user("I was thinking about tokens")])
    assert s.search(["in"], None, None, None) == []
    assert s.search(["ok"], None, None, None) == []
    assert len(s.search(["think"], None, None, None)) == 1


def test_search_skips_photo_refusal_note(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    note = f"{PHOTOS_NOT_SENT}: the model refused images]"
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user(note)])
    assert s.search(["photos"], None, None, None) == []


def test_search_marks_backend_notes(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user("[Reminder due] water the plant")])
    plain = s.search(["plant"], None, None, None)[0]
    assert plain.role == "user"
    noted = s.search(["plant"], None, None, None, is_note=lambda t: t.startswith("[Reminder"))[0]
    assert noted.role == "note"


def test_search_unicode_excerpt_keeps_match(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    filler = " ".join(["İİİİ"] * 60)
    write_session(s, "2026-11-20-aaaaaaaa", NOW, [user(f"{filler} garage {filler}")])
    excerpt = s.search(["garage"], None, None, None)[0].excerpt
    assert excerpt is not None and "garage" in excerpt


def _session_with_summary(s: SessionStore, ended: datetime) -> str:
    sid = s.new_id(ended)
    s.append(sid, {"role": "user", "content": "hi"}, ended)
    s.add_summary(Summary(sid, ended, ended, f"summary {sid}"))
    return sid


EVER = datetime.min.replace(tzinfo=UTC)


def test_expire_removes_old_transcript_and_summary(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    old = _session_with_summary(s, NOW - timedelta(days=200))
    recent = _session_with_summary(s, NOW - timedelta(days=10))
    assert s.expire(NOW - timedelta(days=180)) == [old]
    assert not (tmp_path / f"{old}.jsonl").exists()
    assert [x.session_id for x in s.summaries_since(EVER)] == [recent]
    assert s.read(recent) == [{"role": "user", "content": "hi"}]


def test_expire_keeps_unsummarized_transcripts(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    sid = s.new_id(NOW - timedelta(days=200))
    s.append(sid, {"role": "user", "content": "hi"}, NOW - timedelta(days=200))
    assert s.expire(NOW - timedelta(days=180)) == []
    assert (tmp_path / f"{sid}.jsonl").exists()


def test_expire_drops_summary_without_transcript(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    ended = NOW - timedelta(days=200)
    s.add_summary(Summary("2026-05-01-0123abcd", ended, ended, "gone"))
    assert s.expire(NOW - timedelta(days=180)) == ["2026-05-01-0123abcd"]
    assert s.summaries_since(EVER) == []


def test_expire_keeps_unparseable_summary_lines(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    _session_with_summary(s, NOW - timedelta(days=200))
    with (tmp_path / "summaries.jsonl").open("a", encoding="utf-8") as f:
        f.write("not json\n")
    s.expire(NOW - timedelta(days=180))
    assert "not json" in (tmp_path / "summaries.jsonl").read_text()


def test_expire_without_summaries_file_is_noop(tmp_path: Path) -> None:
    s = SessionStore(tmp_path / "sessions")
    assert s.expire(NOW) == []
    assert not (tmp_path / "sessions").exists()


def test_expire_keeps_summary_with_unicode_line_separator(tmp_path: Path) -> None:
    s = SessionStore(tmp_path)
    old = NOW - timedelta(days=200)
    s.add_summary(Summary("2026-05-01-0123abcd", old, old, "old"))
    s.add_summary(Summary("2026-11-26-0123abcd", NOW, NOW, "lamp\u2028on"))
    assert s.expire(NOW - timedelta(days=180)) == ["2026-05-01-0123abcd"]
    assert [x.text for x in s.summaries_since(NOW - timedelta(days=1))] == ["lamp\u2028on"]
