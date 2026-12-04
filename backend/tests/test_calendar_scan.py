import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from companion.calendar_scan import (
    CalendarNightly,
    CalendarScanner,
    ScanResult,
    scan_calendar_tool,
)
from companion.calendars import CalendarError, CalendarEvent
from companion.reminders import CalendarSource, ReminderStore

pytestmark = pytest.mark.anyio

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def local(h, mi=0, day=3):
    return datetime(2026, 12, day, h, mi, tzinfo=TZ)


DAY_START = local(0)
DAY_END = local(0, day=4)


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now.astimezone(UTC)


def event(title, start, *, calendar="calendar.work", uid=None, recurrence_id="", all_day=False):
    return CalendarEvent(
        calendar=calendar,
        uid=uid or title.lower(),
        recurrence_id=recurrence_id,
        title=title,
        start=None if all_day else start,
        end=None if all_day else start + timedelta(minutes=30),
        location="",
        description="",
    )


class FakeClient:
    def __init__(self):
        self.calendars_events: dict[str, list[CalendarEvent]] = {}
        self.failing: set[str] = set()
        self.windows: list[tuple[datetime, datetime]] = []

    async def events(self, calendar, start, end):
        self.windows.append((start, end))
        if calendar in self.failing:
            raise CalendarError(f"{calendar} is missing")
        return list(self.calendars_events.get(calendar, []))


class FakeLLM:
    """Answers each event sent with rule(event line) and records the calls."""

    def __init__(self, rule=None, reply=None):
        self.rule = rule or (lambda e: {"minutes_before": 10, "text": f"{e['title']} soon"})
        self.reply = reply
        self.calls: list[list[dict]] = []

    def sent(self, call=-1):
        content = self.calls[call][-1]["content"]
        return [json.loads(line) for line in content.splitlines() if line.startswith('{"id"')]

    async def complete(self, messages):
        self.calls.append(messages)
        if self.reply is not None:
            return self.reply
        return json.dumps({e["id"]: self.rule(e) for e in self.sent()})


@pytest.fixture
def clock():
    return Clock(local(1))


@pytest.fixture
def store(tmp_path, clock):
    return ReminderStore(tmp_path / "reminders.json", TZ, clock)


@pytest.fixture
def client():
    return FakeClient()


def scanner(client, store, llm, tmp_path, clock, calendars=("calendar.work",)):
    return CalendarScanner(
        client, list(calendars), store, llm, tmp_path / "calendar_scan.json", TZ, clock
    )


