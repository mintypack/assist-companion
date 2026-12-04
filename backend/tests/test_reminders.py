import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from companion.reminders import (
    CalendarSource,
    ReminderError,
    ReminderStore,
    Repeat,
    describe,
    next_occurrence,
    parse_local_time,
    parse_repeat,
    reminder_json,
)

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def local(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now.astimezone(UTC)

    def set(self, now):
        self.now = now


@pytest.fixture
def clock():
    return Clock(local(2026, 12, 1, 10, 0))


@pytest.fixture
def store(tmp_path, clock):
    return ReminderStore(tmp_path / "reminders.json", TZ, clock)


TWICE = Repeat(times=("08:00", "14:00"), days=())


def test_next_occurrence_same_day_and_rollover():
    assert next_occurrence(TWICE, local(2026, 12, 1, 10, 0), TZ) == local(2026, 12, 1, 14, 0)
    assert next_occurrence(TWICE, local(2026, 12, 1, 14, 0), TZ) == local(2026, 12, 2, 8, 0)


def test_next_occurrence_respects_days():
    rep = Repeat(times=("09:00",), days=("mon",))
    assert next_occurrence(rep, local(2026, 12, 1, 10, 0), TZ) == local(2026, 12, 7, 9, 0)


def test_next_occurrence_across_dst():
    berlin = ZoneInfo("Europe/Berlin")
    rep = Repeat(times=("08:00",), days=())
    got = next_occurrence(rep, datetime(2027, 3, 27, 9, 0, tzinfo=berlin), berlin)
    assert got.replace(tzinfo=None) == datetime(2027, 3, 28, 8, 0)
    assert got.utcoffset() == timedelta(hours=2)


def test_next_occurrence_in_dst_gap_moves_forward():
    berlin = ZoneInfo("Europe/Berlin")
    rep = Repeat(times=("02:30",), days=())
    got = next_occurrence(rep, datetime(2027, 3, 27, 9, 0, tzinfo=berlin), berlin)
    assert got.replace(tzinfo=None) == datetime(2027, 3, 28, 3, 30)
    assert got.utcoffset() == timedelta(hours=2)


def test_parse_repeat_normalizes():
    rep = parse_repeat({"times": ["14:00", "8:00", "08:00"], "days": ["wed", "mon"]})
    assert rep == Repeat(times=("08:00", "14:00"), days=("mon", "wed"))
    assert parse_repeat({"times": ["08:00"]}).days == ()


@pytest.mark.parametrize(
    "value",
    [
        "08:00",
        {},
        {"times": []},
        {"times": ["25:00"]},
        {"times": ["soon"]},
        {"times": [800]},
        {"times": [f"{h:02d}:00" for h in range(13)]},
        {"times": ["08:00"], "days": ["funday"]},
        {"times": ["08:00"], "days": "mon"},
    ],
)
def test_parse_repeat_rejects(value):
    with pytest.raises(ReminderError):
        parse_repeat(value)


def test_parse_local_time():
    assert parse_local_time("2026-12-02 09:30", TZ) == local(2026, 12, 2, 9, 30)
    got = parse_local_time("2026-12-02T02:30:00+00:00", TZ)
    assert got == local(2026, 12, 2, 9, 30)
    assert got.tzinfo == TZ
    for bad in ("tomorrow", "2026-12-02T09:30:00", "2026-13-02 09:30"):
        with pytest.raises(ReminderError):
            parse_local_time(bad, TZ)


def test_create_one_off_in_minutes_and_reload(store, tmp_path, clock):
    created = store.create("call mom", in_minutes=5)
    assert created.id == "r1"
    assert created.due == local(2026, 12, 1, 10, 5)
    assert created.status == "pending"
    other = ReminderStore(tmp_path / "reminders.json", TZ, clock)
    assert other.all() == [created]
    assert other.get("r1") == created
    assert other.get("r2") is None


def test_create_at_and_text_is_stripped(store):
    created = store.create("  pay rent  ", at=local(2026, 12, 3, 9, 0))
    assert created.text == "pay rent"
    assert created.due == local(2026, 12, 3, 9, 0)


def test_all_is_sorted_by_due(store):
    store.create("later", in_minutes=30)
    store.create("sooner", in_minutes=5)
    assert [r.text for r in store.all()] == ["sooner", "later"]


def test_hand_edits_apply_without_restart(store, tmp_path):
    store.create("a", in_minutes=5)
    path = tmp_path / "reminders.json"
    data = json.loads(path.read_text())
    data["reminders"][0]["text"] = "edited"
    path.write_text(json.dumps(data))
    assert store.all()[0].text == "edited"


def test_create_timer_is_important_and_rejects_repeat(store):
    timer = store.create("stove", in_minutes=5, kind="timer")
    assert timer.important and timer.kind == "timer"
    with pytest.raises(ReminderError):
        store.create("stove", in_minutes=5, kind="timer", repeat=TWICE)
    with pytest.raises(ReminderError):
        store.create("stove", kind="timer")


def test_create_rejects_bad_input(store):
    bad = [
        {"text": "x", "at": local(2026, 12, 1, 9, 0)},
        {"text": "   ", "in_minutes": 5},
        {"text": "x" * 201, "in_minutes": 5},
        {"text": "x", "at": local(2026, 12, 2, 9, 0), "in_minutes": 5},
        {"text": "x"},
        {"text": "x", "in_minutes": 0},
        {"text": "x", "in_minutes": 10081},
    ]
    for kwargs in bad:
        with pytest.raises(ReminderError):
            store.create(**kwargs)
    assert store.all() == []


def test_create_repeating(store):
    rep = store.create("water", repeat=TWICE)
    assert rep.due == local(2026, 12, 1, 14, 0)
    later = store.create("pill", repeat=TWICE, at=local(2026, 12, 3, 9, 0))
    assert later.due == local(2026, 12, 3, 14, 0)
    exact = store.create("exact", repeat=TWICE, at=local(2026, 12, 3, 8, 0))
    assert exact.due == local(2026, 12, 3, 8, 0)
    soon = store.create("soon", repeat=TWICE, in_minutes=300)
    assert soon.due == local(2026, 12, 2, 8, 0)


def test_ids_are_not_reused_after_cancel(store):
    store.create("a", in_minutes=5)
    store.cancel("r1")
    assert store.create("b", in_minutes=5).id == "r2"
    assert store.get("r1") is None


def test_advance_removes_one_off_and_moves_repeating_to_next_time(store, clock):
    one = store.create("once", in_minutes=5)
    rep = store.create("water", repeat=TWICE)
    clock.set(local(2026, 12, 1, 14, 0))
    assert store.advance(one.id) is None
    assert store.get(one.id) is None
    moved = store.advance(rep.id)
    assert moved is not None
    assert moved.due == local(2026, 12, 2, 8, 0)
    assert moved.status == "pending" and moved.rang_at is None
    clock.set(local(2026, 12, 2, 8, 0))
    moved = store.advance(rep.id)
    assert moved is not None and moved.due == local(2026, 12, 2, 14, 0)


def test_overdue_repeating_advances_once(store, clock):
    rep = store.create("water", repeat=TWICE)
    clock.set(local(2026, 12, 3, 9, 0))
    moved = store.advance(rep.id)
    assert moved is not None and moved.due == local(2026, 12, 3, 14, 0)


def test_done_on_repeating_skips_rest_of_today(store, clock):
    rep = store.create("water", repeat=TWICE, at=local(2026, 12, 2, 8, 0))
    clock.set(local(2026, 12, 2, 8, 5))
    done = store.done(rep.id)
    assert done is not None
    assert done.due == local(2026, 12, 3, 8, 0)
    assert done.done_on == date(2026, 12, 2)
    assert done.status == "pending"


def test_done_removes_one_off(store):
    one = store.create("once", in_minutes=5)
    assert store.done(one.id) is None
    assert store.all() == []


def test_snooze_and_ring_set_status(store, clock):
    one = store.create("once", in_minutes=5)
    clock.set(local(2026, 12, 1, 10, 5))
    rung = store.ring(one.id)
    assert rung.status == "ringing" and rung.rang_at == local(2026, 12, 1, 10, 5)
    snoozed = store.snooze(one.id, 10)
    assert snoozed.status == "snoozed"
    assert snoozed.due == local(2026, 12, 1, 10, 15)
    assert snoozed.rang_at is None
    assert store.get(one.id) == snoozed


def test_add_time_moves_due_later_and_keeps_status(store):
    timer = store.create("tea", in_minutes=5, kind="timer")
    longer = store.add_time(timer.id, 3)
    assert longer.due == timer.due + timedelta(minutes=3)
    assert longer.status == "pending"
    assert longer.created == timer.created
    assert store.get(timer.id) == longer


def test_unknown_id_raises(store):
    calls = [
        store.advance,
        store.done,
        store.cancel,
        store.ring,
        lambda i: store.snooze(i, 10),
        lambda i: store.add_time(i, 1),
    ]
    for call in calls:
        with pytest.raises(ReminderError, match=r"No reminder r9\."):
            call("r9")


def test_invalid_file_is_reported_and_never_overwritten(tmp_path, clock):
    path = tmp_path / "reminders.json"
    path.write_text("{not json")
    store = ReminderStore(path, TZ, clock)
    with pytest.raises(ReminderError, match=r"reminders\.json"):
        store.all()
    with pytest.raises(ReminderError):
        store.create("x", in_minutes=5)
    assert path.read_text() == "{not json"


def test_wrong_shape_is_reported(tmp_path, clock):
    path = tmp_path / "reminders.json"
    path.write_text(json.dumps({"next_id": 2, "reminders": [{"id": "r1"}]}))
    with pytest.raises(ReminderError, match=r"reminders\.json"):
        ReminderStore(path, TZ, clock).all()


def test_listener_called_after_write_only(store):
    calls = []
    unsubscribe = store.add_listener(lambda: calls.append(1))
    with pytest.raises(ReminderError):
        store.create("", in_minutes=5)
    assert calls == []
    store.create("a", in_minutes=5)
    assert calls == [1]
    unsubscribe()
    store.create("b", in_minutes=5)
    assert calls == [1]


def test_failing_listener_does_not_break_write(store):
    def boom():
        raise RuntimeError("x")

    store.add_listener(boom)
    assert store.create("a", in_minutes=5).id == "r1"


def test_describe_lines(store, clock):
    timer = store.create("stove", in_minutes=5, kind="timer")
    rep = store.create(
        "drink water",
        repeat=Repeat(times=("08:00", "14:00"), days=()),
        at=local(2026, 12, 8, 14, 0),
    )
    now = clock()
    assert describe(timer, TZ, now) == 'r1: timer "stove", rings 10:05 (in 5 min)'
    assert describe(rep, TZ, now) == (
        'r2: reminder "drink water", next Tue 8 Dec 14:00, repeats 08:00, 14:00 every day'
    )


def test_describe_date_rules(store, clock):
    now = clock()
    today = store.create("a", at=local(2026, 12, 1, 18, 0))
    assert describe(today, TZ, now) == 'r1: reminder "a", due 18:00'
    soon = store.create("b", in_minutes=59)
    assert describe(soon, TZ, now) == 'r2: reminder "b", due 10:59 (in 59 min)'
    tomorrow = store.create("c", at=local(2026, 12, 2, 9, 0), important=True)
    assert describe(tomorrow, TZ, now) == 'r3: reminder "c", due Wed 09:00, important'
    far = store.create("d", at=local(2026, 12, 25, 9, 0))
    assert describe(far, TZ, now) == 'r4: reminder "d", due Fri 25 Dec 09:00'
    weekly = store.create("e", repeat=Repeat(times=("09:00",), days=("mon", "fri")))
    assert describe(weekly, TZ, now) == (
        'r5: reminder "e", next Fri 09:00, repeats 09:00 on mon, fri'
    )


def test_describe_status_suffix(store, clock):
    one = store.create("a", in_minutes=5)
    clock.set(local(2026, 12, 1, 10, 5))
    rung = store.ring(one.id)
    assert describe(rung, TZ, clock()).endswith(", ringing now")
    snoozed = store.snooze(one.id, 10)
    assert describe(snoozed, TZ, clock()) == 'r1: reminder "a", due 10:15 (in 10 min), snoozed'


def test_reminder_json(store):
    rep = store.create("water", repeat=TWICE, important=True)
    assert reminder_json(rep) == {
        "id": "r1",
        "kind": "reminder",
        "text": "water",
        "due": "2026-12-01T14:00:00+07:00",
        "repeat": {"times": ["08:00", "14:00"], "days": []},
        "important": True,
        "status": "pending",
        "created": rep.created.isoformat(),
    }
    one = store.create("once", in_minutes=5)
    assert reminder_json(one)["repeat"] is None


def test_stored_time_without_offset_is_local_to_store_tz(tmp_path, clock):
    path = tmp_path / "reminders.json"
    entry = {
        "id": "r1",
        "kind": "reminder",
        "text": "x",
        "due": "2026-12-02T08:00",
        "repeat": None,
        "important": False,
        "status": "pending",
        "created": "2026-12-01T09:00",
    }
    path.write_text(json.dumps({"next_id": 2, "reminders": [entry]}))
    item = ReminderStore(path, TZ, clock).all()[0]
    assert item.due == local(2026, 12, 2, 8, 0)
    assert item.created == local(2026, 12, 1, 9, 0)


def test_duplicate_ids_are_reported_and_never_overwritten(tmp_path, clock):
    path = tmp_path / "reminders.json"
    store = ReminderStore(path, TZ, clock)
    store.create("a", in_minutes=5)
    data = json.loads(path.read_text())
    data["reminders"].append(data["reminders"][0])
    text = json.dumps(data)
    path.write_text(text)
    with pytest.raises(ReminderError, match=r"reminders\.json"):
        store.all()
    with pytest.raises(ReminderError):
        store.create("b", in_minutes=5)
    assert path.read_text() == text


def test_describe_overdue_by_a_day_shows_the_date(store, clock):
    item = store.create("a", at=local(2026, 12, 1, 10, 30))
    clock.set(local(2026, 12, 3, 9, 0))
    assert describe(item, TZ, clock()) == 'r1: reminder "a", due Tue 1 Dec 10:30'


def test_write_error_is_a_reminder_error(store, monkeypatch):
    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr("companion.reminders.write_atomic", fail)
    with pytest.raises(ReminderError, match=r"reminders\.json.*disk full"):
        store.create("tea", in_minutes=5)


def _source(start):
    return CalendarSource(calendar="calendar.work", uid="u1", recurrence_id="", start=start)


def test_source_round_trips(store, tmp_path, clock):
    start = local(2026, 12, 1, 14, 0)
    made = store.create("Standup soon", at=local(2026, 12, 1, 13, 50), source=_source(start))
    reloaded = ReminderStore(tmp_path / "reminders.json", TZ, clock).get(made.id)
    assert reloaded is not None
    assert reloaded.source == _source(start)


def test_old_file_without_source_loads(store, tmp_path):
    store.create("Water", in_minutes=5)
    raw = json.loads((tmp_path / "reminders.json").read_text())
    for entry in raw["reminders"]:
        entry.pop("source", None)
    (tmp_path / "reminders.json").write_text(json.dumps(raw))
    assert store.all()[0].source is None


def test_shift_moves_due_and_start(store):
    start = local(2026, 12, 1, 14, 0)
    made = store.create("Standup soon", at=local(2026, 12, 1, 13, 50), source=_source(start))
    moved = store.shift(made.id, timedelta(minutes=30), local(2026, 12, 1, 14, 30))
    assert moved.due == local(2026, 12, 1, 14, 20)
    assert moved.source == _source(local(2026, 12, 1, 14, 30))
    assert store.get(made.id) == moved


def test_calendar_pending_excludes_ringing_snoozed_past_and_own(store, clock):
    start = local(2026, 12, 1, 14, 0)
    pending = store.create("Pending", at=local(2026, 12, 1, 13, 0), source=_source(start))
    ringing = store.create("Ringing", at=local(2026, 12, 1, 13, 0), source=_source(start))
    store.ring(ringing.id)
    snoozed = store.create("Snoozed", at=local(2026, 12, 1, 13, 0), source=_source(start))
    store.snooze(snoozed.id, 10)
    store.create("Past soon", at=local(2026, 12, 1, 10, 5), source=_source(start))
    store.create("Own", at=local(2026, 12, 1, 13, 0))
    clock.set(local(2026, 12, 1, 10, 10))
    assert [r.id for r in store.calendar_pending()] == [pending.id]
