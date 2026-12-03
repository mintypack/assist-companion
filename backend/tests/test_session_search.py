import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from companion.session_search import session_search_tool
from companion.sessions import SessionHit, SessionStore, Summary

TZ = ZoneInfo("America/New_York")
MISSING = "Error: give a query, a date range, or both"
# 14:05 in New York on Mon 2026-11-30
MON = datetime(2026, 11, 30, 19, 5, tzinfo=UTC)
# 23:30 in New York on Wed 2026-12-02
WED_LATE = datetime(2026, 12, 3, 4, 30, tzinfo=UTC)


async def run(store: SessionStore, arguments: dict[str, Any], exclude: str | None = None) -> str:
    return await session_search_tool(store, TZ, exclude).handler(arguments)


def test_spec_is_builtin(tmp_path: Path) -> None:
    spec = session_search_tool(SessionStore(tmp_path), TZ, None)
    assert spec.name == "session_search" and spec.source == "builtin"
    assert set(spec.parameters["properties"]) == {"query", "from", "to"}


@pytest.mark.anyio
async def test_requires_query_or_dates(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    assert await run(store, {}) == MISSING
    assert await run(store, {"query": "!! a"}) == MISSING


@pytest.mark.anyio
async def test_bad_and_reversed_dates(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    assert await run(store, {"from": "12/03"}) == "Error: 'from' must be a date like 2026-12-03"
    assert await run(store, {"to": "soon"}) == "Error: 'to' must be a date like 2026-12-03"
    assert await run(store, {"to": 20261203}) == "Error: 'to' must be a date like 2026-12-03"
    reversed_range = {"from": "2026-12-04", "to": "2026-12-03"}
    assert await run(store, reversed_range) == "Error: 'from' is after 'to'"


@pytest.mark.anyio
async def test_formats_hits(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.append("2026-11-30-aaaaaaaa", {"role": "user", "content": "fix the garage"}, MON)
    store.add_summary(Summary("2026-11-30-aaaaaaaa", MON, MON, "Garage door talk."))
    store.append(
        "2026-12-03-bbbbbbbb", {"role": "assistant", "content": "The garage is shut."}, WED_LATE
    )
    out = await run(store, {"query": "Garage"})
    assert out == (
        "Wed 2026-12-02 23:30\n"
        "Summary: no summary yet\n"
        'You said: "The garage is shut."\n'
        "\n"
        "Mon 2026-11-30 14:05\n"
        "Summary: Garage door talk.\n"
        'Owner said: "fix the garage"'
    )


@pytest.mark.anyio
async def test_date_only_lists_summaries(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.add_summary(Summary("2026-12-03-aaaaaaaa", WED_LATE, WED_LATE, "Late chat."))
    store.add_summary(Summary("2026-11-30-bbbbbbbb", MON, MON, "Monday chat."))
    out = await run(store, {"from": "2026-12-02", "to": "2026-12-02"})
    assert out == "Wed 2026-12-02 23:30\nSummary: Late chat."
    assert "Monday" in await run(store, {"to": "2026-11-30"})
    assert "Monday" not in await run(store, {"from": "2026-12-01"})


@pytest.mark.anyio
async def test_excludes_given_session(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.add_summary(Summary("2026-11-30-aaaaaaaa", MON, MON, "garage"))
    out = await run(store, {"query": "garage"}, exclude="2026-11-30-aaaaaaaa")
    assert out == "No past conversations matched."


@pytest.mark.anyio
async def test_no_match_message(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.add_summary(Summary("2026-11-30-aaaaaaaa", MON, MON, "garage"))
    assert await run(store, {"query": "kitchen"}) == "No past conversations matched."


@pytest.mark.anyio
async def test_common_words_are_not_searched(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.add_summary(Summary("2026-11-30-aaaaaaaa", MON, MON, "What did we do about it?"))
    assert await run(store, {"query": "what did we talk about"}) == MISSING


@pytest.mark.anyio
async def test_reminder_note_is_not_owner_words(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    note = "Sent Mon 2026-11-30 14:05\n[Reminder due] water the plant"
    store.append("2026-11-30-aaaaaaaa", {"role": "user", "content": note}, MON)
    out = await run(store, {"query": "plant"})
    assert 'Note: "[Reminder due] water the plant"' in out
    assert "Owner said" not in out


@pytest.mark.anyio
async def test_says_when_results_are_cut(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    for i in range(7):
        store.add_summary(Summary(f"2026-11-2{i}-0000000{i}", MON, MON, f"garage {i}"))
    out = await run(store, {"query": "garage"})
    assert out.count("Summary:") == 5
    assert out.endswith("Showing 5 of 7 matching conversations; narrow the search to see others.")


class ThreadRecordingStore(SessionStore):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.thread: int | None = None

    def search(self, *args: Any, **kwargs: Any) -> list[SessionHit]:
        self.thread = threading.get_ident()
        return super().search(*args, **kwargs)


@pytest.mark.anyio
async def test_search_runs_off_the_event_loop_thread(tmp_path: Path) -> None:
    store = ThreadRecordingStore(tmp_path)
    await run(store, {"query": "garage"})
    assert store.thread is not None and store.thread != threading.get_ident()