async def test_creates_reminder_with_lead_time(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM(lambda e: {"minutes_before": 15, "text": "Standup soon", "important": True})
    result = await scanner(client, store, llm, tmp_path, clock).scan(DAY_START, DAY_END)
    [reminder] = store.all()
    assert reminder.text == "Standup soon" and reminder.important
    assert reminder.due == local(13, 45)
    assert reminder.source == CalendarSource("calendar.work", "standup", "", local(14))
    assert result.added == ["Standup at 14:00"]
    assert client.windows == [(DAY_START, DAY_END)]


async def test_skip_is_recorded_and_not_resent(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Lunch", local(12))]
    llm = FakeLLM(lambda e: {"skip": True})
    scan = scanner(client, store, llm, tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    await scan.scan(DAY_START, DAY_END)
    assert store.all() == [] and len(llm.calls) == 1


async def test_rescan_unchanged_makes_no_model_call(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM()
    scan = scanner(client, store, llm, tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    result = await scan.scan(DAY_START, DAY_END)
    assert len(llm.calls) == 1 and len(store.all()) == 1
    assert result.added == result.moved == result.removed == []


async def test_moved_event_shifts_pending_reminder(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM()
    scan = scanner(client, store, llm, tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    client.calendars_events["calendar.work"] = [event("Standup", local(15, 30))]
    result = await scan.scan(DAY_START, DAY_END)
    [reminder] = store.all()
    assert reminder.due == local(15, 20) and reminder.source.start == local(15, 30)
    assert result.moved == ["Standup at 15:30"] and len(llm.calls) == 1


async def test_moved_after_fired_creates_new(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM()
    scan = scanner(client, store, llm, tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    [first] = store.all()
    store.ring(first.id)
    client.calendars_events["calendar.work"] = [event("Standup", local(16))]
    result = await scan.scan(DAY_START, DAY_END)
    assert len(llm.calls) == 2 and result.added == ["Standup at 16:00"]
    assert sorted(r.due for r in store.all()) == [local(13, 50), local(15, 50)]


async def test_removed_event_cancels_pending(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    scan = scanner(client, store, FakeLLM(), tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    client.calendars_events["calendar.work"] = []
    result = await scan.scan(DAY_START, DAY_END)
    assert store.all() == [] and result.removed == ["Standup at 14:00"]


async def test_cancelled_by_owner_not_recreated(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM()
    scan = scanner(client, store, llm, tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    store.cancel(store.all()[0].id)
    await scan.scan(DAY_START, DAY_END)
    assert store.all() == [] and len(llm.calls) == 1


async def test_owner_reminders_untouched(client, store, tmp_path, clock):
    own = store.create("Call mum", at=local(14))
    client.calendars_events["calendar.work"] = []
    await scanner(client, store, FakeLLM(), tmp_path, clock).scan(DAY_START, DAY_END)
    assert store.all() == [own]


async def test_all_day_and_started_dropped(client, store, tmp_path, clock):
    clock.now = local(10)
    client.calendars_events["calendar.work"] = [
        event("Holiday", local(0), all_day=True),
        event("Breakfast", local(9)),
        event("Standup", local(14)),
    ]
    llm = FakeLLM()
    await scanner(client, store, llm, tmp_path, clock).scan(local(10), DAY_END)
    assert [e["title"] for e in llm.sent()] == ["Standup"]


async def test_events_outside_window_dropped(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Tomorrow", local(0, 30, day=4))]
    llm = FakeLLM()
    result = await scanner(client, store, llm, tmp_path, clock).scan(DAY_START, DAY_END)
    assert llm.calls == [] and result.summary() == "No timed events left today."


async def test_times_in_other_offsets_compared_as_instants(client, store, tmp_path, clock):
    utc_start = datetime(2026, 12, 3, 7, 0, tzinfo=UTC)  # 14:00 local
    client.calendars_events["calendar.work"] = [event("Standup", utc_start)]
    scan = scanner(client, store, FakeLLM(), tmp_path, clock)
    await scan.scan(DAY_START, DAY_END)
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    result = await scan.scan(DAY_START, DAY_END)
    assert result.moved == [] and store.all()[0].due == local(13, 50)


async def test_duplicate_across_calendars_one_reminder(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    client.calendars_events["calendar.team"] = [
        event("Standup", local(14), calendar="calendar.team", uid="other")
    ]
    llm = FakeLLM()
    scan = scanner(client, store, llm, tmp_path, clock, ["calendar.work", "calendar.team"])
    await scan.scan(DAY_START, DAY_END)
    assert len(store.all()) == 1 and len(llm.sent()) == 1


async def test_failed_calendar_exempt_from_removal(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    client.calendars_events["calendar.team"] = []
    scan = scanner(client, store, FakeLLM(), tmp_path, clock, ["calendar.work", "calendar.team"])
    await scan.scan(DAY_START, DAY_END)
    client.failing.add("calendar.work")
    result = await scan.scan(DAY_START, DAY_END)
    assert len(store.all()) == 1 and result.failed_calendars == ["calendar.work"]
    assert "calendar.work" in result.summary()


async def test_every_calendar_failing_raises(client, store, tmp_path, clock):
    client.failing.add("calendar.work")
    with pytest.raises(CalendarError):
        await scanner(client, store, FakeLLM(), tmp_path, clock).scan(DAY_START, DAY_END)


async def test_unticked_calendar_reminders_removed(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    await scanner(client, store, FakeLLM(), tmp_path, clock).scan(DAY_START, DAY_END)
    client.calendars_events["calendar.team"] = []
    scan = scanner(client, store, FakeLLM(), tmp_path, clock, ["calendar.team"])
    result = await scan.scan(DAY_START, DAY_END)
    assert store.all() == [] and result.removed == ["Standup at 14:00"]


async def test_past_due_not_created_but_recorded(client, store, tmp_path, clock):
    clock.now = local(13, 40)
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM(lambda e: {"minutes_before": 60, "text": "Standup"})
    scan = scanner(client, store, llm, tmp_path, clock)
    await scan.scan(local(13, 40), DAY_END)
    await scan.scan(local(13, 40), DAY_END)
    assert store.all() == [] and len(llm.calls) == 1


async def test_bad_model_entries_ignored(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [
        event("A", local(10)),
        event("B", local(11)),
        event("C", local(12)),
        event("D", local(13)),
    ]
    reply = json.dumps(
        {
            "e1": {"minutes_before": 500, "text": "A"},
            "e2": {"minutes_before": 5, "text": ""},
            "e3": {"minutes_before": 5, "text": "C soon"},
            "e9": {"minutes_before": 5, "text": "ghost"},
            "e4": "nonsense",
        }
    )
    llm = FakeLLM(reply=reply)
    scan = scanner(client, store, llm, tmp_path, clock)
    result = await scan.scan(DAY_START, DAY_END)
    assert [r.text for r in store.all()] == ["C soon"] and result.added == ["C at 12:00"]
    llm.reply = json.dumps({"e1": {"skip": True}, "e2": {"skip": True}, "e3": {"skip": True}})
    await scan.scan(DAY_START, DAY_END)
    assert [e["title"] for e in llm.sent()] == ["A", "B", "D"]


async def test_reply_in_code_fence_parsed(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    body = json.dumps({"e1": {"minutes_before": 5, "text": "Standup soon"}})
    llm = FakeLLM(reply=f"Here is the plan:\n```json\n{body}\n```\nDone.")
    await scanner(client, store, llm, tmp_path, clock).scan(DAY_START, DAY_END)
    assert [r.text for r in store.all()] == ["Standup soon"]


async def test_unreadable_reply_raises_and_records_nothing(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM(reply="I cannot help with that.")
    scan = scanner(client, store, llm, tmp_path, clock)
    with pytest.raises(CalendarError):
        await scan.scan(DAY_START, DAY_END)
    llm.reply = None
    await scan.scan(DAY_START, DAY_END)
    assert len(store.all()) == 1


async def test_old_state_file_ignored(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    llm = FakeLLM()
    await scanner(client, store, llm, tmp_path, clock).scan(DAY_START, DAY_END)
    store.cancel(store.all()[0].id)
    tomorrow = Clock(local(1, day=4))
    client.calendars_events["calendar.work"] = [event("Standup", local(14, day=4))]
    scan = scanner(client, store, llm, tmp_path, tomorrow)
    await scan.scan(local(0, day=4), local(0, day=5))
    assert len(llm.calls) == 2 and len(store.all()) == 1


async def test_prompt_lists_event_details(client, store, tmp_path, clock):
    long = "x" * 1000
    client.calendars_events["calendar.work_shifts"] = [
        CalendarEvent("calendar.work_shifts", "u", "", "Shift", local(14), local(18), "Store", long)
    ]
    llm = FakeLLM()
    scan = scanner(client, store, llm, tmp_path, clock, ["calendar.work_shifts"])
    await scan.scan(DAY_START, DAY_END)
    [sent] = llm.sent()
    assert sent["calendar"] == "work shifts" and sent["location"] == "Store"
    assert sent["start"] == "2026-12-03 14:00" and sent["end"] == "2026-12-03 18:00"
    assert len(sent["description"]) == 300


def test_summary_text():
    result = ScanResult(
        added=["Standup at 14:00", "Gym at 18:00"], moved=["Call at 16:00"], removed=[]
    )
    assert result.summary() == (
        "Added 2 reminders: Standup at 14:00, Gym at 18:00. Moved 1: Call at 16:00."
    )
    assert ScanResult().summary() == "No timed events left today."
    assert (
        ScanResult(events=2).summary() == "No changes: every event today already has its reminder."
    )
    failed = ScanResult(events=1, failed_calendars=["calendar.team"])
    assert failed.summary().endswith("Could not read calendar.team.")


async def test_damaged_state_entries_are_asked_again(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    (tmp_path / "calendar_scan.json").write_text(
        json.dumps({"date": "2026-12-03", "events": {"calendar.work|standup|": {"x": 1}}})
    )
    llm = FakeLLM()
    await scanner(client, store, llm, tmp_path, clock).scan(DAY_START, DAY_END)
    assert len(store.all()) == 1


class Stop(Exception):
    pass


class FakeScanner:
    """Records scan windows; fails the first `fail` scans."""

    def __init__(self, clock, fail=0):
        self.clock = clock
        self.fail = fail
        self.windows: list[tuple[datetime, datetime, datetime]] = []

    async def scan(self, start, end):
        self.windows.append((self.clock().astimezone(TZ), start, end))
        if len(self.windows) <= self.fail:
            raise CalendarError("Home Assistant is down")
        return ScanResult(added=["Standup at 14:00"], events=1)


class Sleeper:
    """Moves the clock forward instead of waiting; stops the loop after `limit` sleeps."""

    def __init__(self, clock, limit):
        self.clock = clock
        self.limit = limit
        self.slept: list[float] = []

    async def __call__(self, seconds):
        if len(self.slept) >= self.limit:
            raise Stop
        self.slept.append(seconds)
        self.clock.now = self.clock.now + timedelta(seconds=seconds)


def nightly(scanner, clock, sleeper, tmp_path, at=time(1, 0)):
    return CalendarNightly(scanner, at, TZ, clock, sleeper, tmp_path / "calendar_scan.json")


async def run_until_stopped(runner):
    with pytest.raises(Stop):
        await runner.run()


async def test_runs_at_scan_time(tmp_path):
    clock = Clock(local(0, 30))
    scanner = FakeScanner(clock)
    runner = nightly(scanner, clock, Sleeper(clock, 2), tmp_path)
    await run_until_stopped(runner)
    assert [w[0] for w in scanner.windows] == [local(1), local(1, day=4)]
    assert scanner.windows[0][1:] == (DAY_START, DAY_END)


async def test_catch_up_at_startup(tmp_path):
    clock = Clock(local(9))
    scanner = FakeScanner(clock)
    runner = nightly(scanner, clock, Sleeper(clock, 1), tmp_path)
    await run_until_stopped(runner)
    assert scanner.windows[0] == (local(9), local(9), DAY_END)
    assert scanner.windows[1][0] == local(1, day=4)


async def test_no_catch_up_when_already_ran(tmp_path):
    clock = Clock(local(0, 30))
    first = FakeScanner(clock)
    await run_until_stopped(nightly(first, clock, Sleeper(clock, 1), tmp_path))
    clock.now = local(9)
    again = FakeScanner(clock)
    await run_until_stopped(nightly(again, clock, Sleeper(clock, 0), tmp_path))
    assert again.windows == []


async def test_retries_four_times_then_waits_for_next_day(tmp_path):
    clock = Clock(local(0, 30))
    scanner = FakeScanner(clock, fail=99)
    sleeper = Sleeper(clock, 6)
    runner = nightly(scanner, clock, sleeper, tmp_path)
    await run_until_stopped(runner)
    assert [w[0] for w in scanner.windows] == [
        local(1),
        local(1, 15),
        local(1, 30),
        local(1, 45),
        local(2),
        local(1, day=4),
    ]
    assert sleeper.slept[1:5] == [900, 900, 900, 900]


async def test_status_after_success_and_failure(tmp_path):
    clock = Clock(local(0, 30))
    runner = nightly(FakeScanner(clock), clock, Sleeper(clock, 1), tmp_path)
    assert runner.status() == {"last_run": None, "ok": False, "message": "Not scanned yet."}
    await run_until_stopped(runner)
    assert runner.status() == {
        "last_run": local(1).astimezone(UTC).isoformat(),
        "ok": True,
        "message": "Added 1 reminder: Standup at 14:00.",
    }
    failing = nightly(FakeScanner(clock, fail=1), clock, Sleeper(clock, 0), tmp_path)
    await failing.scan_now()
    status = failing.status()
    assert status["ok"] is False and status["message"] == "Home Assistant is down"


async def test_tool_scans_rest_of_today(tmp_path):
    clock = Clock(local(15, 20))
    scanner = FakeScanner(clock)
    spec = scan_calendar_tool(nightly(scanner, clock, Sleeper(clock, 0), tmp_path))
    assert spec.name == "scan_calendar" and spec.parameters["properties"] == {}
    reply = await spec.handler({})
    assert scanner.windows == [(local(15, 20), local(15, 20), DAY_END)]
    assert reply == "Added 1 reminder: Standup at 14:00."


async def test_tool_reports_error(tmp_path):
    clock = Clock(local(15, 20))
    spec = scan_calendar_tool(
        nightly(FakeScanner(clock, fail=1), clock, Sleeper(clock, 0), tmp_path)
    )
    assert await spec.handler({}) == "Calendar scan failed: Home Assistant is down"


async def test_status_survives_a_scan(client, store, tmp_path, clock):
    client.calendars_events["calendar.work"] = [event("Standup", local(14))]
    real = scanner(client, store, FakeLLM(), tmp_path, clock)
    runner = nightly(real, clock, Sleeper(clock, 0), tmp_path)
    await runner.scan_now()
    again = nightly(real, clock, Sleeper(clock, 0), tmp_path)
    assert again.status()["ok"] is True
